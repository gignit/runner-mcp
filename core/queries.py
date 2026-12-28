from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .identity import AGENT, PREFIX
from .lifecycle import synthesize_run_state
from .logs import _read_last_lines, _read_line_range
from .parsing import _read_log_line, build_sections, parse_events
from .polling import _replaced
from .response import _section_to_dict
from .search import (
    _detect_endpoints,
    _run_grep,
    finish_preview,
    match_excerpt,
    preview_budget,
)
from .settings import (
    BLOCKING_WAIT_SEC,
    FILE_META,
    FILE_STDERR,
    FILE_STDOUT,
    SECTION_LOG_TAIL,
    SECTION_STDERR_TAIL,
    _agents_module,
)
from .storage import _read_json, _resolve_run_dir, run_context
from .waiting import wait_interval


def cmd_section(args: argparse.Namespace) -> int:
    rdir = _resolve_run_dir(args)
    if rdir is None:
        return 1
    meta = _read_json(rdir / FILE_META, default={})
    if not meta:
        print(json.dumps({"error": f"run {args.run_id} has no meta.json"}), file=sys.stderr)
        return 1
    # Sub-agent runs have no runnerlog sections (parser: "none"). Send a
    # clearer error than the generic "section not found" -- the agent
    # almost certainly wants runner_grep on the conversation logs.
    if meta.get("agentRuntime"):
        print(
            json.dumps(
                {
                    "error": f"run {args.run_id} is a sub-agent conversation with no sections",
                    "hint": (
                        "Sub-agent runs use append-only stdout.log/stderr.log "
                        f"without runnerlog markers. Use {PREFIX}_grep to search "
                        "the conversation -- it scopes to the current turn by "
                        "default, or pass --all-turns for the full history."
                    ),
                }
            ),
            file=sys.stderr,
        )
        return 1

    events = parse_events(rdir / FILE_STDOUT, parser_hint=meta.get("parser", "auto"))
    sections = build_sections(events)
    synthesize_run_state(meta, sections)
    matching = [s for s in sections if s.name == args.name]
    if not matching:
        print(
            json.dumps({"error": f"section {args.name!r} not found in run {args.run_id}"}), file=sys.stderr
        )
        return 1

    # Default to the first occurrence; --occurrence to pick another (1-based)
    occ = max(1, args.occurrence or 1) - 1
    if occ >= len(matching):
        print(
            json.dumps({"error": f"occurrence {args.occurrence} out of range (have {len(matching)})"}),
            file=sys.stderr,
        )
        return 1

    sec = matching[occ]
    section_dict = _section_to_dict(sec, verbose=True)

    # Filter passing/skipping per-test events for adapter runs unless the
    # caller asked for verbose. The whole point of drilling into a failed
    # section is to see the failures -- 91 passes interleaved with 2 fails
    # is the same context-bomb the runner_status compaction already solves.
    # Always preserved: failed tests, failure-detail lines, non-test events.
    verbose = bool(getattr(args, "verbose", False))
    suppressed_pass = suppressed_skip = 0
    if not verbose and section_dict.get("events"):
        kept_events: list[dict[str, Any]] = []
        for ev in section_dict["events"]:
            ts = ev.get("testStatus")
            if ts == "pass":
                suppressed_pass += 1
                continue
            if ts == "skip":
                suppressed_skip += 1
                continue
            kept_events.append(ev)
        section_dict["events"] = kept_events
        if suppressed_pass + suppressed_skip > 0:
            section_dict["suppressedTestEvents"] = {
                "passed": suppressed_pass,
                "skipped": suppressed_skip,
                "hint": "Per-test pass/skip events hidden. Pass verbose:true to see them.",
            }

    # logTail: last N stdout lines from the section's line range
    log_tail: list[str] = []
    if sec.line_start and sec.line_end:
        log_tail = _read_line_range(rdir / FILE_STDOUT, sec.line_start, sec.line_end, tail=SECTION_LOG_TAIL)

    # stderrTail: last N lines of stderr (no section attribution; stderr isn't
    # marker-bound so we just give the agent the recent N lines).
    stderr_tail = _read_last_lines(rdir / FILE_STDERR, SECTION_STDERR_TAIL)

    response: dict[str, Any] = {
        "runId": meta["runId"],
        "section": section_dict,
        "logTail": log_tail,
        "stderrTail": stderr_tail,
    }
    if verbose:
        response["runRoot"] = str(rdir)

    finish_preview(response, rdir, args)

    response.update(run_context(rdir))
    print(json.dumps(response, indent=2 if args.pretty else None))
    return 0


