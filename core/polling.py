from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from .identity import PREFIX
from .lifecycle import _run_is_terminal, _settle_agent_turn, synthesize_run_state
from .logs import _count_lines
from .parsing import build_sections, parse_events
from .response import _attach_still_running, _build_status_response
from .search import finish_preview
from .settings import (
    BLOCKING_WAIT_SEC,
    FILE_META,
    FILE_STDERR,
    FILE_STDOUT,
    FILE_TRACKER,
)
from .storage import (
    _atomic_write_json,
    _read_json,
    _resolve_run_dir,
    project_root,
    run_lock,
    update_run,
)
from .waiting import wait_interval


# BLOCKING_WAIT_SEC limits one call. A timeout never stops the command.
def _next_poll_interval(elapsed_sec: float) -> float:
    """Return how long to sleep before the next state check.

    Cadence schedule:
      first  5s:  every 0.5s   (catch short builds immediately)
      next  55s:  every 2s     (catch medium runs without much overhead)
      after 60s:  every 15s    (long runs -- cheap polling is enough)

    All values are well below the BLOCKING_WAIT_SEC deadline, so a poll
    will land before the wait elapses regardless of when in the
    schedule we are.
    """
    if elapsed_sec < 5:
        return 0.5
    if elapsed_sec < 60:
        return 2.0
    return 15.0


def _replaced(rdir: Path) -> RuntimeError:
    return RuntimeError(
        "A restart or new turn replaced the run being polled. "
        f"Call {PREFIX}_status with runId {rdir.name} to inspect the current run."
    )


def snapshot(rdir: Path, wait: bool, wait_sec: int = BLOCKING_WAIT_SEC):
    """Wait on lifecycle signals. Parse command output only for the returned snapshot."""
    start = time.monotonic()
    last_stream = None
    generation = None
    turn = None
    while True:
        meta = _read_json(rdir / FILE_META)
        if not meta:
            raise ValueError("Run no longer available")
        if generation is not None and meta["generation"] != generation:
            raise _replaced(rdir)
        generation = meta["generation"]
        synth = synthesize_run_state(meta, [])
        if meta.get("agentRuntime"):
            path = rdir / FILE_STDERR
            stream = (path.stat().st_size if path.exists() else 0, synth["state"])
            if stream != last_stream:
                meta, synth, turn = _settle_agent_turn(rdir, meta, [], synth)
                last_stream = stream
        elapsed = time.monotonic() - start
        if not wait or _run_is_terminal(synth, turn) or elapsed >= wait_sec:
            break
        wait_interval(min(_next_poll_interval(elapsed), wait_sec - elapsed))
    while True:
        events = (
            []
            if meta.get("agentRuntime")
            else parse_events(rdir / FILE_STDOUT, parser_hint=meta.get("parser", "auto"))
        )
        sections = build_sections(events)
        synth = synthesize_run_state(meta, sections)
        if synth["state"] == meta["state"]:
            return meta, events, sections, synth, turn

        # Apparent crash. The supervisor may have closed sections and published
        # its final result while we parsed. Read the finished logs once if so.
        latest = _read_json(rdir / FILE_META)
        if not latest or latest["generation"] != generation:
            raise _replaced(rdir)
        if latest["state"] != "exited":
            return meta, events, sections, synth, turn
        meta = latest
        if meta.get("agentRuntime"):
            meta, synth, turn = _settle_agent_turn(rdir, meta, [], synthesize_run_state(meta, []))


def _block_until_terminal(rdir: Path, args: argparse.Namespace) -> int:
    wait_sec = getattr(args, "wait_sec", BLOCKING_WAIT_SEC)
    # A runId-only agent poll waits by default, even for a background
    # dispatch. An explicit blocking:false requests just the current view.
    wait = getattr(args, "blocking", True)
    meta, events, sections, synth, turn = snapshot(rdir, wait, wait_sec)
    terminal = _run_is_terminal(synth, turn)
    response = _build_status_response(
        events=events,
        meta=meta,
        sections=sections,
        synth=synth,
        new_events=events,
        cursor_line=0,
        new_cursor_line=max((event.line_no for event in events), default=0),
        new_stderr_count=_count_lines(rdir / FILE_STDERR),
        rdir=rdir,
        verbose=False,
        turn=turn,
    )
    # On elapse, surface the "still running" hint. The follow-up
    # protocol differs by run kind: regular runs poll
    # runner_status (auto-waits same window); sub-agent runs
    # poll the dispatch tool with just runId.
    # _attach_still_running picks the right hint based on
    # meta.agentRuntime.
    if wait and not terminal:
        _attach_still_running(response, meta, wait_sec)
    finish_preview(response, rdir, args, turn_lookup=meta.get("agentTurnCursors"))
    print(json.dumps(response, indent=2 if getattr(args, "pretty", False) else None))
    return 0


def _tracker_path(rdir: Path) -> Path:
    return rdir / FILE_TRACKER


def _load_tracker(rdir: Path) -> dict[str, Any]:
    tracker = _read_json(_tracker_path(rdir))
    if not isinstance(tracker, dict) or not isinstance(tracker.get("agents"), dict):
        return {"agents": {}}
    return tracker


