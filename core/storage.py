from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .settings import (
    FILE_META,
    IS_WINDOWS,
    RUNNER_DIRNAME,
    RUNNER_GLOBAL,
    RUNNER_INDEX_FILE,
    STATE_HOME,
)


def find_run_root(cwd: Path | None = None) -> Path:
    """Find the runner storage root for the given working directory.

    Walks up from cwd looking for .git; uses <git_root>/.runner if found.
    Falls back to the global storage dir (RUNNER_GLOBAL, the XDG state dir)
    otherwise.

    When a git root is found, also ensures `.runner` is in
    `<git_root>/.git/info/exclude` so the run-storage directory does not
    show up in `git status` for the host project. We use info/exclude
    (local-only) instead of writing to .gitignore (tracked) so the host
    project's git history isn't polluted by the runner.
    """
    start = cwd if cwd is not None else Path.cwd()
    cur = start.resolve()
    while cur != cur.parent:
        if (cur / ".git").exists():
            root = cur / RUNNER_DIRNAME
            if root.is_symlink():
                raise ValueError("Refusing symlinked run root")
            root.mkdir(parents=True, exist_ok=True)
            _ensure_in_git_exclude(cur, RUNNER_DIRNAME)
            return root
        cur = cur.parent
    RUNNER_GLOBAL.mkdir(parents=True, exist_ok=True)
    return RUNNER_GLOBAL


def _ensure_in_git_exclude(git_root: Path, entry: str) -> None:
    """Add `entry` to <git_root>/.git/info/exclude if not already present.

    Best-effort: silently no-ops on any error (we never want a missing
    exclude file to block a run).
    """
    git_exclude = git_root / ".git" / "info" / "exclude"
    if not git_exclude.parent.exists():
        return
    try:
        if not git_exclude.exists():
            git_exclude.parent.mkdir(parents=True, exist_ok=True)
            git_exclude.touch()
        try:
            content = git_exclude.read_text(encoding="utf-8")
        except OSError:
            content = ""
        for line in content.splitlines():
            stripped = line.strip()
            if stripped == entry or stripped == "/" + entry:
                return
        with git_exclude.open("a", encoding="utf-8") as f:
            if content and not content.endswith("\n"):
                f.write("\n")
            f.write(entry + "\n")
    except OSError:
        pass


def run_dir(run_root: Path, run_id: str) -> Path:
    return run_root / run_id


@contextlib.contextmanager
def index():
    STATE_HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(RUNNER_INDEX_FILE, timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, path TEXT NOT NULL)")
        yield db


def _index_register(run_id: str, run_dir_path: Path) -> None:
    with index() as db:
        db.execute("INSERT OR REPLACE INTO runs VALUES (?,?)", (run_id, str(run_dir_path)))


def _index_lookup(run_id: str) -> Path | None:
    with index() as db:
        row = db.execute("SELECT path FROM runs WHERE id=?", (run_id,)).fetchone()
    return Path(row[0]) if row else None


@contextlib.contextmanager
def run_lock(rdir: Path):
    """Serialize short mutations across workers. Never lock across a spawn or poll."""
    directory = STATE_HOME / "locks"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Bounded stripes survive deletion and replacement of a run directory.
    key = hashlib.sha256(rdir.name.encode()).hexdigest()[:3]
    with (directory / key).open("a+b") as f:
        if IS_WINDOWS:
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def update_run(rdir: Path, expected: dict, **changes) -> dict:
    """Merge a field-level update only into the generation that produced it."""
    with run_lock(rdir):
        latest = _read_json(rdir / FILE_META) or {}
        if not latest or latest.get("generation") != expected.get("generation"):
            raise RuntimeError("Run changed during operation. Refresh its status.")
        if latest.get("state") == "exited" and "state" in changes:
            return latest
        latest.update(changes)
        _atomic_write_json(rdir / FILE_META, latest)
        return latest


def owned_run(path: Path, run_id: str) -> bool:
    if not _is_runner_run_id(run_id) or path.name != run_id or not path.is_absolute():
        return False
    if path.is_symlink() or path.parent.is_symlink() or not path.is_dir():
        return False
    if path.parent != RUNNER_GLOBAL and path.parent.name != RUNNER_DIRNAME:
        return False
    file = path / FILE_META
    if file.is_symlink() or not file.is_file():
        return False
    meta = _read_json(file)
    return (
        isinstance(meta, dict)
        and meta.get("runId") == run_id
        and meta.get("runRoot") == str(path)
        and bool(meta.get("generation"))
    )


def gen_run_id() -> str:
    """Generate a UUIDv7 (time-sortable). RFC 9562."""
    ts_ms = int(time.time() * 1000)
    rand = uuid.uuid4().bytes[6:]
    b = ts_ms.to_bytes(6, "big") + bytes([0x70 | (rand[0] & 0x0F)]) + rand[1:]
    return str(uuid.UUID(bytes=b))


# Pre-compiled UUIDv7 shape check used by cmd_agent to disambiguate
# runner runIds from backend session ids. UUIDv7 has version nibble 7
# at char 14 and variant nibble 8/9/a/b at char 19 (RFC 9562).
_UUIDV7_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _is_runner_run_id(s: str) -> bool:
    """Return True iff s matches the UUIDv7 shape runner issues.

    Used to disambiguate: in cmd_agent, the `--run-id` parameter accepts
    EITHER a runner-issued runId (UUIDv7) OR a backend session id to
    adopt (e.g. opencode 'ses_...'). Anything not matching this shape
    is treated as a backend session id by the adoption codepath.

    The check is intentionally tight (full UUIDv7 spec, not just dashes)
    so that an agent typing a garbled runId fails cleanly instead of
    accidentally being treated as a session id and spawning a new
    conversation.
    """
    return bool(_UUIDV7_RE.fullmatch(s or ""))


def _atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON atomically: temp file then rename."""
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    # On Windows the rename fails while another process has the target open
    # (a status poll reading meta.json); that lasts milliseconds, so retry.
    for attempt in range(50):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if not IS_WINDOWS or attempt == 49:
                raise
            time.sleep(0.02)


def _read_json(path: Path, default: Any = None) -> Any:
    for attempt in range(25):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return default
        except PermissionError:
            if not IS_WINDOWS or attempt == 24:
                return default
            time.sleep(0.02)
    return default


def _resolve_run_dir(args: argparse.Namespace, quiet: bool = False) -> Path | None:
    run_id = args.run_id
    if not _is_runner_run_id(run_id):
        raise ValueError("Expected a runner UUIDv7")
    indexed = _index_lookup(run_id)
    if indexed and owned_run(indexed, run_id):
        return indexed
    cwd = Path(args.cwd) if getattr(args, "cwd", None) else None
    for root in (find_run_root(cwd), RUNNER_GLOBAL):
        path = root / run_id
        if owned_run(path, run_id):
            _index_register(run_id, path)
            return path
    if not quiet:
        print(json.dumps({"error": f"Run {run_id} not found"}), file=sys.stderr)
    return None
