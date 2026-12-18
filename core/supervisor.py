from __future__ import annotations

import argparse
import os
import sqlite3
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .lifecycle import process_stamp
from .parsing import build_sections, parse_events
from .settings import (
    FILE_META,
    FILE_PID,
    FILE_STDERR,
    FILE_STDOUT,
    IS_WINDOWS,
    _win,
)
from .storage import (
    _atomic_write_json,
    _index_register,
    _read_json,
    run_lock,
    update_run,
)


def _set_pty_winsize(fd: int, rows: int = 50, cols: int = 200) -> None:
    """Set the window size on a pty slave fd.

    Programs that consult the terminal width (COLUMNS / ioctl TIOCGWINSZ) to
    decide where to wrap -- pterm tables, `go test` progress, column(1) --
    otherwise assume 80 columns on a fresh pty and hard-wrap the captured
    log. A wide window keeps the captured output close to what a real wide
    terminal would show.
    """
    winsize = struct.pack("HHHH", rows, cols, 0, 0)
    import fcntl  # local import: only needed on the pty spawn path
    import termios

    fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)


def _spawn_into(rdir: Path, cmd: str, cwd: str | None, name: str, run_id: str) -> int:
    """Launch a detached worker, then wait for its process identity."""
    meta_path = rdir / FILE_META
    meta = _read_json(meta_path)
    try:
        (rdir / FILE_STDOUT).touch()
        (rdir / FILE_STDERR).touch()
        (rdir / FILE_PID).unlink(missing_ok=True)
        _index_register(run_id, rdir)
        if IS_WINDOWS:
            mode = _win.launch_supervisor(
                Path(__file__).with_name("runner_core.py"), rdir, cmd, cwd, name, run_id
            )
        else:
            child = _launch_posix(rdir)
    except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        # Only a failed launch is terminal. A slow acknowledgement below
        # can still belong to a live command and must not be marked failed.
        update_run(
            rdir,
            meta,
            state="exited",
            result="failed",
            exitCode=-1,
            endedAt=int(time.time()),
            fatalMsg=str(exc),
        )
        raise

    if IS_WINDOWS:
        update_run(rdir, meta, detach=mode)
        return _wait_for_windows_pid(rdir / FILE_PID)

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        current = _read_json(meta_path) or {}
        if current.get("state") != "starting":
            return current.get("pid") or -1
        if child.poll() is not None:
            update_run(
                rdir, current, state="exited", result="failed", exitCode=-1, endedAt=int(time.time())
            )
            return -1
        time.sleep(0.025)
    raise RuntimeError(f"Startup pending for {run_id}, check status before retrying")


