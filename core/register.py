"""User-scoped registrations shared by both installers. Preserve custom entries."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = str(ROOT / "core/server.py")
PREVIOUS = str(ROOT / "mcp/dist/index.js")
PYTHON = sys.executable
HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")


def edit_config(path, key, remove, *, opencode=False):
    if path.is_symlink():
        path = path.resolve()
    config = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    servers = config.setdefault(key, {})
    entry = servers.get("runner", {})
    if entry:
        argv = entry.get("command", []) if opencode else entry.get("args", [])
        if not isinstance(argv, list) or not argv or argv[-1] not in (PREVIOUS, ENTRY):
            print(f"Preserved custom registration in {path}")
            return
    if remove:
        if not entry:
            return
        del servers["runner"]
    else:
        updated = dict(entry)
        if opencode:
            updated.update(type="local", command=[PYTHON, ENTRY])
            updated.setdefault("enabled", True)
            updated.setdefault("timeout", 600000)
        else:
            updated.update(type="stdio", command=PYTHON, args=[ENTRY])
        if entry == updated:
            return
        servers["runner"] = updated
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
        f.write("\n")
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)
    print(f"Updated {path}")


def register_cli(name, exe, remove):
    def run(*args, check=True):
        return subprocess.run(
            [exe, "mcp", *args], check=check, capture_output=True, text=True, timeout=45, cwd=HOME
        )

    scope = ["-s", "user"] if name == "claude" else []
    if name == "claude":
        config = (
            Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
            if os.getenv("CLAUDE_CONFIG_DIR")
            else HOME / ".claude.json"
        )
        data = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
        entry = data.get("mcpServers", {}).get("runner")
        current = (entry.get("args") or [""])[-1] if entry else ""
        if entry is not None and not current:
            return
    elif name == "grok":
        current = next(
            (line for line in run("list").stdout.splitlines() if line.strip().startswith("runner:")), ""
        )
    else:
        status = run("get", "runner", check=False)
        current = status.stdout if status.returncode == 0 else ""
    if current:
        if ENTRY in current and not remove:
            print(f"{name}: already registered")
            return
        if PREVIOUS not in current and ENTRY not in current:
            print(f"{name}: preserved custom registration")
            return
        run("remove", "runner", *scope)
    if remove:
        return

    def add(command, script):
        if name == "grok":
            run("add", "runner", "--command", command, "--args", script)
        else:
            options = ["--timeout", "600000"] if name == "copilot" else scope
            run("add", "runner", *options, "--", command, script)

    try:
        add(PYTHON, ENTRY)
    except subprocess.SubprocessError:
        if PREVIOUS in current:
            print(f"{name}: check MCP settings, previous command used {PREVIOUS}", file=sys.stderr)
        raise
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
            if name in ("Code", "Code - Insiders", "Cursor"):
                folder = profiles / name / "User"
                if folder.is_dir():
                    edit_config(folder / "mcp.json", "servers", remove)
                continue
            exe = shutil.which(name)
            if not exe:
                continue
            if name == "opencode":
                edit_config(CONFIG / "opencode/opencode.json", "mcp", remove, opencode=True)
            else:
                register_cli(name, exe, remove)
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as error:
            print(f"{name}: {error}", file=sys.stderr)
            errors.append(name)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main("--remove" in sys.argv))
