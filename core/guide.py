from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from .settings import EVENT_VERBS, IS_WINDOWS, WIRE_PREFIX


def cmd_guide(args: argparse.Namespace) -> int:
    """Return the agent-facing usage guide as text.

    The MCP exposes this as `runner_guide`. Agents should call this FIRST
    when they're not sure which tool to use; it explains the three core
    workflows (one-shot tests/builds, long-running services, instrumented
    scripts) and shows the response shapes they'll see.
    """
    install_root = Path(__file__).resolve().parent.parent
    guide_path = install_root / "docs" / "GUIDE.md"
    if not guide_path.exists():
        print(json.dumps({"error": f"guide not found at {guide_path}"}), file=sys.stderr)
        return 1
    try:
        content = guide_path.read_text(encoding="utf-8")
    except OSError as e:
        print(json.dumps({"error": f"failed to read guide: {e}"}), file=sys.stderr)
        return 1
    # On Windows the guide carries its Windows section (shell, detach modes,
    # kill, capture, helpers): the facts that differ from macOS/Linux.
    win_path = install_root / "docs" / "GUIDE-WINDOWS.md"
    if IS_WINDOWS and win_path.exists():
        try:
            content = content.rstrip() + "\n\n" + win_path.read_text(encoding="utf-8")
        except OSError:
            pass
    # Print the markdown directly. The MCP server wraps it in tool-text.
    sys.stdout.reconfigure(encoding="utf-8")
    print(content)
    return 0


def cmd_helpers(args: argparse.Namespace) -> int:
    """Return JSON describing where the runnerlog library lives + snippets.

    The MCP exposes this as `runner_helpers` so an agent calls it once and
    learns how to instrument a script.
    """
    install_root = Path(__file__).resolve().parent.parent  # install dest (XDG data dir) OR source tree
    lib = install_root / "lib"
    response = {
        "bash": {
            "sourceLine": f'source "{lib / "runnerlog.sh"}"',
            "absolutePath": str(lib / "runnerlog.sh"),
            "snippet": _BASH_SNIPPET.replace("@LIB_SH@", str(lib / "runnerlog.sh")),
        },
        "python": {
            "sysPath": str(lib),
            "importLine": "import runnerlog",
            "absolutePath": str(lib / "runnerlog.py"),
            "snippet": _PYTHON_SNIPPET.replace("@LIB_DIR@", str(lib)),
        },
        "cli": {
            "command": "runnerlog",
            "absolutePath": str(lib / "runnerlog"),
            "snippet": _CLI_SNIPPET,
            "note": "On PATH after `make install` (symlinked to ~/.local/bin/runnerlog).",
        },
        "guide": str(install_root / "docs" / "GUIDE.md"),
    }
    if IS_WINDOWS:
        # Git Bash sources the same runnerlog.sh; PowerShell and cmd scripts
        # call runnerlog.cmd (on PATH after install.ps1).
        response["bash"]["sourceLine"] = f'source "{(lib / "runnerlog.sh").as_posix()}"'
        response["bash"]["snippet"] = _BASH_SNIPPET.replace("@LIB_SH@", (lib / "runnerlog.sh").as_posix())
        response["cli"]["absolutePath"] = str(lib / "runnerlog.cmd")
        response["cli"]["note"] = "On PATH after install.ps1 (runnerlog.cmd in ~/.local/bin)."
        response["powershell"] = {
            "command": "runnerlog",
            "absolutePath": str(lib / "runnerlog.cmd"),
            "snippet": _POWERSHELL_SNIPPET,
        }
        response["windowsGuide"] = str(install_root / "docs" / "GUIDE-WINDOWS.md")
    print(json.dumps(response, indent=2 if args.pretty else None))
    return 0


_POWERSHELL_SNIPPET = """\
# PowerShell (Windows): runnerlog.cmd is on PATH after install.ps1.
runnerlog section_start build
dotnet build
runnerlog section_end build $(if ($LASTEXITCODE -eq 0) { "ok" } else { "failed" }) "exit=$LASTEXITCODE"
runnerlog metric files=42
runnerlog event "build finished"
# Run it: runner_start { cmd: "powershell -NoProfile -ExecutionPolicy Bypass -File .runner/scripts/task.ps1" }
"""


_BASH_SNIPPET = """\
# Source once at the top of your script:
source "@LIB_SH@"

runnerlog_section_start "compile"
go build ./... && rc=$? || rc=$?
if [ $rc -eq 0 ]; then
  runnerlog_section_end "compile" ok exit=$rc
else
  runnerlog_section_end "compile" failed exit=$rc reason="build failed"
fi

runnerlog_metric files=42 bytes=12345
runnerlog_event "doc 1 of 19 complete"
"""


_PYTHON_SNIPPET = """\
import sys, os
sys.path.insert(0, "@LIB_DIR@")
import runnerlog

with runnerlog.section("compile"):
    # ... do work ...
    runnerlog.metric(files=42, bytes=12345)
    runnerlog.event("doc 1 of 19 complete")
"""


_CLI_SNIPPET = """\
runnerlog section_start compile
go build ./...
rc=$?
runnerlog section_end compile ok exit=$rc
runnerlog metric files=42
runnerlog event "doc 1 of 19 complete"
"""


def cmd_emit(args: argparse.Namespace) -> int:
    """Emit a single ::run:: protocol line to stdout.

    Author-facing: this is what `runnerlog <verb> ...` ultimately invokes.
    Centralizes the JSON serialization in one place so every helper (bash,
    python, CLI) produces byte-identical output.
    """
    verb = args.verb
    if verb not in EVENT_VERBS:
        print(f"runnerlog: unknown verb {verb!r}; valid: {sorted(EVENT_VERBS)}", file=sys.stderr)
        return 2

    payload: dict[str, Any] = {"v": verb, "ts": int(time.time())}

    # Positional: first non-key=value arg is the section name (for
    # section_start/section_end), the message (for event/fail), or unused
    # (for metric).
    positional: list[str] = []
    kvs: dict[str, Any] = {}
    for raw in args.fields:
        if "=" in raw and not raw.startswith("="):
            k, v = raw.split("=", 1)
            kvs[k] = _coerce_value(v)
        else:
            positional.append(raw)

    if verb in ("section_start", "section_end"):
        if positional:
            payload["name"] = positional[0]
            positional = positional[1:]
        if verb == "section_end":
            # Second positional becomes status
            if positional:
                payload["status"] = positional[0]
                positional = positional[1:]
    elif verb in ("event", "fail"):
        # All positional joined as message
        if positional:
            payload["msg"] = " ".join(positional)
            positional = []

    # Remaining positional get folded into kvs as bare flags (rare)
    for p in positional:
        kvs[p] = True

    payload.update(kvs)

    sys.stdout.write(WIRE_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def _coerce_value(s: str) -> Any:
    """Coerce a CLI value string to int/float/bool/str."""
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s
