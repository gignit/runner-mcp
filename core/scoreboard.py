from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

from .lifecycle import _TURN_RESULT, _agent_turn_state, run_alive, synthesize_run_state
from .logs import _count_lines
from .parsing import _read_log_line, build_sections, parse_events
from .search import _detect_endpoints, compact_endpoints
from .session import _maybe_capture_agent_session
from .settings import (
    AGENT_STALL_SEC,
    FILE_LIST_CACHE,
    FILE_META,
    FILE_STDERR,
    FILE_STDOUT,
)
from .storage import (
    _atomic_write_json,
    _read_json,
    reference_target,
    resolve_entry,
    run_context,
    scope_root,
    update_run,
)

_LIST_CACHE_VERSION = 5


def _list_cache_key(d: Path, generation: str) -> dict[str, Any]:
    """Fingerprint of every input cmd_list derives a scoreboard entry from.
    Any append to the logs or rewrite of meta.json changes size/mtime and
    invalidates the cached entry."""
    key: dict[str, Any] = {"v": _LIST_CACHE_VERSION, "generation": generation}
    for label, name in (("meta", FILE_META), ("stdout", FILE_STDOUT), ("stderr", FILE_STDERR)):
        try:
            st = (d / name).stat()
            key[label] = [st.st_size, st.st_mtime_ns]
        except OSError:
            key[label] = None
    return key


def _load_list_entry_cache(d: Path, key: dict) -> dict[str, Any] | None:
    """Return the cached scoreboard entry for a run, or None when absent or
    stale. Only terminal runs are ever cached (see cmd_list), so a hit means
    the expensive parse/synthesize/extract work can be skipped entirely."""
    cached = _read_json(d / FILE_LIST_CACHE)
    if not isinstance(cached, dict) or cached.get("key") != key:
        return None
    entry = cached.get("entry")
    if not isinstance(entry, dict) or entry.get("runId") != d.name:
        return None
    return entry if isinstance(entry.get("name"), str) and isinstance(entry.get("startedAt"), int) else None


def _save_list_entry_cache(d: Path, key: dict, entry: dict[str, Any]) -> None:
    """Best-effort persist; a failed cache write must never break listing."""
    try:
        _atomic_write_json(d / FILE_LIST_CACHE, {"key": key, "entry": entry})
    except OSError:
        pass


def _stream_idle_sec(d: Path, now: int) -> int | None:
    """Seconds since EITHER output stream last changed.

    idle = now - max(mtime(stdout.log), mtime(stderr.log)).

    Using the max (most-recent) of the two is deliberate: an agent turn can
    go quiet on stdout for a long time while still healthy -- a long tool
    call (build/test/deploy) or model thinking produces raw NDJSON on
    stderr with nothing rendered to stdout yet. The render pipeline mirrors
    every opencode event to stderr, so stderr keeps advancing as long as the
    backend emits ANYTHING. Only when BOTH streams have gone silent has the
    backend genuinely stopped producing output. Returns None when neither
    log exists (can't judge)."""
    latest: int | None = None
    for name in (FILE_STDOUT, FILE_STDERR):
        try:
            m = int((d / name).stat().st_mtime)
        except OSError:
            continue
        if latest is None or m > latest:
            latest = m
    if latest is None:
        return None
    return max(0, now - latest)