def _save_tracker(rdir: Path, tracker: dict[str, Any]) -> None:
    _atomic_write_json(_tracker_path(rdir), tracker)


def _agent_id_from_args(agent_arg: str | None) -> str:
    """Resolve an agent ID. Default: 'default'.

    MCP clients can pass `agent` to keep separate cursors when multiple
    agents poll the same run.
    """
    return agent_arg or "default"


def cmd_status(args: argparse.Namespace) -> int:
    rdir = _resolve_run_dir(args)
    if rdir is None:
        return 1

    meta = _read_json(rdir / FILE_META, default={})
    if not meta:
        print(json.dumps({"error": f"run {args.run_id} has no meta.json"}), file=sys.stderr)
        return 1

    # Auto-wait protocol: if this run was started in blocking mode and is
    # still active, runner_status holds open the response for up to
    # BLOCKING_WAIT_SEC, returning when the run becomes terminal or the
    # window elapses. The agent's protocol then becomes "keep calling
    # runner_status until terminal" -- a single tool, repeated until done.
    #
    # Non-blocking runs (services) skip the wait by default so a status
    # check on a long-running dev server returns immediately. Either side
    # can override with --wait/--no-wait.
    wait_arg = getattr(args, "wait", None)
    is_blocking_run = bool(meta.get("blockingMode", False))
    if wait_arg is None:
        should_wait = is_blocking_run
    else:
        should_wait = bool(wait_arg)

    wait_sec = getattr(args, "wait_sec", BLOCKING_WAIT_SEC)
    meta, events, sections, synth, turn = snapshot(rdir, should_wait, wait_sec)

    # Persist final state if the synthesizer detected a crash and meta is stale
    if synth["state"] != meta.get("state") or synth.get("exitCode") != meta.get("exitCode"):
        meta["state"] = synth["state"]
        if synth["exitCode"] is not None:
            meta["exitCode"] = synth["exitCode"]
        if synth["endedAt"] is not None and meta.get("endedAt") is None:
            meta["endedAt"] = synth["endedAt"]
        meta = update_run(
            rdir,
            meta,
            state=meta["state"],
            endedAt=meta.get("endedAt"),
            exitCode=meta.get("exitCode"),
            result=synth["result"],
        )

    # Tracker / delta computation
    agent_id = _agent_id_from_args(args.agent)
    with run_lock(rdir):
        if (_read_json(rdir / FILE_META) or {}).get("generation") != meta.get("generation"):
            raise _replaced(rdir)
        tracker = _load_tracker(rdir)
        readers = tracker["agents"]
        viewer = project_root()
        if viewer != rdir.parent:
            if not isinstance(tracker.get("remoteReaders"), dict):
                tracker["remoteReaders"] = {}
            remote = tracker["remoteReaders"]
            if not isinstance(remote.get(str(viewer)), dict):
                remote[str(viewer)] = {}
            readers = remote[str(viewer)]
        agent_state = readers.get(agent_id)
        if not isinstance(agent_state, dict) or not all(
            type(agent_state.get(key)) is int for key in ("lastEventLine", "lastStderrLine")
        ):
            agent_state = {"lastEventLine": 0, "lastStderrLine": 0}

        # If agent supplied an explicit `since` cursor, prefer that
        cursor_line = agent_state["lastEventLine"]
        if args.since is not None:
            cursor_line = max(0, args.since)

        new_events = [e for e in events if e.line_no > cursor_line]

        # Record updated cursor for next time
        # Another poll for this reader can finish with a newer snapshot
        # while we're waiting for the lock. Replay affects this response only.
        new_cursor_line = max(
            agent_state["lastEventLine"], max((event.line_no for event in events), default=0)
        )
        agent_state["lastEventLine"] = new_cursor_line
        agent_state["lastCalledAt"] = int(time.time())
        # stderr line tracking
        stderr_total = _count_lines(rdir / FILE_STDERR)
        new_stderr_count = max(0, stderr_total - agent_state["lastStderrLine"])
        agent_state["lastStderrLine"] = stderr_total
        readers[agent_id] = agent_state
        _save_tracker(rdir, tracker)

    # Build response per the agent-friendly compact shape
    response = _build_status_response(
        events=events,
        meta=meta,
        sections=sections,
        synth=synth,
        new_events=new_events,
        cursor_line=cursor_line,
        new_cursor_line=new_cursor_line,
        new_stderr_count=new_stderr_count,
        rdir=rdir,
        verbose=args.verbose,
        turn=turn,
    )

    # If we waited and the run is still active, attach the same
    # "stillRunning + followUp" fields the blocking start path uses --
    # the agent's protocol stays uniform across both entry points.
    if should_wait and not _run_is_terminal(synth, turn):
        _attach_still_running(response, meta, wait_sec)

    finish_preview(response, rdir, args, turn_lookup=meta.get("agentTurnCursors"))

    print(json.dumps(response, indent=2 if args.pretty else None))
    return 0
