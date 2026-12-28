"""Claude Code print mode with JSONL events and persisted UUID sessions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from core.config import agent_executable

from .common import event_object
from .messages import compact_view as compact_view, extract as extract, render_command as render_command
from .common import uuid_session_id as looks_like_session_id


def find_session(session_id: str, cwd: str | None = None) -> dict[str, Any] | None:
    """Locate a Claude Code session on disk and report which project owns it.

    Claude Code stores transcripts at
    ~/.claude/projects/<munged-project-dir>/<session-id>.jsonl and
    `--resume` only finds a session when the process cwd is that
    project. The munging is lossy ('/', '.', '_' all become '-'), so we
    don't decode the directory name -- each JSONL record carries the
    real `cwd`, and we read it from the file instead.

    Returns None when no transcript exists. Otherwise:
      {
        "projectDir":  str | None,   # real cwd to spawn claude in
        "sameProject": bool,         # projectDir == caller's cwd
        "transcript":  str,          # the .jsonl path
      }
    projectDir is None when the transcript has no cwd field (never seen
    in practice); callers should then fall back to their own cwd.
    """
    if not looks_like_session_id(session_id):
        return None
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser() / "projects"
    try:
        matches = sorted(projects.glob(f"*/{session_id}.jsonl"))
    except OSError:
        return None
    if not matches:
        return None
    caller = str(Path(cwd).resolve()) if cwd else None

    def _session_cwd(transcript: Path) -> str | None:
        try:
            with transcript.open("r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i >= 50:
                        break
                    rec = event_object(line) or {}
                    c = rec.get("cwd")
                    if isinstance(c, str) and c:
                        return c
        except OSError:
            pass
        return None

    # A session id existing under two projects is near-impossible, but if
    # it happens prefer the one owned by the caller's project.
    best = matches[0]
    best_cwd = _session_cwd(best)
    for m in matches[1:]:
        c = _session_cwd(m)
        if caller and c and str(Path(c).resolve()) == caller:
            best, best_cwd = m, c
            break
    same = bool(caller and best_cwd and str(Path(best_cwd).resolve()) == caller)
    return {
        "projectDir": best_cwd,
        "sameProject": same,
        "transcript": str(best),
    }


MODELS_NOTE = "Advisory Claude Code catalog. Full model IDs are also accepted."


def command(*, remote: bool = False) -> list[str]:
    """Prefer the operator's override, then PATH and the native install."""
    if remote:
        return ["claude"]
    for candidate in (agent_executable("claude"), "claude", str(Path.home() / ".local/bin/claude")):
        path = shutil.which(candidate) if candidate else None
        if not path:
            continue
        if os.name == "nt" and path.lower().endswith(".cmd"):
            # Use the npm entry point directly for model listing and agent turns.
            cli = Path(path).parent / "node_modules/@anthropic-ai/claude-code/cli.js"
            if cli.is_file():
                return [shutil.which("node") or "node", str(cli)]
        return [path]
    return ["claude"]


def available_models() -> list[dict]:
    """Initialize a promptless CLI session, the native equivalent of supportedModels()."""
    request = dict(type="control_request", request_id="models", request=dict(subtype="initialize"))
    try:
        proc = subprocess.run(
            [
                *command(),
                "-p",
                "--verbose",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--strict-mcp-config",
            ],
            input=json.dumps(request) + "\n",
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    for line in proc.stdout.splitlines():
        try:
            message = json.loads(line)
            response = message["response"]
            if response["request_id"] != "models":
                continue
            models = response["response"]["models"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(models, list):
            return [
                dict(
                    model=item["value"],
                    description=" -- ".join(
                        value for value in (item.get("displayName"), item.get("description")) if value
                    ),
                )
                for item in models
                if isinstance(item, dict) and item.get("value")
            ]
    return []


def validate_model(model: str) -> tuple[bool, list[str]]:
    """Sanity-check a model override for the claude backend.

    Claude Code accepts aliases (sonnet, opus, haiku) or full model ids
    (claude-sonnet-5, claude-opus-4-8, ...) -- there is no cheap local
    catalog to enumerate, so anything plausible passes through and an
    actually-unknown model surfaces as an API error in the turn. Bedrock
    resource ARNs contain a slash, as can gateway IDs listed by the CLI.
    """
    hints = [
        "sonnet",
        "opus",
        "haiku",
        "(or a full model id like claude-sonnet-5)",
    ]
    if not model or model.startswith(("-", "/")) or any(ch.isspace() for ch in model):
        return (False, hints)
    if "/" in model and not (model.startswith("arn:") and ":bedrock:" in model):
        return any(m["model"] == model for m in available_models()), hints
    return (True, hints)


def turn_args(session_id: str | None, model: str | None) -> list[str]:
    args = ["-p", "--verbose", "--output-format", "stream-json", "--dangerously-skip-permissions"]
    if session_id:
        args += ["--resume", session_id]
    if model:
        args += ["--model", model]
    return args
