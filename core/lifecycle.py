from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .parsing import Section
from . import remote
from .session import _maybe_capture_agent_session
from .settings import FILE_META, IS_WINDOWS, _agents_module, _win
from .storage import (
    _atomic_write_json,
    _read_json,
    _resolve_run_dir,
    run_context,
    run_lock,
)


def process_stamp(pid: int) -> str | int | None:
    """Read process creation time, treating zombies as finished."""
    if pid <= 0:
        return None
    if IS_WINDOWS:
        return _win.process_create_time(pid)
    if sys.platform.startswith("linux"):
        try:
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
            return None if fields[0] == b"Z" else fields[19].decode("ascii")
        except (FileNotFoundError, ProcessLookupError):
            return None
    proc = subprocess.run(
        ["/bin/ps", "-p", str(pid), "-o", "stat=,lstart="],
        text=True,
        capture_output=True,
        # Use the host timezone, independent of the launching client's TZ.
        env={"LC_ALL": "C"},
    )
    fields = proc.stdout.strip().split(maxsplit=1)
    return fields[1] if len(fields) == 2 and not fields[0].startswith("Z") else None


def _process_alive(pid: int, created=None) -> bool:
    if pid <= 0:
        return False
    if IS_WINDOWS:
        return _win.process_alive(pid, created)
    stamp = process_stamp(pid)
    return bool(stamp and (created is None or created == stamp))


def run_alive(meta: dict) -> bool:
    # The supervisor drains PTYs and computes the final result after the shell exits.
    return _process_alive(meta.get("pid") or 0, meta.get("pidCreatedAt")) or _process_alive(
        meta.get("supervisorPid") or 0, meta.get("supervisorCreatedAt")
    )


def synthesize_run_state(meta: dict[str, Any], sections: list[Section]) -> dict[str, Any]:
    """Compute the live run state from meta + parsed sections.

    Reconciles:
      - meta says "running" but PID gone -> script crashed; finalize sections
      - meta says "exited" but a section is still "running" -> mark it "unknown"
      - meta says "exited" with exit 0 but failed sections -> result = "failed"
    """
    state = meta.get("state", "running")
    exit_code = meta.get("exitCode")
    ended_at = meta.get("endedAt")

    # Detect crash: meta thinks running but PID is gone
    if state == "running" and not run_alive(meta):
        state = "exited"
        # If meta wasn't updated, exit code is unknown; signal -1
        if exit_code is None:
            exit_code = -1
        if ended_at is None:
            ended_at = int(time.time())

    # Reconcile sections: terminal run with open sections -> mark unknown
    if state == "exited":
        for sec in sections:
            if sec.status == "running":
                sec.status = "unknown"
                sec.ended_at = ended_at or int(time.time())

    # Compute result
    failed = [s for s in sections if s.status == "failed"]
    unknown = [s for s in sections if s.status == "unknown"]
    if state != "exited":
        result = None
    elif exit_code != 0 or failed or unknown or meta.get("result") == "failed":
        result = "failed"
    else:
        result = "success"

    return {
        "state": state,
        "exitCode": exit_code,
        "endedAt": ended_at,
        "result": result,
        "failed": failed,
        "unknown": unknown,
    }


# What a sub-agent turn's outcome means for the surfaced `result`. A turn
# still in flight has no result yet.
_TURN_RESULT = {"complete": "success", "interrupted": "interrupted", "failed": "failed"}


def _agent_turn_state(rdir: Path, meta: dict[str, Any], synth: dict[str, Any]) -> dict[str, Any] | None:
    """The outcome of a sub-agent run's current turn -- the single place it
    is derived. Returns None for regular runs (and when the run's backend
    is unavailable), where the process state is all there is.

    A turn and its backend process are two different facts. The turn's
    outcome is written in the backend's event log, and the process can
    outlive it: opencode keeps shutting down MCP servers after its final
    reply, or hangs retrying a rate-limited request. Every reader (the
    dispatch tool, runner_status, runner_list) takes the turn from here so
    none of them can report a finished turn as still running.

      turnState:
        "complete"     the backend emitted its final reply
        "interrupted"  a backend error ended the turn without one
        "failed"       the process exited with neither
        "running"      none of the above yet
      processAlive:    the backend process has not exited
      view:            the backend's compact_view (read once, here), or None
    """
    runtime_name = meta.get("agentRuntime")
    if not runtime_name:
        return None
    agents = _agents_module()
    runtime = agents.get(runtime_name) if agents is not None else None
    if runtime is None:
        return None
    process_alive = synth["state"] != "exited"
    try:
        # Providers may report a definitive outcome before exiting. Give
        # them the actual process state to distinguish transient diagnostics
        # from a failed exit without a structured outcome.
        view = runtime.compact_view(rdir, terminal=not process_alive)
    except Exception:
        # A failed view must not break status; the process state decides.
        view = None
    if view and view.get("finalReply"):
        turn_state = "complete"
    elif view and view.get("interrupted"):
        turn_state = "interrupted"
    elif not process_alive:
        turn_state = "failed"
    else:
        turn_state = "running"
    return {"turnState": turn_state, "processAlive": process_alive, "view": view}


