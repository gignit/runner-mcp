"""Registry and required backend contract. See docs/AGENT-BACKENDS.md."""

from __future__ import annotations

import importlib
import json
from functools import cache
from pathlib import Path
from typing import Protocol, runtime_checkable

_manifest = json.loads(Path(__file__).with_name("registry.json").read_text(encoding="utf-8"))
DEFAULT_AGENT = _manifest["default"]
AGENT_REGISTRY = _manifest["agents"]
errors: dict[str, str] = {}


@runtime_checkable
class AgentBackend(Protocol):
    MODELS_NOTE: str

    def command(self, *, remote: bool = False) -> list[str]: ...
    def turn_args(self, session_id: str | None, model: str | None) -> list[str]: ...
    def render_command(self, prompt_path: Path, cmd: str) -> str: ...
    def available_models(self) -> list[dict]: ...
    def validate_model(self, model: str) -> tuple[bool, list[str]]: ...
    def extract(self, rdir: Path) -> dict: ...
    def compact_view(self, rdir: Path, *, terminal: bool) -> dict: ...
    def looks_like_session_id(self, value: str) -> bool: ...
    def find_session(self, session_id: str, cwd: str | None = None) -> dict | None: ...


def description() -> str:
    return (
        f"New conversations use agents.default ({DEFAULT_AGENT} unless configured). "
        "Continuations keep their backend. "
    ) + " ".join(AGENT_REGISTRY[name] for name in available())


# Prepended to the FIRST turn of every sub-agent conversation (fresh or
# adopted) so the backend knows its role. Later turns already carry it in
# session context. Deliberately advisory: the caller's message overrides
# it, so a caller that wants the sub-agent to coordinate further
# sub-agents just says so.
SUB_AGENT_NOTE = (
    "[runner-mcp context, not part of the message: you are a sub-agent. Another\n"
    "agent sent you the message below, is coordinating the overall work, and will\n"
    "read your reply. Handle it directly rather than delegating to further\n"
    "sub-agents. The message's instructions take precedence over this note.]"
)


def frame_first_turn(ask: str) -> str:
    """The text the backend receives on a conversation's first turn."""
    return f"{SUB_AGENT_NOTE}\n\n{ask}"


@cache
def _load(name: str) -> AgentBackend:
    plugin = importlib.import_module(f".{name}", __name__)
    missing = [
        method for method, member in vars(AgentBackend).items()
        if not method.startswith("_") and callable(member) and not callable(getattr(plugin, method, None))
    ]
    if missing:
        raise TypeError("Missing agent methods: " + ", ".join(missing))
    if not isinstance(plugin, AgentBackend) or not isinstance(plugin.MODELS_NOTE, str):
        raise TypeError("Expected a complete AgentBackend with a MODELS_NOTE string")
    return plugin


def get(name: str) -> AgentBackend | None:
    if name not in AGENT_REGISTRY or name in errors:
        return None
    try:
        return _load(name)
    except Exception as error:
        errors[name] = f"{type(error).__name__}: {error}"
        return None


def names() -> list[str]:
    """Every declared module, including broken ones for diagnostics."""
    return sorted(AGENT_REGISTRY)


def available() -> list[str]:
    """Loadable plugins. The CLI may be available only at the destination."""
    return [name for name in names() if get(name) is not None]


# --- Turn-cursor helpers --------------------------------------------------
# Sub-agent runs use append-only stdout.log/stderr.log across the entire
# conversation. meta.agentTurnCursors is a list of per-turn anchors:
#   [{turn, startedAt, stdoutByte, stderrByte, stdoutLine, stderrLine}, ...]
# Position i is the byte/line offset of the START of turn (i+1) -- i.e.
# the EOF of the log at the moment turn (i+1) was spawned. The helpers
# below convert a turn number into a (start, end) slice on the
# corresponding log so readers (compact_view, runner_grep, runner_section)
# can scope to one turn cleanly.


def turn_bounds(meta: dict, which: str, turn: int | None = None) -> tuple[int, int]:
    """Return (byte_start, byte_end) for the requested turn's slice.

    `which` is 'stdout' or 'stderr'. `turn` is 1-indexed; None means
    'current turn' (last cursor entry). byte_end is the start of the
    NEXT turn (exclusive). For the latest turn, byte_end is sys.maxsize
    -- callers just read to EOF naturally.

    Safe fallback: returns (0, sys.maxsize) when meta has no
    agentTurnCursors (legacy / non-agent runs) or the turn index is
    out of range. This means readers get the WHOLE file if cursors are
    missing -- never silently scope to an empty range.
    """
    import sys

    cursors = meta.get("agentTurnCursors") or []
    if not cursors or which not in ("stdout", "stderr"):
        return (0, sys.maxsize)
    byte_key = "stdoutByte" if which == "stdout" else "stderrByte"
    idx = len(cursors) - 1 if turn is None else (turn - 1)
    if idx < 0 or idx >= len(cursors):
        return (0, sys.maxsize)
    start = int(cursors[idx].get(byte_key, 0))
    if idx + 1 < len(cursors):
        end = int(cursors[idx + 1].get(byte_key, sys.maxsize))
    else:
        end = sys.maxsize
    return (start, end)


def turn_line_bounds(meta: dict, which: str, turn: int | None = None) -> tuple[int, int]:
    """Same as turn_bounds() but in 0-indexed line numbers.

    Used by line-oriented readers (runner_grep / runner_section).
    line_end is exclusive. For the latest turn, line_end is sys.maxsize.
    """
    import sys

    cursors = meta.get("agentTurnCursors") or []
    if not cursors or which not in ("stdout", "stderr"):
        return (0, sys.maxsize)
    line_key = "stdoutLine" if which == "stdout" else "stderrLine"
    idx = len(cursors) - 1 if turn is None else (turn - 1)
    if idx < 0 or idx >= len(cursors):
        return (0, sys.maxsize)
    start = int(cursors[idx].get(line_key, 0))
    if idx + 1 < len(cursors):
        end = int(cursors[idx + 1].get(line_key, sys.maxsize))
    else:
        end = sys.maxsize
    return (start, end)
