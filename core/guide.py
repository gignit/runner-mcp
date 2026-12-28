from __future__ import annotations

import argparse
import json
import math
import shlex
import sys
from pathlib import Path
from typing import Any

from lib import runnerlog

from .identity import PREFIX, guidance
from .settings import IS_WINDOWS


def cmd_guide(args: argparse.Namespace) -> int:
    """Optional reference shared by runner_guide and runner://guide."""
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
    print(guidance(content))
    return 0


def bash_source() -> str:
    path = Path(__file__).resolve().parents[1] / "lib" / "runnerlog.sh"
    return "source " + shlex.quote(path.as_posix())


def cmd_helpers(args: argparse.Namespace) -> int:
    """Return JSON describing where the runnerlog library lives + snippets.

    The MCP exposes this as `runner_helpers` so an agent calls it once and
    learns how to instrument a script.
    """
    install_root = Path(__file__).resolve().parent.parent  # install dest (XDG data dir) OR source tree
    lib = install_root / "lib"
    source_line = bash_source()
    response = {
        "bash": {
            "sourceLine": source_line,
            "absolutePath": str(lib / "runnerlog.sh"),
            "snippet": _BASH_SNIPPET.replace("@SOURCE@", source_line),
        },
        "python": {
            "sysPath": str(lib),
            "importLine": "import runnerlog",
            "absolutePath": str(lib / "runnerlog.py"),
            "snippet": _PYTHON_SNIPPET.replace("@LIB_DIR@", repr(str(lib))),
        },
        "cli": {
            "command": PREFIX + "log",
            "absolutePath": str(lib / "runnerlog"),
            "snippet": _CLI_SNIPPET.replace("runnerlog", PREFIX + "log"),
            "note": f"On PATH at ~/.local/bin/{PREFIX}log.",
        },
        "guide": str(install_root / "docs" / "GUIDE.md"),
    }
    if IS_WINDOWS:
        # Git Bash sources the same runnerlog.sh; PowerShell and cmd scripts
        # call runnerlog.cmd (on PATH after install.ps1).
        response["cli"]["absolutePath"] = str(lib / "runnerlog.cmd")
        response["cli"]["note"] = f"On PATH after install.ps1 ({PREFIX}log.cmd in ~/.local/bin)."
        response["powershell"] = {
            "command": PREFIX + "log",
            "absolutePath": str(lib / "runnerlog.cmd"),
            "snippet": guidance(_POWERSHELL_SNIPPET).replace("runnerlog", PREFIX + "log"),
        }
        response["windowsGuide"] = str(install_root / "docs" / "GUIDE-WINDOWS.md")
    print(json.dumps(response, indent=2 if args.pretty else None))
    return 0


_POWERSHELL_SNIPPET = """\
# PowerShell (Windows): runnerlog.cmd is on PATH after install.ps1.
runnerlog section_start build
dotnet build
$rc = $LASTEXITCODE
if ($rc -ne 0) {
    runnerlog section_end build failed "exit=$rc"
    exit $rc
}
runnerlog metric files=42
runnerlog event "build finished"
runnerlog section_end build ok exit=0
# Run it: runner_start { cmd: "powershell -NoProfile -ExecutionPolicy Bypass -File .runner/scripts/task.ps1" }
"""


_BASH_SNIPPET = """\
# Source once at the top of your script:
@SOURCE@

runnerlog_section_start "compile"
if go build ./...; then
  runnerlog_metric files=42 bytes=12345
  runnerlog_event "build finished"
  runnerlog_section_end compile ok exit=0
else
  rc=$?
  runnerlog_section_end compile failed exit=$rc
  exit "$rc"
fi
"""


_PYTHON_SNIPPET = """\
import sys
sys.path.insert(0, @LIB_DIR@)
import runnerlog

with runnerlog.section("compile"):
    # ... do work ...
    runnerlog.metric(files=42, bytes=12345)
    runnerlog.event("doc 1 of 19 complete")
"""


_CLI_SNIPPET = """\
runnerlog section_start compile
if go build ./...; then
  runnerlog metric files=42
  runnerlog event "build finished"
  runnerlog section_end compile ok exit=0
else
  rc=$?
  runnerlog section_end compile failed exit=$rc
  exit "$rc"
fi
"""


def cmd_emit(args: argparse.Namespace) -> int:
    """Emit a single ::run:: protocol line to stdout.

    Author-facing: this is what `runnerlog <verb> ...` ultimately invokes.
    The CLI and shell helpers share this encoder. Python emits directly.
    """
    verb = args.verb
    if verb not in runnerlog.EVENT_VERBS:
        raise ValueError(f"runnerlog expects one of {sorted(runnerlog.EVENT_VERBS)}")
    payload: dict[str, Any] = {"v": verb}

    # The first argument is literal, including any "=" inside a message or name.
    fields = list(args.fields)
    if verb != "metric":
        key = "name" if verb in ("section_start", "section_end") else "msg"
        if not fields or not fields[0].strip():
            raise ValueError(f"runnerlog {verb} requires a {key}")
        payload[key] = fields.pop(0)

    positional: list[str] = []
    kvs: dict[str, Any] = {}
    for raw in fields:
        if "=" in raw and not raw.startswith("="):
            k, v = raw.split("=", 1)
            kvs[k] = _coerce_value(v)
        else:
            positional.append(raw)

    if verb == "section_end" and positional:
        payload["status"] = positional.pop(0)
    elif verb in ("event", "fail") and positional:
        payload["msg"] = " ".join([payload["msg"], *positional])
        positional.clear()

    # Remaining positional get folded into kvs as bare flags (rare)
    for p in positional:
        kvs[p] = True

    for key in kvs:
        if key in payload or key == "ts":
            raise ValueError(f"runnerlog {verb} cannot override {key}")
    runnerlog.emit(payload | kvs)
    return 1 if verb == "fail" else 0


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
        number = float(s)
        return number if math.isfinite(number) else s
    except ValueError:
        pass
    return s
