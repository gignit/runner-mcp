"""User-scoped registrations shared by both installers. Preserve custom entries."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.identity import PREFIX

ROOT = Path(__file__).resolve().parents[1]
ENTRY = str(ROOT / "core/server.py")
PREVIOUS = str(ROOT / "mcp/dist/index.js")
PYTHON = sys.executable
HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")


def missing_script(script):
    # Relative commands, URLs and templated paths cannot be judged here.
    if not isinstance(script, str) or any(token in script for token in ("$", "%", "{")):
        return False
    path = Path(script)
    if not path.is_absolute() or path.suffix.lower() not in (".js", ".cjs", ".mjs", ".py"):
        return False
    return missing_file(path)


def missing_file(path):
    try:
        path.stat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def registered_script(text):
    """Only consider direct launch targets, never arbitrary script options."""
    for line in text.splitlines():
        key, _, value = line.strip().partition(":")
        if key.lower() not in ("args", "command", PREFIX):
            continue
        try:
            argv = [arg.strip("\"'") for arg in shlex.split(value, posix=False)]
        except ValueError:
            continue
        if not argv:
            continue
        if key.lower() == "args":
            # Codex prints its args without quoting paths containing spaces.
            if len(argv) > 1 and any(a.startswith("-") for a in argv):
                continue
            script = value.strip().strip("\"'")
        elif len(argv) == 2 and Path(argv[0]).stem.lower().startswith(("node", "python", "bun")):
            script = argv[1]
        elif len(argv) == 1:
            script = argv[0]
        else:
            continue
        if Path(script).is_absolute() and Path(script).suffix.lower() in (".js", ".cjs", ".mjs", ".py"):
            return script
    return ""


def missing_interpreter(current, entry):
    """Only repair a missing, absolute Python executable for our own entry."""
    if entry is not None:
        command = entry.get("command", "")
        if entry.get("args") != [ENTRY] or entry.get("env"):
            return False
    else:
        command = ""
        for line in current.splitlines():
            key, _, value = line.strip().partition(":")
            if key.lower() == "env" and value.strip() not in ("", "-"):
                return False
            if key.lower() in ("command", PREFIX):
                command = value.strip().removesuffix(" " + ENTRY).strip("\"'")
    if not isinstance(command, str):
        return False
    path = Path(command)
    if not path.is_absolute() or not re.fullmatch(r"python[0-9.]*(?:\.exe)?", path.name, re.I):
        return False
    return missing_file(path)


def clean_claude_projects(data, run, remove):
    for directory, project in (data.get("projects") or {}).items():
        entry = (project.get("mcpServers") or {}).get(PREFIX)
        if not entry or not Path(directory).is_dir():
            continue
        args = entry.get("args") or []
        script = args[-1] if isinstance(args, list) and args else ""
        duplicate = (
            script in (PREVIOUS, ENTRY)
            and len(args) == 1
            and not entry.get("env")
            and not set(entry).difference({"type", "command", "args", "env"})
        )
        if duplicate or (not remove and missing_script(script)):
            run("remove", PREFIX, "-s", "local", cwd=directory)


def opencode_v2(exe):
    try:
        result = subprocess.run(
            [exe, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=10, check=True, cwd=HOME,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    version = re.search(r"(?im)^\s*(?:opencode\s+)?v?(\d+)\.", result.stdout)
    return bool(version and int(version[1]) >= 2)


def edit_config(path, key, remove, *, opencode=False, nested=False):
    if path.is_symlink():
        path = path.resolve()
    config = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    servers = config.setdefault(key, {})
    migrated = {}
    if opencode:
        group = servers.get("servers")
        if isinstance(group, dict):
            # A v1 server can itself be called "servers".
            nested = not isinstance(group.get("type"), str)
        if nested:
            old = servers.get(PREFIX, {})
            command = old.get("command") if isinstance(old, dict) else None
            if isinstance(command, list) and len(command) == 2 and command[1] in (ENTRY, PREVIOUS):
                if old.get("enabled") is False and not remove:
                    print(f"Preserved disabled registration in {path}")
                    return
                migrated = servers.pop(PREFIX)
            servers = servers.setdefault("servers", {})
    entry = servers.get(PREFIX, {})
    if entry:
        argv = entry.get("command", []) if opencode else entry.get("args", [])
        script = argv[-1] if isinstance(argv, list) and argv else ""
        if script not in (PREVIOUS, ENTRY) and (remove or not missing_script(script)):
            print(f"Preserved custom registration in {path}")
            return
    if remove:
        if not entry and not migrated:
            return
        servers.pop(PREFIX, None)
    else:
        updated = dict(entry or migrated)
        if opencode:
            updated.update(type="local", command=[PYTHON, ENTRY])
            if nested:
                if migrated and not entry:
                    updated.pop("enabled", None)
                    updated.pop("timeout", None)
                updated.setdefault("codemode", False)
            else:
                updated.setdefault("enabled", True)
                updated.setdefault("timeout", 600000)
        elif key == "mcpServers":
            updated.update(command=PYTHON, args=[ENTRY])
        else:
            updated.update(type="stdio", command=PYTHON, args=[ENTRY])
        if entry == updated and not migrated:
            return
        servers[PREFIX] = updated
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
        f.write("\n")
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)
    print(f"Updated {path}")


def register_cursor(profiles, remove):
    folder = HOME / ".cursor"
    legacy = profiles / "Cursor/User/mcp.json"
    if not folder.is_dir() and not legacy.parent.is_dir():
        return
    edit_config(folder / "mcp.json", "mcpServers", remove)
    # Earlier installers wrote a VS Code stanza. Only clean up our exact
    # generated shape, never a user's modified command or environment.
    if legacy.is_file():
        data = json.loads(legacy.read_text(encoding="utf-8-sig"))
        entry = data.get("servers", {}).get(PREFIX, {})
        if (set(entry) == {"type", "command", "args"} and entry["type"] == "stdio"
                and entry["args"] == [ENTRY] and entry["command"] == PYTHON):
            edit_config(legacy, "servers", True)


def register_cli(name, exe, remove):
    def run(*args, check=True, cwd=HOME):
        return subprocess.run(
            [exe, "mcp", *args], check=check, capture_output=True, text=True, timeout=45, cwd=cwd
        )

    entry = None
    scope = ["-s", "user"] if name == "claude" else []
    if name == "claude":
        config = (
            Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
            if os.getenv("CLAUDE_CONFIG_DIR")
            else HOME / ".claude.json"
        )
        data = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
        entry = data.get("mcpServers", {}).get(PREFIX)
        current = (entry.get("args") or [""])[-1] if entry else ""
        if entry is not None and not current:
            return
    elif name == "grok":
        current = next(
            (line for line in run("list").stdout.splitlines() if line.strip().startswith(PREFIX + ":")), ""
        )
    else:
        status = run("get", PREFIX, check=False)
        current = status.stdout if status.returncode == 0 else ""
    if current:
        script = current if name == "claude" else registered_script(current)
        if script == ENTRY and not remove and not missing_interpreter(current, entry):
            if name == "claude":
                clean_claude_projects(data, run, remove)
            print(f"{name}: already registered")
            return
        if script not in (PREVIOUS, ENTRY) and (remove or not missing_script(script)):
            print(f"{name}: preserved custom registration")
            return
        run("remove", PREFIX, *scope)
    if remove:
        if name == "claude":
            clean_claude_projects(data, run, remove)
        return

    def add(command, script):
        if name == "grok":
            run("add", PREFIX, "--command", command, "--args", script)
        else:
            options = ["--timeout", "600000"] if name == "copilot" else scope
            run("add", PREFIX, *options, "--", command, script)

    try:
        add(PYTHON, ENTRY)
    except subprocess.SubprocessError:
        if PREVIOUS in current:
            print(f"{name}: check MCP settings, previous command used {PREVIOUS}", file=sys.stderr)
        raise
    if name == "claude":
        clean_claude_projects(data, run, remove)
    print(f"{name}: registered")


def main(remove):
    if sys.platform == "darwin":
        profiles = HOME / "Library/Application Support"
    elif os.name == "nt":
        profiles = Path(os.environ["APPDATA"])
    else:
        profiles = CONFIG
    errors = []
    for name in ("opencode", "claude", "codex", "copilot", "grok", "Code", "Code - Insiders", "Cursor"):
        try:
            if name == "Cursor":
                register_cursor(profiles, remove)
                continue
            if name in ("Code", "Code - Insiders"):
                folder = profiles / name / "User"
                if folder.is_dir():
                    edit_config(folder / "mcp.json", "servers", remove)
                continue
            exe = shutil.which(name)
            if not exe:
                continue
            if name == "opencode":
                edit_config(CONFIG / "opencode/opencode.json", "mcp", remove,
                            opencode=True, nested=opencode_v2(exe))
            else:
                register_cli(name, exe, remove)
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as error:
            print(f"{name}: {error}", file=sys.stderr)
            errors.append(name)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main("--remove" in sys.argv))
