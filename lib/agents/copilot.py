"""GitHub Copilot CLI runtime. Each prompt runs in a separate process."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .common import (
    _current_turn_byte_bounds,
    _python_sh,
    _sh_path,
    _sh_quote,
    _summarize_tool_input,
    _tool_one_liner,
    turn_view,
)
from .common import uuid_session_id as looks_like_session_id

MODELS_NOTE = "Copilot accepts --model IDs directly. Use /model in Copilot for account-specific choices."


def available_models() -> list[dict]:
    return [{"model": "auto", "description": "Let Copilot select a model"}]


def find_session(session_id: str, cwd: str | None = None) -> dict | None:
    if not looks_like_session_id(session_id):
        return None
    home = Path(os.environ.get("COPILOT_HOME") or "~/.copilot").expanduser()
    path = home / "session-state" / session_id.lower() / "events.jsonl"
    try:
        with path.open(encoding="utf-8") as stream:
            start = json.loads(stream.readline())
    except (OSError, ValueError):
        return None
    if not isinstance(start, dict) or start.get("type") != "session.start":
        return None
    data = start.get("data") or {}
    if not isinstance(data, dict) or data.get("sessionId") != session_id.lower():
        return None
    context = data.get("context")
    project = context.get("cwd") if isinstance(context, dict) else None
    if not isinstance(project, str) or not project:
        project = None
    return {
        "projectDir": project,
        "sameProject": bool(cwd and project and Path(cwd).resolve() == Path(project).resolve()),
        "transcript": str(path),
    }


def command() -> list[str]:
    return [os.environ.get("RUNNER_MCP_COPILOT_BIN") or "copilot"]


def build_cmd(prompt_path: Path, session_id: str | None, model: str | None = None) -> str:
    flags = "--output-format json --stream off --no-ask-user --allow-all-tools"
    renderer = Path(__file__).with_name("copilot_render.py")
    if os.name == "nt":
        from .windows import pipeline

        argv = [*command(), *flags.split()]
        if session_id:
            argv.append("--resume=" + session_id)
        if model:
            argv.append("--model=" + model)
        return pipeline(prompt_path, argv, "@github/copilot", renderer, "--prompt=")

    parts = [_sh_quote(command()[0]), flags]
    if session_id:
        parts.append("--resume=" + _sh_quote(session_id))
    if model:
        parts.append("--model=" + _sh_quote(model))
    # Piped input is extra context in Copilot. Pass the prompt as one argument.
    parts.append(f'--prompt="$(cat {_sh_path(prompt_path)})"')
    return " ".join(parts) + f" | {_python_sh()} {_sh_path(renderer)}"


def _events(rdir: Path, offset: int = 0):
    try:
        with (rdir / "stderr.log").open("rb") as stream:
            stream.seek(offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    continue  # writer is still appending this event
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    yield "diagnostic", {"message": line.decode(errors="replace").strip()}
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("type")
                data = event if kind == "result" else event.get("data")
                if isinstance(data, dict):
                    yield kind, data
    except OSError:
        return


def extract(rdir: Path) -> dict:
    summary = dict(sessionId=None, lastReason=None, lastTokens=None, toolCallCount=0)
    for kind, data in _events(rdir):
        if kind in ("session.start", "result") and looks_like_session_id(data.get("sessionId")):
            summary["sessionId"] = data["sessionId"]
        if kind == "tool.execution_start":
            summary["toolCallCount"] += 1
        elif kind == "result":
            summary["lastReason"] = "completed" if data.get("exitCode") == 0 else "failed"
    return summary


def compact_view(rdir: Path, *, terminal: bool, started_at: int | None = None) -> dict:
    offset, _ = _current_turn_byte_bounds(rdir, "stderr")
    tools = {}
    errors = []
    answer = ""
    reason = None
    for kind, data in _events(rdir, offset):
        if (
            kind == "assistant.message"
            and not data.get("toolRequests")
            and isinstance(data.get("content"), str)
        ):
            answer = (data.get("content") or "").rstrip()
        elif kind == "tool.execution_start":
            tools[data.get("toolCallId")] = {
                "name": data.get("toolName") or "?",
                "description": _summarize_tool_input(data.get("toolName"), data.get("arguments")),
                "status": "running",
            }
        elif kind == "tool.execution_complete":
            tool = tools.get(data.get("toolCallId"))
            if tool:
                tool["status"] = "completed" if data.get("success") else "error"
        elif kind in ("session.error", "error", "diagnostic"):
            errors.append(str(data.get("message") or data.get("errorType") or kind)[:500])
        elif kind == "result":
            reason = "completed" if data.get("exitCode") == 0 else "failed"

    recent = [_tool_one_liner(tool) for tool in list(tools.values())[-8:]]
    # Copilot reports request counts and durations, not total token usage.
    common = dict(
        tokensSoFar=None,
        lastReason=reason,
        toolCallCount=len(tools),
        turnDurationSec=int(time.time()) - started_at if started_at else None,
    )
    reply = error = None
    progress = common
    if reason == "completed":
        reply = dict(
            text=answer,
            totalToolCalls=len(tools),
            totalTokens=None,
            recentToolCalls=recent,
            backendErrors=errors or None,
        )
    elif terminal and reason == "failed":
        error = dict(
            reason=errors[-1] if errors else "Copilot exited without a successful result",
            code="CopilotError",
            kind="backend_error",
        )
    else:
        latest = next(reversed(tools.values()), None)
        activity = (
            dict(
                tool=latest["name"],
                description=latest["description"],
                status=latest["status"],
                startedAtMs=None,
            )
            if latest
            else None
        )
        progress = dict(
            **common, currentActivity=activity, recentToolCalls=recent[-5:], backendErrors=errors or None
        )
    return turn_view(progress, reply, error)
