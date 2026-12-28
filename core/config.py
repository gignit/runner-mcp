"""Per-user execution settings. Re-read on launch without an MCP restart."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from .identity import PREFIX
from .settings import IS_WINDOWS, POSIX_SHELL, _win


def config_path() -> Path:
    override = os.environ.get("RUNNER_MCP_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / f"{PREFIX}-mcp" / "config.json"


def settings() -> dict:
    path = config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return data


def command_shell() -> tuple[str, str]:
    override = os.environ.get("RUNNER_SHELL", "").strip() or settings().get("shell")
    if override is not None and (not isinstance(override, str) or not override.strip()):
        raise ValueError("shell must be an executable name or path")
    if IS_WINDOWS:
        return _win.resolve_shell(override)
    exe = shutil.which(override.strip()) if override else POSIX_SHELL
    if not exe:
        raise ValueError(f"Command shell not found: {override}")
    return Path(exe).name, exe


def remote_host(alias: str, cwd: str | None, command: str) -> dict:
    """Authorize the actual command on every start, restart and agent turn."""
    if not isinstance(alias, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", alias):
        raise ValueError("remoteHost must be a plain SSH alias")
    config = settings().get("remoteHosts")
    if not isinstance(config, dict) or config.get("enabled") is not True:
        raise ValueError(f"SSH disabled. Set remoteHosts.enabled to true in {config_path()}")
    allowed = config.get("allowedHosts")
    if allowed is not None and (not isinstance(allowed, list) or alias not in allowed):
        raise ValueError(f"{alias} is not in remoteHosts.allowedHosts")
    hosts = config.get("hosts", {})
    host = hosts.get(alias, {}) if isinstance(hosts, dict) else None
    if not isinstance(host, dict):
        raise ValueError(f"Expected remoteHosts.hosts.{alias} to be an object")
    shell = host.get("shell", "cmd")
    if shell not in ("cmd", "powershell", "pwsh", "bash"):
        raise ValueError("Remote shell must be cmd, powershell, pwsh or bash")
    timeout = config.get("connectTimeoutSec", 10)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise ValueError("remoteHosts.connectTimeoutSec must be an integer from 1 to 300")
    patterns = host.get("allowedCommands")
    if patterns is not None:
        if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
            raise ValueError("allowedCommands must be a list of non-empty regular expressions")
        if not any(re.search(p, command) for p in patterns):
            raise ValueError(f"Command disallowed by remoteHosts.hosts.{alias}.allowedCommands")
    return dict(alias=alias, shell=shell, cwd=cwd, connectTimeoutSec=timeout, transport="ssh")
