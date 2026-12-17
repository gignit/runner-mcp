from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .parsing import _read_log_line
from .settings import FILE_STDERR, FILE_STDOUT


def _run_grep(
    rdir: Path,
    pattern: str,
    *,
    stream: str = "both",
    a: int = 0,
    b: int = 0,
    limit: int = 200,
    ignore_case: bool = False,
    line_bounds: dict[str, tuple[int, int]] | None = None,
    turn_lookup: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Search stdout.log and/or stderr.log for a regex pattern.

    Returns {pattern, matches: [{stream, lineNo, line, context: {before, after}}],
    truncated, totalMatches}. Used both by cmd_grep and as an embedded
    helper from cmd_status / cmd_section / runner_start blocking response.

    line_bounds (optional): {stream_name: (line_start_0indexed, line_end_exclusive)}.
        When present, lines OUTSIDE the bounds for that stream are still
        searched -- but matches outside the bounds are dropped. This keeps
        before/after context working correctly across the boundary (we can
        still pull `b` lines before the first in-bounds line, etc.).

    turn_lookup (optional): the agentTurnCursors array. When provided,
        each match gets a `turn: <N>` field based on which turn's cursor
        range contains its lineNo. Used when callers pass --all-turns
        so the agent can tell which turn produced each hit.
    """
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
    truncated = False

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
        if not path.exists():
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                lines = [_read_log_line(l) for l in f.readlines()]
        except OSError:
            continue
        # Determine bounds for THIS stream
        bound = (line_bounds or {}).get(stream_name)
        b_start = bound[0] if bound else 0
        b_end = bound[1] if bound else len(lines)
        if b_end > len(lines):
            b_end = len(lines)
        for i, line in enumerate(lines):
            if rx.search(line):
                # In-bounds check: line index i is 0-indexed
                if i < b_start or i >= b_end:
                    continue
                total_matches += 1
                if len(matches) >= limit:
                    truncated = True
                    continue
                before = lines[max(0, i - b) : i] if b > 0 else []
                after = lines[i + 1 : i + 1 + a] if a > 0 else []
                entry: dict[str, Any] = {
                    "stream": stream_name,
                    "lineNo": i + 1,
                    "line": line,
                }
                if before or after:
                    entry["context"] = {"before": before, "after": after}
                t = _turn_of(stream_name, i + 1)
                if t is not None:
                    entry["turn"] = t
                matches.append(entry)

    return {
        "pattern": pattern,
        "matches": matches,
        "totalMatches": total_matches,
        "truncated": truncated,
    }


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
