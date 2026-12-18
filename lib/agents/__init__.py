"""
runner agent runtimes.

Each module in this package represents a backend the
`research_and_code_assistant_agent` MCP tool can dispatch to. A runtime
module implements AgentBackend. The three execution methods are

    build_cmd(prompt_path: Path, session_id: str | None, model: str | None = None) -> str
        The shell command to spawn for one conversational turn. Designed
        so the command's stdout becomes runner's stdout.log (rendered
        transcript) and the command's stderr becomes runner's stderr.log
        (raw event stream for drill-down).

    extract(rdir: Path) -> dict
        Scan a run dir's logs and return a summary dict including the
        backend-specific session id under key 'sessionId'. Called lazily
        by runner on every read; first successful extraction is persisted
        to meta.json so it survives across calls.

    compact_view(rdir: Path, *, terminal: bool, started_at: int|None) -> dict
        Synthesize the agent-facing response from the backend's event
        stream. terminal=True asks for any conclusive result even while
        the process is alive. Never infer failure from an empty log.
        Returns:
          {
            finalReply: dict|None,     # focused final answer, when terminal
                # { text, totalToolCalls, totalTokens, recentToolCalls,
                #   backendErrors }
            interrupted: dict|None,    # explicit failure with reason, code, kind
            progress:   dict|None,     # in-flight progress, when running
                # { currentActivity, tokensSoFar, lastReason, toolCallCount,
                #   recentToolCalls, turnDurationSec, backendErrors }
            # Common summary fields lifted regardless of state:
            tokensSoFar: int|None, lastReason: str|None,
            toolCallCount: int, turnDurationSec: int|None,
          }
        Each backend implements this in its own shape since event formats
        differ. The key design rule: `finalReply.text` carries the sub-
        agent's actual answer ONLY (its conclusions, not the tool work).
        Tool-heavy turns collapse to a count + recent tail in
        `recentToolCalls`, so the response stays small even for marathon
        turns. The full rendered transcript stays on disk at stdout.log
        for runner_grep / runner_section drill-down.

Optionally a runtime module may also expose:

    command() -> list[str]
        CLI prefix shared by dispatch and diagnostics. Defaults to the plugin name.

    available_models() -> list[dict]
        [{"model": id, "description"?: str}, ...] -- what the `models`
        CLI command lists for this backend. Omit when the backend has
        no way to enumerate models.

    MODELS_NOTE: str
        One-liner shown next to the list saying how binding it is
        (authoritative catalog vs advisory pass-through).

    validate_model(model) -> tuple[bool, list[str]]
        Pre-spawn check of a --model override; absent = accept anything.

Session adoption also requires both looks_like_session_id(value) and
find_session(session_id, cwd). Use common.session_matcher(pattern) for a
full regex match or reuse common.uuid_session_id. The finder must verify
the transcript and return {projectDir, sameProject} or None.

Add a module here and its name and description to registry.json. The MCP
schema and Python dispatcher both read that manifest.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Protocol, runtime_checkable

_manifest = json.loads(Path(__file__).with_name("registry.json").read_text(encoding="utf-8"))
DEFAULT_AGENT = _manifest["default"]
AGENT_REGISTRY = _manifest["agents"]
errors: dict[str, str] = {}


@runtime_checkable
class AgentBackend(Protocol):
    def build_cmd(self, prompt_path: Path, session_id: str | None, model: str | None = None) -> str: ...
    def extract(self, rdir: Path) -> dict: ...
    def compact_view(self, rdir: Path, *, terminal: bool, started_at: int | None = None) -> dict: ...
    def looks_like_session_id(self, value: str) -> bool: ...
    def find_session(self, session_id: str, cwd: str | None = None) -> dict | None: ...


def description() -> str:
    return f"Backend (default {DEFAULT_AGENT}). Continue using the same backend. " + " ".join(
        AGENT_REGISTRY.values()
    )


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


def get(name: str) -> AgentBackend | None:
    if name not in AGENT_REGISTRY or name in errors:
        return None
    try:
        plugin = importlib.import_module(f".{name}", __name__)
        if not isinstance(plugin, AgentBackend):
            raise TypeError("incomplete AgentBackend protocol")
        return plugin
    except Exception as error:
        errors[name] = f"{type(error).__name__}: {error}"
        return None


def names() -> list[str]:
    return sorted(AGENT_REGISTRY.keys())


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
