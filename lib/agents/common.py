"""Shared helpers for agent plugins. No backend dependencies."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any


def event_object(raw: str) -> dict | None:
    """Distinguish native stderr from JSONL, including a record still being written.

    A partial tool result may quote any error message. Only plain stderr can
    be classified as a native backend failure. Ignore malformed event objects
    and unrelated JSON values without losing later events.
    """
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return {} if raw.lstrip().startswith("{") else None
    return value if isinstance(value, dict) else {}


def session_matcher(pattern: str):
    """Compile once per backend. A shape match still requires store verification."""
    regex = re.compile(pattern)

    def matches(value: str) -> bool:
        return isinstance(value, str) and regex.fullmatch(value) is not None

    return matches


uuid_session_id = session_matcher(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _current_turn_byte_bounds(rdir: Path, which: str) -> tuple[int, int]:
    """Look up the current-turn byte range on stdout or stderr.

    Reads meta.json on demand (cheap, JSON of a few hundred bytes) and
    delegates to lib.agents.turn_bounds. Returns (0, sys.maxsize) when
    meta is missing or has no agentTurnCursors -- callers then read
    the full file (legacy / fresh-run safe fallback).
    """
    meta_path = rdir / "meta.json"
    if not meta_path.exists():
        return (0, sys.maxsize)
    try:
        with meta_path.open("r", encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, json.JSONDecodeError):
        return (0, sys.maxsize)
    # Lazy import to avoid a circular module load -- this file is loaded
    # by agents/__init__.py at registry build time.
    from . import turn_bounds  # type: ignore[attr-defined]

    return turn_bounds(meta, which)


def _tool_one_liner(ev: dict[str, Any]) -> str:
    """Render a tool event as a single line for recent-tool lists.

    Format: `[tool: NAME] description -> N lines (status)`
    Mirrors the renderer's pattern so agents see consistent formatting
    whether they're reading recentToolCalls or grepping stdout.log.
    """
    desc_part = f" -- {ev['description']}" if ev.get("description") else ""
    size_part = f" -> {ev['outputLines']} lines" if ev.get("outputLines") is not None else ""
    return f"[tool: {ev['name']}]{desc_part}{size_part} ({ev['status']})"


def _summarize_tool_input(tool_name: str, input_obj: dict[str, Any]) -> str:
    """Fallback one-liner for tools that didn't carry a description.

    Picks the most informative-looking field for a few well-known tools.
    Returns "" when nothing useful is available -- caller treats that as
    "no description".
    """
    if not isinstance(input_obj, dict):
        return ""
    # Generic preference order: a short identifying field
    for key in ("selector", "pattern", "command", "filePath", "path", "url"):
        v = input_obj.get(key)
        if isinstance(v, str) and v:
            # Trim long values so the line stays scannable
            return f"{key}={v[:80]}" if len(v) <= 80 else f"{key}={v[:80]}..."
    return ""


def _output_line_count(output: Any) -> int | None:
    """Return the number of newline-separated lines in a tool's output.

    Used to tell the caller how much was produced without dumping any of
    it into the response. None means we can't count (non-string output).
    """
    if output is None:
        return None
    if isinstance(output, str):
        if not output:
            return 0
        return output.count("\n") + (0 if output.endswith("\n") else 1)
    return None


def _sh_path(p) -> str:
    """Quote a filesystem path for bash. Forward slashes, so Git Bash on
    Windows reads C:/... the same as a POSIX path."""
    return _sh_quote(Path(p).as_posix())


def _python_sh() -> str:
    """Render with the interpreter selected at install time, including GUI launches."""
    return _sh_path(sys.executable) + " -X utf8"


def renderer(script: Path, *, wraps_process: bool = False):
    """Build a local renderer for either an SSH command or a local CLI."""
    def render_command(prompt_path: Path, cmd: str) -> str:
        render = f"{_python_sh()} {_sh_path(script)}"
        source = f"{cmd} < {_sh_path(prompt_path)}"
        return f"{render} {source}" if wraps_process else f"{source} | {render}"

    return render_command


def _exe(name: str) -> str:
    """Resolve a backend CLI for subprocess. On Windows npm installs them as
    .cmd shims, which CreateProcess only finds by full path."""
    return shutil.which(name) or name


def _sh_quote(s: str) -> str:
    """Single-quote a string for safe bash inclusion."""
    return "'" + s.replace("'", "'\\''") + "'"


def turn_view(progress: dict, reply: dict | None, interruption: dict | None) -> dict:
    """Derive all public fields from one snapshot of this turn."""
    view = {
        key: progress.get(key) for key in ("tokensSoFar", "lastReason", "toolCallCount")
    }
    return dict(
        view,
        finalReply=reply,
        interrupted=interruption,
        progress=None if reply or interruption else progress,
    )
