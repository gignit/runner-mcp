from __future__ import annotations

from collections import deque
from itertools import islice
from pathlib import Path

from .identity import PREFIX
from .parsing import _read_log_line
from .settings import FILE_STDERR, FILE_STDOUT

# Shared by both streams and any embedded search. Never applied to files on disk.
PREVIEW_CHARS = 64_000


def last_output_at(rdir: Path) -> int | None:
    """Provider events on stderr count as activity while rendered stdout is quiet."""
    latest = None
    for name in (FILE_STDOUT, FILE_STDERR):
        try:
            stamp = int((rdir / name).stat().st_mtime)
        except OSError:
            continue
        if latest is None or stamp > latest:
            latest = stamp
    return latest


def fit_preview(groups: list[list[str]], budget: int) -> bool:
    """Share space among displayed lines, keeping short lines whole and both ends of long ones."""
    lengths = [len(line) for group in groups for line in group]
    if sum(lengths) <= budget:
        return False

    # Redistribute unused space from shorter lines. The existing 400-line
    # windows leave room for every line number, even with two busy streams.
    for i, size in enumerate(sorted(lengths)):
        width = budget // (len(lengths) - i)
        if size > width:
            break
        budget -= size

    marker = " …[omitted]… " if width >= 32 else "…"
    left = (width - len(marker)) // 2
    right = width - len(marker) - left
    for group in groups:
        for i, line in enumerate(group):
            if len(line) > width:
                # A verbose section can contain thousands of events.
                if width <= len(marker) + 1:
                    group[i] = (line[:width - 1] + "…") if width else ""
                else:
                    group[i] = line[:left] + marker + line[-right:]
    return True


def _count_lines(path: Path, *, include_partial: bool = True) -> int:
    """Count CR, LF, CRLF and a final unterminated line like the text readers."""
    try:
        with path.open("rb") as f:
            count = 0
            last = b""
            for chunk in iter(lambda: f.read(65536), b""):
                count += chunk.count(b"\n") + chunk.count(b"\r") - chunk.count(b"\r\n")
                if last == b"\r" and chunk.startswith(b"\n"):
                    count -= 1
                last = chunk[-1:]
            return count + int(include_partial and last not in (b"", b"\r", b"\n"))
    except OSError:
        return 0


def _read_last_lines(path: Path, n: int) -> list[str]:
    """Read the last n lines without accumulating the whole log."""
    if n <= 0:
        return []
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            return [_read_log_line(line) for line in deque(f, maxlen=n)]
    except OSError:
        return []


def log_preview(path: Path, stream: str) -> dict:
    """Keep short logs whole and the true first and last lines of large logs."""
    full, edge = 400, 80
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            first = list(islice(f, full))
            if not first:
                return {}
            total = len(first)
            tail = deque(first[-edge:], maxlen=edge)
            for line in f:
                total += 1
                tail.append(line)
    except OSError:
        return {}

    result = {"stdoutTotalLines": total} if stream == "stdout" else {}
    if total <= full:
        result[stream] = _number_lines(first, 1)
    else:
        omitted = total - 2 * edge
        start, end = edge + 1, total - edge
        result[stream] = (
            _number_lines(first[:edge], 1)
            + [f"... <{omitted} lines omitted; lines {start}..{end}> ..."]
            + _number_lines(list(tail), end + 1)
        )
        result[stream + "OmittedLines"] = omitted
        result[stream + "OmittedRange"] = {"fromLine": start, "toLine": end}
        result[stream + "Hint"] = f"Search omitted lines with {PREFIX}_grep and stream={stream}."
    return result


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
    return [f"{start + i:>{width}}: {_read_log_line(line)}" for i, line in enumerate(lines)]


def _read_line_range(path: Path, start: int, end: int, *, tail: int | None = None) -> list[str]:
    if not path.exists():
        return []
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            lines = islice(f, start - 1, end)
            return [_read_log_line(line) for line in (deque(lines, maxlen=tail) if tail else lines)]
    except OSError:
        return []
