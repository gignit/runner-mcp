"""Lossless writes to unbuffered log files on POSIX and Windows."""

from typing import BinaryIO


def write_chunk(log: BinaryIO, chunk: bytes) -> None:
    pending = memoryview(chunk)
    while pending:
        written = log.write(pending)
        if not written:
            raise OSError("No progress writing to log")
        pending = pending[written:]


def pump_pipe(src: BinaryIO, log: BinaryIO, errors: list[str]) -> None:
    """Drain even after a write error so the child cannot block on a full pipe."""
    failure = None
    try:
        with src:
            while chunk := src.read(65536):
                try:
                    write_chunk(log, chunk)
                except OSError as exc:
                    failure = failure or str(exc)
    except OSError as exc:
        failure = failure or str(exc)
    if failure:
        errors.append(failure)
