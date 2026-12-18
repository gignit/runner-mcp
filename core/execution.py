from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .commands import (
    _build_command_gate,
    _derive_name,
    _next_unique_name,
    analyze_command,
)
from .lifecycle import run_alive, stop_process
from .polling import _block_until_terminal
from .settings import (
    FILE_LIST_CACHE,
    FILE_META,
    FILE_STDERR,
    FILE_STDOUT,
    FILE_TRACKER,
    IS_WINDOWS,
)
from .storage import (
    _atomic_write_json,
    _read_json,
    _resolve_run_dir,
    find_run_root,
    gen_run_id,
    run_dir,
    run_lock,
)
from .supervisor import _spawn_into


def cmd_start(args: argparse.Namespace) -> int:
    """Spawn a script detached, return JSON {runId, pid, name, startedAt, runRoot}.

    The detached supervisor keeps the process alive so it
    survives the runner CLI's exit. The script's stdout/stderr go to
    log files; it gets its own session so we can kill -9 the process group
    later if needed.

    With --blocking (default), the parent process polls status every
    BLOCKING_POLL_SEC after spawning and returns the final status snapshot
    when the run is terminal or when BLOCKING_WAIT_SEC elapses. The wait
    is fixed (NOT user-tunable) because the MCP transport caps requests
    at ~60s and agents can't raise that. The job is NEVER killed -- on
    elapse the response sets stillRunning=true and the agent follows up
    with runner_status using the runId.
    """
    if not args.cmd or not args.cmd.strip():
        print(json.dumps({"error": "cmd required"}), file=sys.stderr)
        return 2

    # Run storage is ALWAYS scoped to the agent's project root (the git
    # repo containing the runner CLI's cwd, i.e. the agent's session
    # cwd). It is NOT derived from args.cwd -- args.cwd is the spawn
    # working directory for the cmd itself and may point at an
    # unrelated project. Keeping storage tied to the agent's project
    # root means an agent's `runner_list` only ever shows runs that
    # belong to its own session, even when those runs target cmds in
    # other projects.
    # Gate (do NOT rewrite) commands that pipe into filter/pager tools.
    #
    # Why gate instead of silently rewriting: mutating the agent's command
    # and then EXECUTING the mutation is unsafe -- a mis-parse could turn a
    # benign-looking command into a destructive one the agent never wrote
    # and cannot see. So when trailing filter pipes are detected we run
    # NOTHING and return a positive, instructional message telling the agent
    # how to re-issue the command correctly (and pointing at runner_helpers
    # for multi-step work). Pass noScrub:true to bypass and run verbatim.
    raw_cmd = args.cmd
    if not getattr(args, "no_scrub", False):
        analysis = analyze_command(raw_cmd)
        if analysis["shouldGate"]:
            print(
                json.dumps(
                    _build_command_gate(raw_cmd, analysis),
                    indent=2 if getattr(args, "pretty", False) else None,
                )
            )
            return 2
    cmd_to_run = raw_cmd
    run_root = find_run_root(None)
    run_id = gen_run_id()
    rdir = run_dir(run_root, run_id)
    rdir.mkdir(mode=0o700, parents=True, exist_ok=False)

    started_at = int(time.time())
    # Resolve a unique name. Auto-derived names always get a -NNNN suffix
    # so common cmds (go test, make reinstall) don't all collide as "go-test".
    # Explicit names are only suffixed if they collide with existing runs in
    # the same project root -- otherwise the agent's chosen name is honored
    # exactly. Allows runner_list filtering to see distinct runs even when
    # 20+ go-test runs were issued in a session.
    name_explicit = bool(args.name)
    base_name = args.name or _derive_name(cmd_to_run)
    name = _next_unique_name(run_root, base_name, always_suffix=not name_explicit)
    parser_choice = getattr(args, "parser", None) or "auto"

    # Pre-write meta so status calls work immediately, even before the
    # spawned process has produced anything.
    description = getattr(args, "description", None) or None
    meta: dict[str, Any] = {
        "runId": run_id,
        "generation": uuid.uuid4().hex,
        "name": name,
        "description": description,
        "cmd": cmd_to_run,
        "cwd": str(Path(args.cwd or ".").absolute()),
        "startedAt": started_at,
        "endedAt": None,
        "exitCode": None,
        "state": "starting",
        "result": None,
        "fatalMsg": None,
        "killedAt": None,
        "runRoot": str(rdir),
        "parser": parser_choice,
        "restartCount": 0,
        # Records whether this was started in blocking mode. runner_status
        # uses this to decide whether to auto-wait when the run is still
        # active (blocking runs => wait; non-blocking services => return
        # immediately). Lets the agent's protocol be "keep calling
        # runner_status until terminal" without needing a separate wait
        # flag for every call.
        "blockingMode": bool(getattr(args, "blocking", False)),
    }
    _atomic_write_json(rdir / FILE_META, meta)

    pid = _spawn_into(rdir, cmd_to_run, meta["cwd"], name, run_id)
    if pid < 0:
        print(json.dumps({"error": "spawn failed"}), file=sys.stderr)
        return 1

    blocking = bool(getattr(args, "blocking", False))
    start_payload: dict[str, Any] = {
        "runId": run_id,
        "pid": pid,
        "name": name,
        "startedAt": started_at,
        "runRoot": str(rdir),
        "blocking": blocking,
    }

    if not blocking:
        print(json.dumps(start_payload))
        return 0

    return _block_until_terminal(rdir, start_payload, args.pretty if hasattr(args, "pretty") else False)


