from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import time
from pathlib import Path

from .lifecycle import _agent_turn_state, run_alive
from .settings import FILE_META, FILE_STDERR, FILE_STDOUT
from .storage import (
    REFERENCE,
    _is_runner_run_id,
    _resolve_run_dir,
    find_run_root,
    index,
    reference_target,
    resolve_entry,
    run_context,
    run_lock,
    valid_root,
)


def remove_reference(entry: Path, target: Path) -> int:
    """Only unlink the matching pointer. Never recursively delete a reference directory."""
    if reference_target(entry) != target:
        return 0
    file = entry / REFERENCE
    size = file.stat().st_size
    file.unlink()
    if not any(entry.iterdir()):
        entry.rmdir()
    return size


def cmd_purge(args: argparse.Namespace) -> int:
    """Bulk purge stays local. A specific ID names the authoritative run."""
    root = find_run_root(Path(args.cwd) if args.cwd else None)
    if args.older_than < 0:
        raise ValueError("olderThan must be nonnegative")
    if args.run_id is None:
        paths = sorted(root.iterdir())
    else:
        if not _is_runner_run_id(args.run_id):
            raise ValueError("Expected a runner UUIDv7")
        entry = root / args.run_id
        if reference_target(entry) is None:
            entry = _resolve_run_dir(args)
            if entry is None:
                return 1
        paths = [entry]
    active, filtered, removed, errors = [], [], [], []
    for entry in paths:
        if not _is_runner_run_id(entry.name):
            continue
        with run_lock(entry):
            resolved = resolve_entry(entry)
            if resolved is None:
                target = reference_target(entry)
                if target is None:
                    continue
                item = dict(runId=entry.name, remoteSession=True, remoteRunnerDir=str(target.parent))
                if not args.run_id or args.result or args.older_than:
                    filtered.append(dict(item, reason="unavailable"))
                    continue
                try:
                    size = remove_reference(entry, target)
                    removed.append(dict(item, referenceOnly=True, freedBytes=size))
                except OSError as error:
                    errors.append(dict(item, error=str(error)))
                continue
            path, meta = resolved
            # A reboot or crash may leave running metadata. Check the
            # supervisor too. Never infer death for an incomplete launch.
            alive = run_alive(meta)
            if meta.get("state") == "running" and meta.get("pid") and not alive:
                last_activity = max(
                    (path / f).stat().st_mtime
                    for f in (FILE_META, FILE_STDOUT, FILE_STDERR)
                    if (path / f).is_file()
                )
                meta.update(state="exited", result="failed", endedAt=last_activity)
            item = {
                **run_context(path, meta, root),
                "runId": path.name,
                "name": meta.get("name"),
                "result": meta.get("result"),
            }
            if meta.get("state") != "exited" or alive:
                active.append(dict(item, state=meta.get("state"), pid=meta.get("pid")))
                continue
            end = meta.get("endedAt") or time.time()
            if args.older_than and time.time() - end < args.older_than:
                filtered.append(dict(item, reason="too recent"))
                continue
            if meta.get("agentRuntime"):
                # The renderer may exit zero after a backend failure. Purge has two
                # filters, so an interrupted turn remains eligible for failed.
                turn = _agent_turn_state(path, meta, {"state": "exited"})
                item["result"] = None
                if turn and turn["view"] is not None:
                    item["result"] = "success" if turn["turnState"] == "complete" else "failed"
            if args.result and args.result != item["result"]:
                filtered.append(dict(item, reason="result mismatch"))
                continue
            try:
                if path != entry and not args.run_id:
                    size = remove_reference(entry, path)
                    removed.append(dict(item, referenceOnly=True, freedBytes=size))
                    continue
                size = _dir_size(path)
                shutil.rmtree(path)
            except OSError as error:
                errors.append(dict(item, error=str(error)))
                continue
            removed.append(dict(item, freedBytes=size, durationSec=end - (meta.get("startedAt") or end)))
            origin = meta.get("originRunnerDir")
            if isinstance(origin, str) and origin and "\0" not in origin:
                try:
                    location = Path(origin)
                    if valid_root(location):
                        remove_reference(location / path.name, path)
                except (OSError, RuntimeError) as error:
                    errors.append(dict(item, error=f"Run removed, reference cleanup failed: {error}"))
            try:
                with index() as db:
                    db.execute("DELETE FROM runs WHERE id=?", (path.name,))
            except (OSError, sqlite3.Error) as error:
                errors.append(dict(item, error=f"Directory removed, index cleanup failed: {error}"))
    print(
        json.dumps(
            dict(
                scope=str(root),
                purged=removed,
                errors=errors,
                kept=dict(active=active, filtered=filtered),
                freedBytesTotal=sum(i["freedBytes"] for i in removed),
                summary=dict(
                    purgedCount=len(removed), keptActiveCount=len(active), keptFilteredCount=len(filtered)
                ),
            )
        )
    )
    return int(bool(errors))


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total
