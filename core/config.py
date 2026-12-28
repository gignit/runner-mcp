"""Per-user execution settings. Re-read on launch without an MCP restart."""
from __future__ import annotations

import json
import os
import re
import shutil
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from .identity import PREFIX
from .logs import PREVIEW_CHARS
from .settings import AGENT_STALL_SEC, BLOCKING_WAIT_SEC, GREP_LIMIT, IS_WINDOWS, POSIX_SHELL, _win


# The stdio catalog lives across calls. Only the worker handling an actual
# command takes a snapshot, before any spawn or interruption.
@dataclass
class _Request:
    data: dict
    executables: dict[str, str] = field(default_factory=dict)


_request = ContextVar("runner_config", default=None)


def config_path() -> Path:
    override = os.environ.get("RUNNER_MCP_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / f"{PREFIX}-mcp" / "config.json"


def settings() -> dict:
    current = _request.get()
    if current is not None:
        return current.data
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


def _option(key, default=None):
    value = settings()
    for part in key.split("."):
        if not isinstance(value, dict):
            raise ValueError(f"Expected an object for {key.rsplit('.', 1)[0]}")
        if part not in value:
            return default
        value = value[part]
    return value


# (built-in default, minimum, maximum). The operator can shorten waits
# and previews without raising the existing MCP safety ceilings.
_LIMITS = {
    "blockingWaitSec": (BLOCKING_WAIT_SEC, 1, BLOCKING_WAIT_SEC),
    "agents.stallSec": (AGENT_STALL_SEC, 1, 86400),
    "mcp.previewChars": (PREVIEW_CHARS, 32000, PREVIEW_CHARS),
    "mcp.grepLimit": (GREP_LIMIT, 1, GREP_LIMIT),
}


def _reporting_defaults(args, errors):
    def number(key):
        default, minimum, maximum = _LIMITS[key]
        try:
            value = _option(key, default)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{key} must be an integer from {minimum} to {maximum}")
            return value
        except ValueError as exc:
            errors.append(str(exc))
            return default

    op = args.operation
    if op == "diagnostics":
        for key in _LIMITS:
            number(key)
        return
    if op in ("start", "status", "agent", "wait-for"):
        args.wait_sec = number("blockingWaitSec")
    if op == "list":
        args.stall_sec = number("agents.stallSec")
    if args.mcp and op in ("start", "status", "agent", "section", "grep", "wait-for"):
        args.preview_chars = number("mcp.previewChars")
        if op == "grep" and args.limit is None:
            args.limit = number("mcp.grepLimit")
        if getattr(args, "grep", None) and args.grep_limit is None:
            args.grep_limit = number("mcp.grepLimit")


@contextmanager
def request_settings(args):
    """Reject bad launch settings before mutation. Keep recovery tools usable."""
    op = args.operation
    if op not in {"start", "agent", "restart", "status", "section", "grep", "wait-for",
                  "list", "models", "diagnostics"}:
        yield
        return
    errors = []
    try:
        data = settings()
    except ValueError as exc:
        errors.append(str(exc))
        data = {}
    token = _request.set(_Request(data))
    try:
        _reporting_defaults(args, errors)
        if errors and (op in {"start", "restart", "models"} or (op == "agent" and args.ask)):
            raise ValueError("; ".join(errors))
        if op == "diagnostics":
            args.config_errors = errors
        yield
    finally:
        _request.reset(token)


def default_agent(registry):
    name = _option("agents.default", registry.DEFAULT_AGENT)
    if not isinstance(name, str) or name not in registry.names():
        raise ValueError(f"agents.default must be one of {', '.join(registry.names())}")
    return name


def agent_executable(name: str) -> str | None:
    """Resolve an explicit local override once, before changing the current turn."""
    request = _request.get()
    if request and name in request.executables:
        return request.executables[name]
    env = f"RUNNER_MCP_{name.upper()}_BIN"
    key = env if os.environ.get(env) else f"agents.executables.{name}"
    value = os.environ.get(env) or _option(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{key} must be an executable name or absolute path")
    path = Path(value).expanduser()
    if not path.is_absolute() and path.name != value:
        raise ValueError(f"{key} requires an absolute path or a name on PATH")
    found = shutil.which(str(path))
    if not found:
        raise ValueError(f"Cannot execute {key}: {value}")
    result = os.path.abspath(found)
    if request:
        request.executables[name] = result
    return result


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