def _launch_posix(rdir: Path) -> subprocess.Popen:
    # The supervisor owns its own session and no client pipes. It runs
    # synchronously in a new interpreter, never inside the MCP transport.
    return subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("runner_core.py")),
            "_supervise",
            "--run-dir",
            str(rdir),
        ],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _supervise_posix(rdir: Path) -> int:
    import pty
    import select

    meta_path = rdir / FILE_META
    stdout_path, stderr_path = rdir / FILE_STDOUT, rdir / FILE_STDERR
    meta = _read_json(meta_path)
    cmd, cwd, run_id = meta["cmd"], meta["cwd"], meta["runId"]
    env = dict(os.environ)
    env["RUNNER_RUN_ID"] = run_id
    env["RUNNER_RUN_ROOT"] = str(rdir)
    env["RUNNER_PYTHON"] = sys.executable

    # Run the child under PSEUDO-TERMINALS so its (and its whole descendant
    # tree's) stdout/stderr are line-buffered instead of block-buffered.
    #
    # Why: libc / Go / ssh / most programs switch stdout to FULL block
    # buffering (4-8 KiB) when it is NOT a tty -- e.g. a plain log file. The
    # effect is that output for long-running children (a remote `go build`,
    # a test suite, an ssh session) accumulates in the child's internal
    # buffer and only reaches stdout.log in big bursts (often only at exit),
    # so the live tail (runner-mcp TUI, runner_status delta) shows nothing for
    # long stretches. Giving the child a tty makes it line-buffer, so each
    # line lands in stdout.log immediately and the live view stays current.
    #
    # We allocate TWO ptys (stdout + stderr) so the two streams stay
    # separate in their respective log files, and pump master -> file in a
    # select loop until both close. Buffering at the file layer is line-
    # flushed below.
    out_log = open(str(stdout_path), "ab", buffering=0)
    err_log = open(str(stderr_path), "ab", buffering=0)

    out_master, out_slave = pty.openpty()
    err_master, err_slave = pty.openpty()
    # Best-effort: widen the pty so programs that query COLUMNS don't hard-
    # wrap output at 80 cols in the captured log.
    try:
        _set_pty_winsize(out_slave)
        _set_pty_winsize(err_slave)
    except Exception:
        pass

    devnull = os.open(os.devnull, os.O_RDONLY)
    proc = subprocess.Popen(
        cmd,
        # Inherit the detached supervisor's group so an explicit kill
        # still has a verifiable leader if the shell exits before its children.
        shell=True,
        stdin=devnull,
        stdout=out_slave,
        stderr=err_slave,
        env=env,
        cwd=cwd or None,
        executable="/bin/bash",
        close_fds=True,
    )
    # The slave ends belong to the child now; close ours so the masters see
    # EOF when the child exits.
    os.close(out_slave)
    os.close(err_slave)
    os.close(devnull)

    meta = update_run(
        rdir,
        meta,
        pid=proc.pid,
        pidCreatedAt=process_stamp(proc.pid),
        processGroup=os.getpgrp(),
        supervisorPid=os.getpid(),
        supervisorCreatedAt=process_stamp(os.getpid()),
        state="running",
    )

    # Pump both pty masters -> log files until EOF on both. PTY masters
    # deliver data as the child writes lines, so the log files grow live.
    open_masters = {out_master: out_log, err_master: err_log}
    capture_error = None
    while open_masters:
        try:
            ready, _, _ = select.select(list(open_masters.keys()), [], [])
        except (OSError, ValueError) as exc:
            capture_error = str(exc)
            break
        for fd in ready:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                # PTY master read raises EIO when the slave side has fully
                # closed -- treat as EOF for this stream.
                chunk = b""
            if not chunk:
                os.close(fd)
                open_masters.pop(fd).close()
                continue
            try:
                if open_masters[fd].write(chunk) != len(chunk):
                    capture_error = "Short write to log"
            except OSError as exc:
                capture_error = str(exc)

    rc = proc.wait()
    if capture_error:
        update_run(rdir, meta, fatalMsg=capture_error)
        rc = rc or 1
    _finalize_run(meta_path, stdout_path, rc, meta, pid=proc.pid)
    return 0


def _finalize_run(
    meta_path: Path, stdout_path: Path, rc: int, meta: dict[str, Any], pid: int | None = None
) -> None:
    """Record a finished run: exit code, end time, and success/failed result
    (failed on a non-zero exit, a failed section, or a section left open).

    `pid` is the process this finalizer owned. meta.json is re-read at the
    last moment and left untouched when it no longer names that pid: the run
    dir was reused (a new sub-agent turn, a restart) while this process was
    exiting, and writing here would stamp the old run's exit over the new
    one. The log parse runs BEFORE that re-read so the check and the write
    are adjacent."""
    ended_at = int(time.time())
    try:
        events = (
            []
            if meta.get("agentRuntime")
            else parse_events(stdout_path, parser_hint=meta.get("parser", "auto"))
        )
        sections = build_sections(events)
        any_failed = any(s.status == "failed" for s in sections)
        any_open = any(s.status == "running" for s in sections)
    except Exception as exc:
        update_run(meta_path.parent, meta, fatalMsg=f"Output parser failed: {exc}")
        any_failed = True
        any_open = False

    with run_lock(meta_path.parent):
        expected = meta.get("generation")
        latest = _read_json(meta_path)
        if not latest or latest.get("generation") != expected:
            return
        if pid is not None and latest.get("pid") != pid:
            return
        if latest.get("killedAt"):
            return
        meta = latest
        meta["endedAt"] = ended_at
        meta["exitCode"] = rc
        meta["state"] = "exited"
        if rc != 0 or any_failed or any_open:
            meta["result"] = "failed"
        else:
            meta["result"] = "success"
        _atomic_write_json(meta_path, meta)


