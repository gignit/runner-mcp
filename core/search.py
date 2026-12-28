from __future__ import annotations

import argparse
import re
import sys
from collections import deque
from itertools import islice
from pathlib import Path
from typing import Any

from .identity import PREFIX
from .logs import PREVIEW_CHARS, fit_preview
from .parsing import _read_log_line
from .settings import FILE_STDERR, FILE_STDOUT, GREP_LIMIT


def preview_budget(args: argparse.Namespace) -> int:
    # The local TUI uses the CLI directly and has its own display rules.
    return getattr(args, "preview_chars", PREVIEW_CHARS) if getattr(args, "mcp", False) else sys.maxsize


def match_excerpt(match: re.Match[str], budget: int = PREVIEW_CHARS) -> str:
    """Show the first match on a long line, with nearby text on either side."""
    line = match.string
    if len(line) <= budget:
        return line
    width = budget - 2  # space for ellipses
    start = match.start() - max(0, width - (match.end() - match.start())) // 2
    start = min(max(0, start), len(line) - width)
    end = start + width
    return ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")


def _preview_fields(response: dict):
    """Include each displayed copy of log text, including test parameter IDs."""
    yield response, "fatalMsg"
    yield response.get("meta", {}), "fatalMsg"
    agent = response.get("agent") or {}
    yield agent, "interruptReason"
    yield agent.get("currentActivity") or {}, "description"
    for failure in response.get("testSummary", {}).get("failures", []):
        yield failure, "test"
        yield failure, "reason"
    for event in response.get("delta", {}).get("newEvents", []):
        yield event, "msg"
        yield event, "test"
        yield event.get("raw", {}), "test"
        yield event.get("raw", {}), "msg"
        yield event.get("raw", {}), "reason"
        yield event.get("raw", {}), "raw"
    for section in (response.get("activeSectionState", {}), response.get("section", {}),
                    *response.get("recentlyChangedSections", []),
                    *response.get("sections", [])):
        yield section, "reason"
        yield section, "lastEvent"
        for event in section.get("events", []):
            yield event, "msg"
            yield event, "test"


def compact_endpoints(response: dict) -> None:
    """Keep service addresses useful even when a log contains a huge URL payload."""
    endpoints = response.get("endpoints", [])
    remaining = 2048
    if sum(map(len, endpoints)) <= remaining:
        return
    addresses = []
    for url in endpoints:
        # Return intact origins, never a URL with a truncated path or query.
        scheme, sep, rest = url.partition("://")
        address = scheme + sep + re.split(r"[/?#]", rest, 1)[0]
        if len(address) <= remaining and address not in addresses:
            addresses.append(address)
            remaining -= len(address)
    response["endpoints"] = addresses
    response["endpointsTruncated"] = True


