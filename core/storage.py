from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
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


def check_cwd(cwd: Path) -> None:
    """Catch a missing execution directory before allocating or replacing a run."""
    if not cwd.is_dir():
        raise ValueError(f"cwd must be an existing directory: {cwd}")


def project_root(cwd: Path | None = None) -> Path:
    """Resolve the storage scope without creating anything during a lookup."""
    start = (cwd or Path.cwd()).resolve()
    for parent in (start, *start.parents):
        if (parent / ".git").exists():
            return parent / RUNNER_DIRNAME
    return RUNNER_GLOBAL


def scope_root(cwd: str | None) -> Path:
    """An explicit list/purge scope must exist before we walk its ancestors."""
    if cwd is not None and not cwd.strip():
        raise ValueError("cwd must be an existing directory")
    directory = Path(cwd) if cwd is not None else Path.cwd()
    check_cwd(directory)
    return find_run_root(directory, create=False)


def find_run_root(cwd: Path | None = None, *, create: bool = True) -> Path:
    root = project_root(cwd)
    if root.is_symlink():
        raise ValueError("Refusing symlinked run root")
    if not create:
        return root
    root.mkdir(parents=True, exist_ok=True)
    if root != RUNNER_GLOBAL:
        _ensure_in_git_exclude(root.parent, RUNNER_DIRNAME)
    return root


def _ensure_in_git_exclude(git_root: Path, entry: str) -> None:
    """Add `entry` to <git_root>/.git/info/exclude if not already present.

    Best-effort: silently no-ops on any error (we never want a missing
    exclude file to block a run).
    """
    git_exclude = git_root / ".git" / "info" / "exclude"
    try:
        if (git_root / ".git").is_file():
            # Worktrees and submodules have a gitfile. Ask Git for the shared exclude path.
            result = subprocess.run(
                ["git", "-C", str(git_root), "rev-parse", "--git-path", "info/exclude"],
                # The MCP worker's stdin is a live cancellation pipe. On Windows
                # passing it to Git can hang even the timeout cleanup.
                stdin=subprocess.DEVNULL,
                env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                capture_output=True,
                timeout=3,
                check=True,
            )
            git_exclude = git_root / os.fsdecode(result.stdout).rstrip("\r\n")
        git_exclude.parent.mkdir(parents=True, exist_ok=True)
        content = git_exclude.read_bytes().decode("utf-8", errors="replace") if git_exclude.exists() else ""
        for line in content.splitlines():
            stripped = line.strip()
            if stripped == entry or stripped == "/" + entry:
                return
        with git_exclude.open("a", encoding="utf-8") as f:
            if content and not content.endswith("\n"):
                f.write("\n")
            f.write(entry + "\n")
    except (OSError, subprocess.SubprocessError):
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


class RunChanged(RuntimeError):
    """A concurrent restart, redirect or purge invalidated the snapshot."""


def update_run(rdir: Path, expected: dict, **changes) -> dict:
    """Merge a field-level update only into the generation that produced it."""
    with run_lock(rdir):
        latest = _read_json(rdir / FILE_META) or {}
        if not latest or latest.get("generation") != expected.get("generation"):
            raise RunChanged("Run changed during operation. Refresh its status.")
        if latest.get("state") == "exited" and "state" in changes:
            return latest
        latest.update(changes)
        _atomic_write_json(rdir / FILE_META, latest)
        return latest


def owned_metadata(path: Path, run_id: str) -> dict | None:
    if not _is_runner_run_id(run_id) or path.name != run_id or not path.is_absolute():
        return None
    if path.is_symlink() or path.parent.is_symlink() or not path.is_dir():
        return None
    if path.parent != RUNNER_GLOBAL and path.parent.name != RUNNER_DIRNAME:
        return None
    file = path / FILE_META
    if file.is_symlink() or not file.is_file():
        return None
    meta = _read_json(file)
    if (
        isinstance(meta, dict)
        and meta.get("runId") == run_id
        and meta.get("runRoot") == str(path)
        and isinstance(meta.get("generation"), str)
        and meta["generation"]
        and meta.get("state") in ("starting", "running", "exited")
        and isinstance(meta.get("name", ""), str)
        and all(type(meta.get(key)) in (int, type(None)) for key in ("pid", "supervisorPid", "endedAt"))
        and type(meta.get("startedAt", 0)) is int
    ):
        return meta
    return None


