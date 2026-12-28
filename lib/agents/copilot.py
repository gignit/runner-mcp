"""GitHub Copilot CLI runtime. Each prompt runs in a separate process."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from core.config import agent_executable

from .common import (
    _current_turn_byte_bounds,
    _exe,
    renderer,
    _summarize_tool_input,
    _tool_one_liner,
    turn_view,
)
from .common import uuid_session_id as looks_like_session_id

MODELS_NOTE = "Copilot CLI account catalog. Only auto is shown if discovery is unavailable. Check /model in Copilot."


def _catalog_reply(data: bytes) -> list:
    """Read the models.list response, ignoring unrelated SDK notifications."""
    while data:
        header, _, body = data.partition(b"\r\n\r\n")
        length = re.search(rb"(?im)^content-length:\s*(\d+)\s*$", header)
        if not length:
            break
        size = int(length[1])
        if not 0 < size <= len(body):
            break
        reply = json.loads(body[:size])
        if isinstance(reply, dict) and reply.get("id") == 1:
            return reply["result"]["models"]
        data = body[size:]
    return []


def available_models() -> list[dict]:
    """Ask the CLI's SDK server for chat models without creating a session."""
    models = {"auto": {"model": "auto", "description": "Let Copilot select a model"}}
    request = b'{"jsonrpc":"2.0","id":1,"method":"models.list","params":{}}'
    try:
        proc = subprocess.run(
            [_exe(command()[0]), "--headless", "--stdio"],
            input=b"Content-Length: %d\r\n\r\n" % len(request) + request,
            capture_output=True, timeout=10, check=True,
        )
        catalog = _catalog_reply(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return list(models.values())
    for item in catalog if isinstance(catalog, list) else []:
        slug = item.get("id") if isinstance(item, dict) else None
        if isinstance(slug, str) and slug and slug not in models:
            models[slug] = {"model": slug}
            if isinstance(item.get("name"), str):
                models[slug]["description"] = item["name"]
    return list(models.values())


def validate_model(model: str) -> tuple[bool, list[str]]:
    # Account-specific choices are advisory. Leave availability to the CLI.
    return bool(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./:@+-]*", model)), ["auto", "a Copilot model ID"]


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


def command(*, remote: bool = False) -> list[str]:
    return ["copilot"] if remote else [agent_executable("copilot") or "copilot"]


def turn_args(session_id: str | None, model: str | None) -> list[str]:
    # Without -p, stdin itself is the prompt, including on --resume.
    args = ["--output-format", "json", "--stream", "off", "--no-ask-user", "--allow-all-tools"]
    if session_id:
        args.append("--resume=" + session_id)
    if model:
        args.append("--model=" + model)
    return args


render_command = renderer(Path(__file__).with_name("copilot_render.py"))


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
        if (summary["sessionId"] is None and kind in ("session.start", "result")
                and looks_like_session_id(data.get("sessionId"))):
            summary["sessionId"] = data["sessionId"]
        if kind == "tool.execution_start":
            summary["toolCallCount"] += 1
        elif kind == "result":
            summary["lastReason"] = "completed" if data.get("exitCode") == 0 else "failed"
    return summary


def compact_view(rdir: Path, *, terminal: bool) -> dict:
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
    elif reason == "failed":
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
