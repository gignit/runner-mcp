from __future__ import annotations

from pathlib import Path

from .parsing import _read_log_line


def _count_lines(path: Path) -> int:
    """Cheap line counter -- byte-iterate, count newlines."""
    if not path.exists():
        return 0
    try:
        n = 0
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                n += chunk.count(b"\n")
        return n
    except OSError:
        return 0


def _read_last_lines(path: Path, n: int) -> list[str]:
    """Read the last n lines of a text file efficiently."""
    if not path.exists() or n <= 0:
        return []
    try:
        # Simple approach: read all, take last n. Cheap for typical log sizes.
        with path.open("r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return [_read_log_line(l) for l in lines[-n:]]
    except OSError:
        return []


def _read_all_lines(path: Path, hard_cap: int) -> list[str]:
    """Read up to `hard_cap` lines from a text file. Returns empty list if
    the file doesn't exist or can't be read. Bounded so a runaway log
    can't load gigabytes into memory.
    """
    if not path.exists() or hard_cap <= 0:
        return []
    try:
        out: list[str] = []
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= hard_cap:
                    break
                out.append(_read_log_line(line))
        return out
    except OSError:
        return []


def _number_lines(lines: list[str], start: int) -> list[str]:
    """Prefix each line with its 1-based file line number, padded so the
    column of the actual text stays visually aligned. The format is
    `   42: <text>` -- the agent can read the number to know exactly
    which file line it's looking at, and gaps in numbering make
    omitted regions self-evident.
    """
    if not lines:
        return []
    last_no = start + len(lines) - 1
    width = max(4, len(str(last_no)))
    return [f"{start + i:>{width}}: {line}" for i, line in enumerate(lines)]


def _read_line_range(path: Path, start: int, end: int, *, tail: int | None = None) -> list[str]:
    if not path.exists():
        return []
    try:
        lines: list[str] = []
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f, start=1):
                if i < start:
                    continue
                if i > end:
                    break
                lines.append(_read_log_line(line))
        if tail is not None and len(lines) > tail:
            lines = lines[-tail:]
        return lines
    except OSError:
        return []