def _settle_agent_turn(
    rdir: Path,
    meta: dict[str, Any],
    sections: list[Section],
    synth: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Derive the turn state for a status-style read and reap a wedged
    backend. Returns (meta, synth, turn); turn is None for regular runs.

    An interrupted turn whose process is still alive is a backend retrying
    a request that keeps failing the same way: it only burns provider
    quota. The process group is killed here and meta/synth refreshed so the
    response reflects it. The conversation survives (the backend session id
    is kept), so the caller resumes with a new ask on the same runId.

    A complete turn's process is NOT killed: it is on its normal exit path
    and may still be persisting the session.
    """
    turn = _agent_turn_state(rdir, meta, synth)
    if turn is not None and turn["turnState"] == "interrupted" and turn["processAlive"]:
        meta, _ = _kill_run_pgroup(rdir, meta)
        synth = synthesize_run_state(meta, sections)
        turn = dict(turn, processAlive=synth["state"] != "exited")
    return meta, synth, turn


def _run_is_terminal(synth: dict[str, Any], turn: dict[str, Any] | None) -> bool:
    """Whether there is nothing left to wait for: the turn has an outcome
    (sub-agent runs) or the process has exited (everything else)."""
    if turn is not None:
        return turn["turnState"] != "running"
    return synth["state"] == "exited"


def _kill_process_tree(meta: dict[str, Any]) -> bool:
    """SIGKILL the run's process group (POSIX) or terminate its Job Object
    (Windows). Returns True if something was signalled."""
    if IS_WINDOWS:
        return _win.kill_tree(meta)
    pid = meta.get("processGroup") or meta.get("pid") or 0
    try:
        if pid <= 1 or os.getpgid(pid) != pid:
            return False
        os.killpg(pid, signal.SIGKILL)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def stop_process(meta: dict) -> bool:
    """Caller owns run_lock. Do not replace logs until the writer is done."""
    if meta["state"] == "starting":
        raise RuntimeError("Run is starting. Retry after startup.")
    if meta["state"] == "exited":
        return False
    pid, stamp = meta.get("pid") or 0, meta.get("pidCreatedAt")
    if meta.get("processGroup"):
        pid, stamp = meta["processGroup"], meta.get("supervisorCreatedAt")
        if pid != meta.get("supervisorPid"):
            raise RuntimeError("Process group does not belong to the supervisor")
    if not _process_alive(pid, stamp):
        if meta.get("processGroup") and _process_alive(meta.get("pid") or 0, meta.get("pidCreatedAt")):
            raise RuntimeError("Missing supervisor for live command")
        # On Windows descendants can hold the pipes after the shell exits.
        stamp = meta.get("supervisorCreatedAt")
        if not IS_WINDOWS or not _process_alive(meta.get("supervisorPid") or 0, stamp):
            return False
    if meta.get("remote") and _process_alive(meta.get("pid") or 0, meta.get("pidCreatedAt")):
        try:
            remote.stop(meta)
        except RuntimeError:
            if _process_alive(meta["pid"], meta.get("pidCreatedAt")):
                raise
    if not stamp or not _kill_process_tree(meta):
        raise RuntimeError("Could not verify or signal the process group")
    for _ in range(80):
        if not run_alive(meta):
            return True
        time.sleep(0.025)
    raise RuntimeError("Termination was not confirmed. No replacement started.")


def _kill_run_pgroup(rdir: Path, meta: dict) -> tuple[dict, bool]:
    with run_lock(rdir):
        current = _read_json(rdir / FILE_META)
        if not current or current.get("generation") != meta.get("generation"):
            raise RuntimeError("Run changed before termination")
        if not stop_process(current):
            return current, False
        now = int(time.time())
        current.update(killedAt=now, endedAt=now, state="exited", exitCode=-9, result="failed")
        _atomic_write_json(rdir / FILE_META, current)
        return current, True


def cmd_kill(args: argparse.Namespace) -> int:
    rdir = _resolve_run_dir(args)
    if rdir is None:
        return 1
    before = _read_json(rdir / FILE_META)
    meta, killed = _kill_run_pgroup(rdir, before)
    meta = _maybe_capture_agent_session(rdir, meta)
    pid = meta.get("pid")
    if not killed:
        response = dict(
            **run_context(rdir, meta), runId=args.run_id, killed=False, reason="process not alive"
        )
        _attach_resume_hint(response, meta)
        print(json.dumps(response))
        return 0
    response = {
        "runId": args.run_id,
        **run_context(rdir, meta),
        "killed": True,
        "killedAt": meta["killedAt"],
        "pid": pid,
    }
    _attach_resume_hint(response, meta)
    print(json.dumps(response))
    return 0


def _attach_resume_hint(response: dict[str, Any], meta: dict[str, Any]) -> None:
    if meta.get("agentRuntime"):
        preserved = bool(meta.get("agentSessionId"))
        response["conversationPreserved"] = preserved
        response["resumeHint"] = (
            "Send a new ask with this runId to resume the backend session."
            if preserved
            else "No backend session ID was captured. A new ask may start fresh."
        )
