"""Cooperative cancellation for a single CLI request, independent of its run."""

import os
import threading

_disconnected = threading.Event()


def watch_disconnect(fd: int) -> None:
    # Only MCP workers have a control pipe. Use the raw descriptor so a
    # blocked reader never holds the interpreter's stdin lock at shutdown.
    def watch():
        try:
            os.read(fd, 1)
        finally:
            _disconnected.set()

    threading.Thread(target=watch, daemon=True).start()


def wait_interval(seconds: float) -> None:
    if _disconnected.wait(seconds):
        raise SystemExit(0)