def _reconcile_running_meta(d: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """If meta says 'running' but the PID is gone, persist the crash to disk.

    cmd_status self-heals a dead-pid run by writing state=exited back to
    meta.json (see _block/_status paths). cmd_list must do the same, or a
    run whose process died without runner updating meta (crash, kill -9,
    reboot) shows 'running' forever in the scoreboard. We rewrite meta.json
    here so the fix is durable and the (meta-fingerprinted) list cache
    invalidates on the next call. Returns the (possibly updated) meta dict.
    Best-effort: a failed write leaves the in-memory correction for this
    call and retries next time."""
    if meta.get("state") != "running":
        return meta
    if run_alive(meta):
        return meta
    meta = dict(meta)
    meta["state"] = "exited"
    if meta.get("exitCode") is None:
        meta["exitCode"] = -1  # unknown: runner never recorded a real code
    if meta.get("endedAt") is None:
        try:
            meta["endedAt"] = int((d / FILE_STDOUT).stat().st_mtime)
        except OSError:
            meta["endedAt"] = int(time.time())
    try:
        meta = update_run(
            d, meta, state="exited", endedAt=meta["endedAt"], exitCode=meta["exitCode"], result="failed"
        )
    except OSError:
        pass
    return meta


def cmd_list(args: argparse.Namespace) -> int:
    """List runs as a scoreboard. For each run, returns enough signal that
    an agent can answer "what's running and is it healthy?" in one call:

      runId, name, state, result, durationSec
      pid, restartCount
      lastLine + lastLineAgeSec  (most recent stdout line and how stale it is)
      stderrCount                (total stderr lines)
      endpoints                  (detected URLs / ports)
      failedSections             (for runs that used sections)

    Each project shows its runs and only the references it initiated.
    """
    project_root = scope_root(args.cwd)
    runs: list[dict[str, Any]] = []
    now = int(time.time())
    for local in sorted(project_root.iterdir(), reverse=True):
        resolved = resolve_entry(local)
        if resolved is None:
            target = reference_target(local)
            if target is not None:
                runs.append(
                    dict(
                        runId=local.name,
                        name="unavailable",
                        state="unavailable",
                        remoteSession=True,
                        remoteRunnerDir=str(target.parent),
                    )
                )
            continue
        d, meta = resolved
        # Self-heal first: if meta says 'running' but the PID is gone, persist
        # state=exited to meta.json NOW (parity with cmd_status). This must
        # happen BEFORE the cache read -- rewriting meta.json bumps its mtime
        # and invalidates any stale 'running' cache entry, so a crashed run
        # can never stay 'running' in the scoreboard.
        meta = _reconcile_running_meta(d, meta)

        # Terminal runs are immutable: their scoreboard entry is cached in
        # the run dir after first computation so history-heavy projects
        # don't re-parse every old log on every list call. The cache is
        # fingerprinted on meta/stdout/stderr size+mtime, so any change
        # falls through to the full computation below.
        # Use the same key for read and write. A delayed write after a
        # restart must still describe the generation we actually read.
        key = _list_cache_key(d, meta["generation"])
        cached_entry = _load_list_entry_cache(d, key) if meta["state"] == "exited" else None
        if cached_entry is not None:
            entry = dict(cached_entry)
            entry["runRoot"] = str(d)
            # lastLineAgeSec drifts with wall time; recompute from mtime
            if "lastLine" in entry:
                try:
                    entry["lastLineAgeSec"] = max(0, now - int((d / FILE_STDOUT).stat().st_mtime))
                except OSError:
                    pass
            runs.append(entry | run_context(d, meta, project_root))
            continue
        # Capture/refresh agent summary for any agent-conversation runs so
        # the scoreboard surfaces sessionId + turn count without the agent
        # having to runner_status each run individually.
        meta = _maybe_capture_agent_session(d, meta)
        # As in status and finalization, a transcript may quote runnerlog examples.
        events = (
            []
            if meta.get("agentRuntime")
            else parse_events(d / FILE_STDOUT, parser_hint=meta.get("parser", "auto"))
        )
        sections = build_sections(events)
        synth = synthesize_run_state(meta, sections)
        # Sub-agent runs: the turn's outcome, from the same deriver the
        # status paths use. Read-only here -- listing never kills.
        turn = _agent_turn_state(d, meta, synth)

        # Last stdout line + age (cheap on small files; for huge files we
        # only read the last 4 KB)
        last_line = ""
        last_line_age: int | None = None
        stdout_path = d / FILE_STDOUT
        if stdout_path.exists():
            try:
                size = stdout_path.stat().st_size
                with stdout_path.open("rb") as f:
                    if size > 4096:
                        f.seek(-4096, 2)
                    chunk = f.read()
                tail = chunk.decode("utf-8", errors="replace").splitlines()
                if tail:
                    last_line = _read_log_line(tail[-1])
                    last_line_age = max(0, now - int(stdout_path.stat().st_mtime))
            except OSError:
                pass

        stderr_count = _count_lines(d / FILE_STDERR)

        entry: dict[str, Any] = {
            "runId": meta["runId"],
            "name": meta.get("name", "run"),
            "state": synth["state"],
            "result": _TURN_RESULT.get(turn["turnState"]) if turn is not None else synth["result"],
            "durationSec": (meta.get("endedAt") or now) - meta.get("startedAt", now),
            "startedAt": meta.get("startedAt"),
            "exitCode": synth["exitCode"],
            "pid": meta.get("pid"),
            "runRoot": str(d),
        }
        if meta.get("description"):
            entry["description"] = meta["description"]
        if meta.get("restartCount"):
            entry["restartCount"] = meta["restartCount"]
        if last_line:
            entry["lastLine"] = last_line
            entry["lastLineAgeSec"] = last_line_age
        if stderr_count:
            entry["stderrCount"] = stderr_count
        endpoints = _detect_endpoints(d)
        if endpoints:
            entry["endpoints"] = endpoints
        failed = [s.name for s in sections if s.status == "failed"]
        if failed:
            entry["failedSections"] = failed
        agent_summary = meta.get("_agentSummary")
        if agent_summary:
            agent_entry: dict[str, Any] = {
                "runtime": agent_summary["runtime"],
                "turn": agent_summary.get("turnCount", 1),
            }
            if agent_summary.get("sessionId"):
                agent_entry["backendSessionId"] = agent_summary["sessionId"]
            entry["agent"] = agent_entry

        if turn is not None:
            entry.setdefault("agent", {"runtime": meta["agentRuntime"]})["turnState"] = turn["turnState"]

        # Liveness flags for sub-agent runs whose process is alive (else
        # _reconcile_running_meta would have flipped it to exited above).
        # Non-destructive either way: we never kill here; the
        # operator/agent decides (runner_kill to reap).
        if synth["state"] == "running" and meta.get("agentRuntime"):
            idle = _stream_idle_sec(d, now)
            if turn is not None and turn["turnState"] != "running":
                # The turn already has its outcome and the backend process
                # simply has not exited (still shutting down, or hung after
                # replying). That is not a stall: nothing is pending, and
                # the reply is available now.
                entry["processLingering"] = True
                entry["agent"]["processLingering"] = True
                if idle is not None:
                    entry["idleSec"] = idle
                    entry["agent"]["idleSec"] = idle
            elif idle is not None and idle >= getattr(args, "stall_sec", AGENT_STALL_SEC):
                # Stall: a turn still in flight with BOTH output streams
                # silent past AGENT_STALL_SEC. The backend stream almost
                # certainly died mid-turn (opencode ends the turn without a
                # reason=stop / error event, leaving the process idle in
                # its event loop). Surface stalled=true + idleSec so the
                # run stops masquerading as a healthy 'running' job.
                entry["stalled"] = True
                entry["idleSec"] = idle
                entry.setdefault("agent", {})["stalled"] = True
                entry["agent"]["idleSec"] = idle

        runs.append(entry | run_context(d, meta, project_root))
        # Only terminal runs are safe to cache: nothing appends to their
        # logs anymore, so the entry can be reused until the files change.
        if synth["state"] == "exited":
            _save_list_entry_cache(d, key, entry)

    # Filters
    if args.state:
        runs = [r for r in runs if r["state"] == args.state]
    if getattr(args, "name", None):
        try:
            name_rx = re.compile(args.name)
        except re.error:
            name_rx = None
        if name_rx is not None:
            runs = [r for r in runs if name_rx.search(r["name"])]
        else:
            runs = [r for r in runs if args.name in r["name"]]
    # Sort by startedAt desc so the freshest runs are at the top
    runs.sort(key=lambda r: r.get("startedAt") or 0, reverse=True)
    if args.limit:
        runs = runs[: args.limit]

    if getattr(args, "mcp", False):
        # Compact after loading the shared cache so TUI output stays intact.
        for entry in runs:
            compact_endpoints(entry)
    print(json.dumps(runs, indent=2 if args.pretty else None))
    return 0