REFERENCE = "reference.json"


def publish_run(path: Path, meta: dict, origin: Path) -> None:
    """Publish a new run before launching it. Only its execution project owns data."""
    if origin == path.parent:
        _atomic_write_json(path / FILE_META, meta)
        return
    entry = origin / path.name
    meta["originRunnerDir"] = str(origin)
    entry.mkdir(mode=0o700)
    try:
        _atomic_write_json(entry / REFERENCE, {"runId": path.name, "remoteRunnerDir": str(path.parent)})
        _atomic_write_json(path / FILE_META, meta)
    except OSError:
        (entry / REFERENCE).unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            entry.rmdir()
        raise


def valid_root(root: Path) -> bool:
    return (
        root.is_absolute()
        and (root == RUNNER_GLOBAL or root.name == RUNNER_DIRNAME)
        and ".." not in root.parts
        and not root.is_symlink()
        and root.resolve() == root
    )


def reference_target(entry: Path) -> Path | None:
    """Read a single local pointer. Call resolve_entry before using its target."""
    file = entry / REFERENCE
    if not _is_runner_run_id(entry.name) or entry.is_symlink() or not file.is_file() or file.is_symlink():
        return None
    if (entry / FILE_META).exists() or not valid_root(entry.parent):
        return None
    data = _read_json(file)
    if not isinstance(data, dict) or data.get("runId") != entry.name:
        return None
    value = data.get("remoteRunnerDir")
    if not isinstance(value, str) or "\0" in value:
        return None
    root = Path(value)
    if root == entry.parent or not root.is_absolute() or ".." in root.parts:
        return None
    if root != RUNNER_GLOBAL and root.name != RUNNER_DIRNAME:
        return None
    return root / entry.name


def resolve_entry(entry: Path) -> tuple[Path, dict] | None:
    """Return one validated snapshot. Follow only a reciprocal, single-hop reference."""
    meta = owned_metadata(entry, entry.name)
    if meta is not None:
        return entry, meta
    target = reference_target(entry)
    if target is not None:
        try:
            if valid_root(target.parent):
                meta = owned_metadata(target, entry.name)
                if meta and meta.get("originRunnerDir") == str(entry.parent):
                    return target, meta
        except (OSError, RuntimeError):
            # A disconnected project must not break the entire scoreboard.
            pass
    return None


def run_context(path: Path, meta: dict | None = None, viewer: Path | None = None) -> dict:
    """Remote is relative to the reader. Never persist it in shared metadata or cache."""
    if meta is None:
        meta = _read_json(path / FILE_META) or {}
    context = {}
    if meta.get("remote"):
        context["remote"] = meta["remote"]
    if path.parent != (viewer or project_root()):
        context.update(remoteSession=True, cwd=meta.get("cwd"), runRoot=str(path))
    elif meta.get("cwd") and meta["cwd"] != str(Path.cwd()):
        context["cwd"] = meta["cwd"]
    return context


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
        except (FileNotFoundError, ValueError, RecursionError):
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
    primary = project_root()
    local = primary / run_id
    indexed = _index_lookup(run_id)
    # A reference must still match the destination, even on an index hit.
    # For all other callers retain direct by-ID access across projects.
    if reference_target(local) is not None:
        resolved = resolve_entry(local)
        if resolved is None:
            raise ValueError(f"Run {run_id} is unavailable in its execution project")
        path, _ = resolved
        if indexed != path:
            _index_register(run_id, path)
        return path
    if indexed and owned_metadata(indexed, run_id):
        return indexed

    # Recover an index lost between clients. A nested checkout can have a
    # parent project's run above its own nearest Git root.
    cwd = Path(getattr(args, "cwd", None) or ".").resolve()
    roots = (project_root(cwd), primary, RUNNER_GLOBAL, *(p / RUNNER_DIRNAME for p in cwd.parents))
    for root in dict.fromkeys(roots):
        resolved = resolve_entry(root / run_id)
        if resolved is not None:
            path, _ = resolved
            _index_register(run_id, path)
            return path
    if not quiet:
        print(json.dumps({"error": f"Run {run_id} not found"}), file=sys.stderr)
    return None
