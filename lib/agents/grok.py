"""Grok Build CLI. Use its Messages protocol for streaming and terminal results."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from core.config import agent_executable

from .common import _exe, uuid_session_id as looks_like_session_id
from .messages import compact_view as compact_view, extract as extract, render_command as render_command

MODELS_NOTE = "Model IDs from grok models. Available models depend on your Grok account."


def _home() -> Path:
    return Path(os.environ.get("GROK_HOME") or "~/.grok").expanduser()


def command(*, remote: bool = False) -> list[str]:
    if remote:
        return ["grok"]
    exe = agent_executable("grok") or shutil.which("grok") or shutil.which(str(_home() / "bin/grok"))
    return [exe or "grok"]


def turn_args(session_id: str | None, model: str | None) -> list[str]:
    args = ["-p", "--output-format", "streaming-messages-json", "--always-approve", "--verbatim"]
    if session_id:
        args += ["--resume", session_id]
    if model:
        args += ["--model", model]
    return args


def available_models() -> list[dict]:
    try:
        result = subprocess.run(
            [_exe(command()[0]), "models"], stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=15, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    models = []
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"\s*[-*]\s+(\S+)(?:\s+(.*))?", line)
        if match:
            item = {"model": match[1]}
            if match[2]:
                item["description"] = match[2]
            models.append(item)
    return models


def validate_model(model: str) -> tuple[bool, list[str]]:
    models = [item["model"] for item in available_models()]
    return model in models, models


def find_session(session_id: str, cwd: str | None = None) -> dict | None:
    """Match the saved ID. The directory name encodes a path, but info.cwd is authoritative."""
    if not looks_like_session_id(session_id):
        return None
    sid = session_id.lower()
    owner = Path(cwd).resolve() if cwd else None
    fallback = None
    for path in sorted((_home() / "sessions").glob(f"*/{sid}/summary.json")):
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        info = data.get("info") if isinstance(data, dict) else None
        if not isinstance(info, dict) or info.get("id") != sid:
            continue
        directory = info.get("cwd")
        if not isinstance(directory, str) or not directory:
            continue
        same = Path(directory).resolve() == owner
        match = dict(projectDir=directory, sameProject=same, transcript=str(path.with_name("updates.jsonl")))
        if same:
            return match
        fallback = fallback or match
    return fallback
