from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .commands import _derive_name
from .config import command_shell, remote_host
from .sanity import sanity_filter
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
    check_cwd,
    find_run_root,
    gen_run_id,
    publish_run,
    run_context,
    run_dir,
    run_lock,
)
from .supervisor import _spawn_into


def _command_settings(cmd, cwd, host, bypass):
    """Resolve and check the same interpreter on initial launch and restart."""
    if host:
        shell, metadata = host["shell"], {"remote": host}
    else:
        kind, shell = command_shell()
        metadata = {"shell": kind, "shellPath": shell}
    if bypass:
        metadata["bypassSanityFilter"] = True
        return metadata, None
    rejection = sanity_filter(cmd, shell, cwd)
    if rejection and host:
        rejection["remote"] = host
        rejection.pop("scriptsDir", None)
        rejection["guidance"] = (
            f"Run one command on {host['alias']}. Put scripts in the project on that host. "
            "Runner captures both streams and the exit code."
        )
    return metadata, rejection


def cmd_start(args: argparse.Namespace) -> int:
    """Spawn a script detached, return JSON {runId, pid, name, startedAt, runRoot}.

    The detached supervisor keeps the process alive so it
    survives the runner CLI's exit. The script's stdout/stderr go to
    log files; it gets its own session so we can kill -9 the process group
    later if needed.

    Blocking starts poll until terminal or BLOCKING_WAIT_SEC. At the limit
    the job continues and stillRunning signals the caller to poll by runId.
    """
    if not args.cmd or not args.cmd.strip():
        print(json.dumps({"error": "cmd required"}), file=sys.stderr)
        return 2

    host = remote_host(args.remote_host, args.cwd, args.cmd) if args.remote_host is not None else None
    cwd = Path.cwd() if host else Path(args.cwd or ".").resolve()
    check_cwd(cwd)
    cmd_to_run = args.cmd
    settings, rejection = _command_settings(cmd_to_run, cwd, host, args.bypass_sanity_filter)
    if rejection:
        print(json.dumps(rejection, indent=2 if args.pretty else None))
        return 2

    origin = find_run_root()
    run_root = find_run_root(cwd)
    run_id = gen_run_id()
    rdir = run_dir(run_root, run_id)
    rdir.mkdir(mode=0o700, parents=True, exist_ok=False)

    started_at = int(time.time())
    name = args.name or _derive_name(cmd_to_run)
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
        "cwd": str(cwd),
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
    meta.update(settings)
    with run_lock(rdir):
        publish_run(rdir, meta, origin)

    pid = _spawn_into(rdir, cmd_to_run, meta["cwd"], name, run_id)

    blocking = bool(getattr(args, "blocking", False))
    start_payload: dict[str, Any] = {
        "runId": run_id,
        "pid": pid,
        "name": name,
        "startedAt": started_at,
        "runRoot": str(rdir),
        "blocking": blocking,
        **run_context(rdir, meta, origin),
    }

    if not blocking:
        print(json.dumps(start_payload))
        return 0

    return _block_until_terminal(rdir, args)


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
        check_cwd(Path(cwd))
        previous = meta.get("remote", {})
        alias = getattr(args, "remote_host", None)
        if alias is None:
            alias = previous.get("alias")
        host = remote_host(alias, previous.get("cwd"), cmd) if alias is not None else None
        settings, rejection = _command_settings(cmd, Path(cwd), host, meta.get("bypassSanityFilter"))
        if rejection:
            print(json.dumps(rejection))
            return 2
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
        new_meta.update(settings)
        if "originRunnerDir" in meta:
            new_meta["originRunnerDir"] = meta["originRunnerDir"]
        _atomic_write_json(rdir / FILE_META, new_meta)

    new_pid = _spawn_into(rdir, cmd, cwd, name, run_id)

    payload = {
        "runId": run_id,
        "pid": new_pid,
        "name": name,
        "restartedAt": started_at,
        "restartCount": restart_count,
        "killedPreviousPid": killed,
        **run_context(rdir, new_meta),
        "runRoot": str(rdir),
    }
    print(json.dumps(payload))
    return 0
