from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

from .lifecycle import _process_alive
from .settings import FILE_META
from .storage import (
    _read_json,
    _resolve_run_dir,
    find_run_root,
    index,
    owned_run,
    run_lock,
)


def cmd_purge(args: argparse.Namespace) -> int:
    """Only remove verified, inactive runs, including for single-ID requests."""
    root = find_run_root(Path(args.cwd) if args.cwd else None)
    if args.run_id is not None:
        target = _resolve_run_dir(args)
        if target is None:
            return 1
        paths = [target]
        root = target.parent
    else:
        paths = sorted(root.iterdir())
    if args.older_than < 0:
        raise ValueError("olderThan must be nonnegative")
    active, filtered, removed, errors = [], [], [], []
    for path in paths:
        if not owned_run(path, path.name):
            continue
        with run_lock(path):
            if not owned_run(path, path.name):
                continue
            meta = _read_json(path / FILE_META)
            item = {"runId": path.name, "name": meta.get("name"), "result": meta.get("result")}
            if meta.get("state") != "exited" or _process_alive(
                meta.get("pid") or 0, meta.get("pidCreatedAt")
            ):
                active.append(dict(item, state=meta.get("state"), pid=meta.get("pid")))
                continue
            end = meta.get("endedAt") or time.time()
            if args.older_than and time.time() - end < args.older_than:
                filtered.append(dict(item, reason="too recent"))
                continue
            if args.result and args.result != item["result"]:
                filtered.append(dict(item, reason="result mismatch"))
                continue
            try:
                size = _dir_size(path)
                shutil.rmtree(path)
            except OSError as error:
                errors.append(dict(item, error=str(error)))
                continue
            with index() as db:
                db.execute("DELETE FROM runs WHERE id=?", (path.name,))
            removed.append(dict(item, freedBytes=size, durationSec=end - (meta.get("startedAt") or end)))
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