def cmd_wait_for(args: argparse.Namespace) -> int:
    """Block until a regex appears in the run's logs, or the run exits, or
    BLOCKING_WAIT_SEC elapses. Designed for the "is the service up?"
    pattern after a non-blocking start:

      runner_start { cmd: "go run .", blocking: false } -> runId
      runner_wait_for { runId, pattern: "listening on" }

    Returns one of three outcomes via `outcome`:
      "matched" -- pattern found; `match` has stream/lineNo/line
      "exited"  -- run terminated before pattern appeared (likely crashed)
      "timeout" -- BLOCKING_WAIT_SEC elapsed; run still alive, pattern
                   not seen. Re-call to keep waiting.

    Reaching the wait limit leaves the job running.
    """
    rdir = _resolve_run_dir(args)
    if rdir is None:
        return 1
    if not args.pattern:
        print(json.dumps({"error": "pattern required"}), file=sys.stderr)
        return 1
    flags = re.IGNORECASE if args.ignore_case else 0
    try:
        rx = re.compile(args.pattern, flags)
    except re.error as e:
        print(json.dumps({"error": f"invalid regex: {e}"}), file=sys.stderr)
        return 1

    # Fixed wait sized below the MCP transport limit. The agent can't
    # actually raise that cap, so exposing a timeoutSec knob would be a
    # footgun. On elapse, the run keeps going and the agent re-calls.
    wait_sec = BLOCKING_WAIT_SEC
    stream_arg = args.stream or "both"
    streams: list[tuple[str, Path]] = []
    if stream_arg in ("stdout", "both"):
        streams.append(("stdout", rdir / FILE_STDOUT))
    if stream_arg in ("stderr", "both"):
        streams.append(("stderr", rdir / FILE_STDERR))

    deadline = time.monotonic() + wait_sec
    started_at = time.monotonic()
    poll_sec = 0.25

    # An inode change may mean log rotation or a new run under the same ID.
    # Only the original generation can satisfy this wait.
    generation = (_read_json(rdir / FILE_META) or {}).get("generation")
    if not generation:
        raise ValueError("Run no longer available")
    positions = {}

    def scan() -> dict[str, Any] | None:
        for stream_name, path in streams:
            if not path.exists():
                continue
            try:
                with path.open("rb") as f:
                    st = os.fstat(f.fileno())
                    inode, offset, number = positions.get(path, (None, 0, 0))
                    if inode != st.st_ino or st.st_size < offset:
                        offset = number = 0
                    f.seek(offset)
                    # A fast writer must not monopolize the scan or prevent
                    # checking the other stream, deadline and disconnect.
                    while offset < st.st_size:
                        if number % 256 == 0:
                            wait_interval(0)
                        raw = f.readline(st.st_size - offset)
                        if not raw:
                            break
                        # Match the universal newlines used by grep. A PTY
                        # may emit multiple CR progress lines before one LF.
                        pieces = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
                        complete = raw.endswith(b"\n")
                        if pieces[-1] == b"":
                            pieces.pop()
                        for index, piece in enumerate(pieces):
                            line = _read_log_line(piece.decode("utf-8", errors="replace"))
                            if hit := rx.search(line):
                                excerpt = match_excerpt(hit, preview_budget(args))
                                match = {
                                    "stream": stream_name,
                                    "lineNo": number + index + 1,
                                    "line": excerpt,
                                }
                                if len(excerpt) < len(line):
                                    match["truncated"] = True
                                return match
                        if not complete:
                            break  # rescan this incomplete line on the next pass
                        number += len(pieces)
                        offset = f.tell()
                    positions[path] = st.st_ino, offset, number
            except OSError:
                continue
        return None

    outcome = "timeout"
    match: dict[str, Any] | None = None
    while True:
        match = scan()
        meta = _read_json(rdir / FILE_META) or {}
        if meta.get("generation") != generation:
            raise _replaced(rdir)
        if match is not None:
            outcome = "matched"
            break
        synth = synthesize_run_state(meta, [])
        if synth["state"] == "exited":
            match = scan()
            outcome = "matched" if match else "exited"
            break
        if time.monotonic() >= deadline:
            outcome = "timeout"
            break
        wait_interval(poll_sec)

    elapsed = round(time.monotonic() - started_at, 2)
    response: dict[str, Any] = {
        "runId": args.run_id,
        "outcome": outcome,
        "pattern": args.pattern,
        "elapsedSec": elapsed,
        "waitSec": wait_sec,
        "runRoot": str(rdir),
    }
    if outcome == "matched":
        response["match"] = match
        # Bonus: surface detected endpoints so the agent immediately knows
        # what URL/port the service is on.
        endpoints = _detect_endpoints(rdir)
        if endpoints:
            response["endpoints"] = endpoints
        # A match means the PATTERN appeared -- NOT that the run finished or
        # succeeded. An early banner line (e.g. "starting up") matches a loose
        # pattern while the process is still working, and a matched wait says
        # nothing about the eventual exit code. The only authoritative outcome
        # is runner_status. Agents have mistaken an early match (and an
        # aborted/interrupted wait) for a completed or failed run.
        response["note"] = (
            "Pattern matched -- this does NOT mean the run finished or "
            "succeeded, only that the line appeared. For the authoritative "
            f"state/result/exitCode, call {PREFIX}_status (wait=false). If you "
            "were waiting for readiness, tighten the pattern to the true "
            "ready line, not an early banner."
        )
    elif outcome == "exited":
        meta = _read_json(rdir / FILE_META, default={}) or {}
        response["exitCode"] = meta.get("exitCode")
        response["result"] = meta.get("result")
        response["stderrTail"] = _read_last_lines(rdir / FILE_STDERR, 10)
        response["followUp"] = (
            "Run exited before the pattern appeared. Likely crashed. "
            f"Inspect stderrTail above or call {PREFIX}_grep for more context."
        )
    else:
        # Sub-agent hint: tell the agent to use the dispatch tool for
        # polling, not wait_for. wait_for is generic; the dispatch tool
        # is the right shape for "give me the agent's reply when ready."
        meta = _read_json(rdir / FILE_META, default={}) or {}
        if meta.get("agentRuntime"):
            response["followUp"] = (
                f"Pattern not seen in {elapsed}s. For sub-agent runs, "
                f"call {AGENT} with just runId "
                f"(no ask) to poll for the response -- it returns the "
                f"finalReply directly once the turn completes. Or call "
                f"{PREFIX}_wait_for again to keep waiting for this pattern."
            )
        else:
            response["followUp"] = (
                f"Pattern not seen in {elapsed}s. The run is STILL ACTIVE "
                f"(NOT killed by this wait). IMPORTANT: this timeout -- and any "
                f"'aborted'/'interrupted' notice on a wait call -- is NOT "
                f"authoritative about the run. runner NEVER kills the process "
                f"on a wait; it is detached and keeps going. Call {PREFIX}_status "
                f"(wait=false) for the real state/result/exitCode: it may still "
                f"be running, have finished successfully, or have failed -- "
                f"verify, do not assume. Then {PREFIX}_wait_for again to keep "
                f"waiting, or {PREFIX}_kill to actually stop it."
            )

    if (_read_json(rdir / FILE_META) or {}).get("generation") != generation:
        raise _replaced(rdir)
    finish_preview(response, rdir, args)
    response.update(run_context(rdir))
    print(json.dumps(response, indent=2 if args.pretty else None))
    return 0


