"""One argv and prompt contract for local and SSH turns. Only transport quotes."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from . import AgentBackend
from .common import _sh_path


def turn_command(runtime: AgentBackend, session_id: str | None, model: str | None, *, remote: bool) -> str:
    launcher = runtime.command(remote=remote)
    args = runtime.turn_args(session_id, model)
    if remote:
        # The command crosses Bash, PowerShell or cmd. No user text or shell
        # syntax may ride along in a model/session ID or an attached --flag=.
        for value in (session_id, model):
            if value is not None and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./:@+-]*", value):
                raise ValueError("Invalid model or session ID for an SSH agent")
        tokens = [*launcher, *args]
        if not all(re.fullmatch(r"[a-zA-Z0-9_./:@+=-]+", token) for token in tokens):
            raise ValueError("Unsafe argument for an SSH agent")
        return " ".join(tokens)
    return " ".join([*map(_sh_path, launcher), *map(shlex.quote, args)])


def pipeline(runtime: AgentBackend, prompt: Path, command: str) -> str:
    # Keep the provider's exit status even when a renderer finishes normally.
    return "set -o pipefail; " + runtime.render_command(prompt, command)