def _remove_for_restart(path):
    """Allow transient Windows sharing violations during TUI log refresh."""
    for attempt in range(25):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if not IS_WINDOWS or attempt == 24:
                raise
            time.sleep(0.02)


def cmd_restart(args: argparse.Namespace) -> int:
    """Restart an existing run: kill the current process group, wipe state,
    and re-spawn the same cmd/cwd/name under the same runId.

    Designed for managing long-running services (dev servers, watchers,
    file pollers) where the agent wants to refresh the process without
    juggling a new runId. Wipes stdout/stderr/events/tracker so a fresh
    run starts clean. Bumps meta.restartCount.
    """
    rdir = _resolve_run_dir(args)
    if rdir is None:
        return 1
    with run_lock(rdir):
        meta = _read_json(rdir / FILE_META, default={})
        if not meta:
            print(json.dumps({"error": f"run {args.run_id} has no meta.json"}), file=sys.stderr)
            return 1
        cmd = meta.get("cmd")
        cwd = meta.get("cwd")
        name = meta.get("name", "run")
        run_id = meta["runId"]
        if not cmd:
            print(json.dumps({"error": "meta has no cmd to re-run"}), file=sys.stderr)
            return 1
        if meta.get("agentRuntime"):
            raise ValueError("Use the agent tool with runId and ask to continue a conversation")
        killed = stop_process(meta)
        if not killed and meta.get("state") != "exited" and run_alive(meta):
            raise RuntimeError("Previous run is still finalizing")
        if killed:
            now = int(time.time())
            meta.update(state="exited", exitCode=-9, result="failed", endedAt=now, killedAt=now)
            _atomic_write_json(rdir / FILE_META, meta)
        for filename in (FILE_STDOUT, FILE_STDERR, FILE_TRACKER, FILE_LIST_CACHE):
            _remove_for_restart(rdir / filename)

        # Reset meta but preserve identity + restart history
        restart_count = int(meta.get("restartCount", 0)) + 1
        started_at = int(time.time())
        parser_choice = meta.get("parser", "auto")
        new_meta: dict[str, Any] = {
            "runId": run_id,
            "generation": uuid.uuid4().hex,
            "name": name,
            "description": meta.get("description"),
            "cmd": cmd,
            "cwd": cwd,
            "startedAt": started_at,
            "endedAt": None,
            "exitCode": None,
            "state": "starting",
            "result": None,
            "fatalMsg": None,
            "killedAt": None,
            "runRoot": str(rdir),
            "parser": parser_choice,
            "restartCount": restart_count,
            "blockingMode": meta["blockingMode"],
            "previousEndedAt": meta.get("endedAt"),
            "previousExitCode": meta.get("exitCode"),
            "previousResult": meta.get("result"),
        }
        _atomic_write_json(rdir / FILE_META, new_meta)

    new_pid = _spawn_into(rdir, cmd, cwd, name, run_id)
    if new_pid < 0:
        print(json.dumps({"error": "respawn failed"}), file=sys.stderr)
        return 1

    payload = {
        "runId": run_id,
        "pid": new_pid,
        "name": name,
        "restartedAt": started_at,
        "restartCount": restart_count,
        "killedPreviousPid": killed,
        "runRoot": str(rdir),
    }
    print(json.dumps(payload))
    return 0