def finish_preview(response: dict, rdir: Path, args: argparse.Namespace, *, turn_lookup=None) -> None:
    """Share one log text budget across a command or section and optional grep."""
    groups = [response[key] for key in ("stdout", "stderr", "logTail", "stderrTail") if key in response]
    budget = preview_budget(args)
    fields, messages = [], []
    if getattr(args, "mcp", False):
        compact_endpoints(response)
        # Keep the requested answer complete. Diagnostic streams and tool
        # descriptions are log previews even on a successful turn.
        for obj in (response.get("agent", {}), response.get("finalReply", {})):
            if len(obj.get("backendErrors", [])) > 5:
                obj["backendErrorsOmitted"] = len(obj["backendErrors"]) - 5
                obj["backendErrors"] = obj["backendErrors"][-5:]
            groups.extend(obj[key] for key in ("backendErrors", "recentToolCalls") if key in obj)
        fields = [(obj, key) for obj, key in _preview_fields(response) if isinstance(obj.get(key), str)]
        messages = [obj[key] for obj, key in fields]
        groups.append(messages)
        groups.extend(f["detail"] for f in response.get("testSummary", {}).get("failures", []) if "detail" in f)
    if getattr(args, "grep", None):
        # Give either side at least half when both would fill the response.
        size = sum(len(line) for group in groups for line in group)
        grep = _run_grep(
            rdir,
            args.grep,
            stream=getattr(args, "grep_stream", None) or "both",
            a=int(getattr(args, "grep_a", 0) or 0),
            b=int(getattr(args, "grep_b", 0) or 0),
            limit=int(getattr(args, "grep_limit", 0) or GREP_LIMIT),
            ignore_case=bool(getattr(args, "grep_ignore_case", False)),
            budget=max(budget // 2, budget - size),
            turn_lookup=turn_lookup,
        )
        response["grep"] = grep
        for hit in grep["matches"]:
            budget -= len(hit["line"])
            for lines in hit.get("context", {}).values():
                budget -= sum(map(len, lines))
    if fit_preview(groups, budget):
        for (obj, key), msg in zip(fields, messages):
            obj[key] = msg
        response["outputTruncated"] = True
        response["outputHint"] = f"Search omitted text with {PREFIX}_grep or read the full logs at runRoot."
        response["runRoot"] = str(rdir)


def _run_grep(
    rdir: Path,
    pattern: str,
    *,
    stream: str = "both",
    a: int = 0,
    b: int = 0,
    limit: int = GREP_LIMIT,
    budget: int = PREVIEW_CHARS,
    ignore_case: bool = False,
    line_bounds: dict[str, tuple[int, int]] | None = None,
    turn_lookup: list[dict[str, Any]] | None = None,
    byte_starts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Search stdout.log and/or stderr.log for a regex pattern.

    Returns {pattern, matches: [{stream, lineNo, line, context: {before, after}}],
    truncated, totalMatches}. Used both by cmd_grep and as an embedded
    helper from cmd_status / cmd_section / runner_start blocking response.

    line_bounds (optional): {stream_name: (line_start_0indexed, line_end_exclusive)}.
        Only match inside the range, but include surrounding context across its edges.

    byte_starts (optional): seek to a turn anchor before reading. This keeps
        even an interrupted partial line from leaking into the next turn.

    turn_lookup (optional): the agentTurnCursors array. When provided,
        each match gets a `turn: <N>` field based on which turn's cursor
        range contains its lineNo. Used when callers pass --all-turns
        so the agent can tell which turn produced each hit.
    """
    if not (0 <= a < sys.maxsize and 0 <= b <= sys.maxsize and limit >= 0):
        raise ValueError("Expected nonnegative grep limit and context within platform range")
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags)
    except re.error as e:
        return {"pattern": pattern, "error": f"invalid regex: {e}", "matches": []}

    streams: list[tuple[str, Path]] = []
    if stream in ("stdout", "both"):
        streams.append(("stdout", rdir / FILE_STDOUT))
    if stream in ("stderr", "both"):
        streams.append(("stderr", rdir / FILE_STDERR))

    matches: list[dict[str, Any]] = []
    total_matches = 0
    clipped = False

    def _turn_of(stream_name: str, line_no_1: int) -> int | None:
        """Resolve a 1-indexed line number to its turn, via the cursor list."""
        if not turn_lookup:
            return None
        line_key = "stdoutLine" if stream_name == "stdout" else "stderrLine"
        # cursors[i].lineKey is the 0-indexed line where turn (i+1) starts.
        # A match at 1-indexed line N (0-indexed N-1) belongs to the LAST
        # turn whose start <= N-1.
        line0 = line_no_1 - 1
        chosen = None
        for c in turn_lookup:
            start = int(c.get(line_key, 0))
            if start <= line0:
                chosen = c
            else:
                break
        if not chosen:
            return None
        turn_v = chosen.get("turn")
        return int(turn_v) if isinstance(turn_v, (int, str)) else None

    for stream_name, path in streams:
        start, end = (line_bounds or {}).get(stream_name, (0, sys.maxsize))
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                # Keep one rolling context window, even when a service has huge logs.
                byte_start = (byte_starts or {}).get(stream_name, 0)
                if byte_start:
                    f.seek(byte_start)
                lines = map(_read_log_line, f)
                previous = deque(maxlen=b)
                window = deque(islice(lines, a + 1))
                i = start if byte_start else 0
                while window and i < end:
                    line = window.popleft()
                    if i >= start and (match := rx.search(line)):
                        total_matches += 1
                        if len(matches) < limit and (len(line) <= budget or budget > 2):
                            excerpt = match_excerpt(match, budget)
                            clipped |= len(excerpt) < len(line)
                            budget -= len(excerpt)
                            entry = {"stream": stream_name, "lineNo": i + 1, "line": excerpt}
                            if previous or window:
                                size = sum(map(len, previous)) + sum(map(len, window))
                                if size <= budget:
                                    entry["context"] = {"before": list(previous), "after": list(window)}
                                    budget -= size
                                else:
                                    clipped = True
                            turn = _turn_of(stream_name, i + 1)
                            if turn is not None:
                                entry["turn"] = turn
                            matches.append(entry)
                    previous.append(line)
                    following = next(lines, None)
                    if following is not None:
                        window.append(following)
                    i += 1
        except OSError:
            continue

    result = {
        "pattern": pattern,
        "matches": matches,
        "totalMatches": total_matches,
        "truncated": clipped or total_matches > len(matches),
    }
    if turn_lookup:
        result.update(scope="all-turns", totalTurns=len(turn_lookup))
    return result


# Catch the most common service-up signals from common toolchains:
#   vite/next/webpack:  "Local:   http://localhost:5801/"
#   go:                 "listening on :5800" / "starting on :8080" / "addr: ":5800""
#   express/koa:        "Server running on port 3000" / "listening at http://..."
#   uvicorn:            "Uvicorn running on http://0.0.0.0:8000"
#   rails:              "Listening on http://127.0.0.1:3000"
_ENDPOINT_REGEXES = [
    re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::\]|\[::1\])(?::\d+)?(?:/\S*)?"),
    re.compile(r"https?://[a-zA-Z0-9.-]+(?::\d+)+(?:/\S*)?"),
    re.compile(
        r"(?:listening|starting|running|server|bound|bind)\s+(?:on|at|to)\s+:(\d{2,5})\b", re.IGNORECASE
    ),
    re.compile(r"\"addr\":\s*\":(\d{2,5})\"", re.IGNORECASE),
    re.compile(r"port[\s=:]+(\d{2,5})\b", re.IGNORECASE),
]


_ENDPOINT_SCAN_LINES = 200


def _detect_endpoints(rdir: Path) -> list[str]:
    """Scan the first N lines of stdout+stderr for service endpoints.

    Returns a deduplicated list of URL-shaped strings (e.g.
    "http://localhost:5801") or "port:5800" entries when only a port was
    found. Empty list if nothing matches.

    Bounded scan: only the first _ENDPOINT_SCAN_LINES of each stream so
    long-running services with megabyte logs stay cheap.
    """
    found: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        if value and value not in seen:
            seen.add(value)
            found.append(value)

    for path in (rdir / FILE_STDOUT, rdir / FILE_STDERR):
        if not path.exists():
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i >= _ENDPOINT_SCAN_LINES:
                        break
                    line = _read_log_line(line)
                    for rx in _ENDPOINT_REGEXES:
                        for m in rx.finditer(line):
                            text = m.group(0)
                            # If only a port group, normalize to "port:NNNN"
                            if (
                                m.lastindex
                                and m.group(m.lastindex).isdigit()
                                and not text.startswith("http")
                            ):
                                add(f"port:{m.group(m.lastindex)}")
                            else:
                                add(text.rstrip(",.;)"))
        except OSError:
            continue
    return found