# Windows: how long the caller waits for the detached supervisor to report
# the command's PID. Longer than POSIX: a fresh Python plus the shell
# take ~0.5-1s to start, and the WMI fallback adds PowerShell's start-up.
WIN_PID_WAIT_SEC = 15.0


def _wait_for_windows_pid(pid_path: Path) -> int:
    deadline = time.time() + WIN_PID_WAIT_SEC
    while time.time() < deadline:
        if pid_path.exists():
            break
        time.sleep(0.05)
    try:
        return int(pid_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return -1


def cmd_supervise(args: argparse.Namespace) -> int:
    """Internal (Windows): the detached half of a spawn. Runs in its own
    process outside the agent's job, joins a per-run Job Object so a kill
    takes the whole tree, runs the command through the resolved shell with
    both streams pumped live into the logs, then finalizes meta.json."""
    rdir = Path(args.run_dir)
    if not IS_WINDOWS:
        current = _read_json(rdir / FILE_META)
        if not current or current["state"] != "starting":
            raise ValueError("Run is not awaiting startup")
        try:
            return _supervise_posix(rdir)
        except OSError as exc:
            update_run(
                rdir,
                current,
                state="exited",
                exitCode=-1,
                endedAt=int(time.time()),
                result="failed",
                fatalMsg=str(exc),
            )
            return 1
    meta_path = rdir / FILE_META
    stdout_path = rdir / FILE_STDOUT
    stderr_path = rdir / FILE_STDERR
    pid_path = rdir / FILE_PID
    spec = _win.read_spec(rdir)
    run_id = spec["runId"]

    env = dict(spec.get("env") or os.environ)
    env["RUNNER_RUN_ID"] = run_id
    env["RUNNER_RUN_ROOT"] = str(rdir)
    env["RUNNER_PYTHON"] = sys.executable
    # Pipes, not ptys: ask the common runtimes to flush per line, and give
    # width-aware tools the same 200 columns the POSIX pty gets.
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("COLUMNS", "200")
    # The interpreter runner runs on, for runnerlog.sh and scripts (python3
    # on Windows is often the Store stub).

    job_name = f"Local\\runner-mcp-{run_id}-{os.getpid()}"
    job = _win.create_own_job(job_name)
    kind, exe = _win.resolve_shell()
    meta = _read_json(meta_path) or {}
    meta["supervisorPid"] = os.getpid()
    meta["jobName"] = job_name if job else None
    meta["shell"] = kind
    meta["shellPath"] = exe
    update_run(
        rdir,
        meta,
        supervisorPid=os.getpid(),
        supervisorCreatedAt=_win.process_create_time(os.getpid()),
        jobName=meta["jobName"],
        shell=kind,
        shellPath=exe,
    )

    started_pid: list[int] = []

    def on_started(proc) -> None:
        started_pid.append(proc.pid)
        m = _read_json(meta_path) or meta
        m["pid"] = proc.pid
        m["pidCreatedAt"] = _win.process_create_time(proc.pid)
        m["state"] = "running"
        update_run(rdir, meta, pid=proc.pid, pidCreatedAt=m["pidCreatedAt"], state="running")
        pid_path.write_text(str(proc.pid))

    rc = _win.run_child(
        _win.shell_argv(kind, exe, spec["cmd"]), spec.get("cwd"), env, stdout_path, stderr_path, on_started
    )
    if not pid_path.exists():
        # The command never started; give the caller something to read.
        pid_path.write_text("0")
    _finalize_run(
        meta_path,
        stdout_path,
        rc,
        _read_json(meta_path) or meta,
        pid=started_pid[0] if started_pid else None,
    )
    return 0