def cmd_grep(args: argparse.Namespace) -> int:
    rdir = _resolve_run_dir(args)
    if rdir is None:
        return 1
    if not args.pattern:
        print(json.dumps({"error": "pattern required"}), file=sys.stderr)
        return 1

    # Agent-aware turn scoping: when the run is a sub-agent conversation,
    # the default is to scope the grep to the CURRENT turn only (most
    # recent turn's slice of the append-only logs). Pass --all-turns to
    # search the whole conversation; matches are then annotated with
    # `turn: N` so the agent can place each hit.
    line_bounds: dict[str, tuple[int, int]] | None = None
    turn_lookup: list[dict[str, Any]] | None = None
    byte_starts = {}
    meta = _read_json(rdir / FILE_META, default={}) or {}
    if meta.get("agentRuntime"):
        cursors = meta.get("agentTurnCursors") or []
        if getattr(args, "all_turns", False):
            # Span the whole conversation; annotate with turn numbers.
            turn_lookup = cursors if cursors else None
        elif cursors:
            # Scope to current turn (last cursor entry -> EOF for each stream).
            agents_mod = _agents_module()
            if agents_mod is not None and hasattr(agents_mod, "turn_line_bounds"):
                byte_starts = {key: agents_mod.turn_bounds(meta, key)[0] for key in ("stdout", "stderr")}
                line_bounds = {
                    "stdout": agents_mod.turn_line_bounds(meta, "stdout"),
                    "stderr": agents_mod.turn_line_bounds(meta, "stderr"),
                }

    result = _run_grep(
        rdir,
        args.pattern,
        stream=args.stream or "both",
        a=int(args.a or 0),
        b=int(args.b or 0),
        limit=int(args.limit or 200),
        ignore_case=bool(args.ignore_case),
        budget=preview_budget(args),
        line_bounds=line_bounds,
        byte_starts=byte_starts,
        turn_lookup=turn_lookup,
    )
    result.update(run_context(rdir, meta))
    result["runId"] = args.run_id
    result["runRoot"] = str(rdir)
    if line_bounds is not None:
        # Tell the agent we filtered to the current turn so it knows
        # to pass --all-turns if it wants the full history.
        result["scope"] = "current-turn"
        result["currentTurn"] = meta.get("agentTurnCount")
    elif turn_lookup is not None:
        result["scope"] = "all-turns"
        result["totalTurns"] = len(turn_lookup)
    print(json.dumps(result, indent=2 if args.pretty else None))
    return 0
