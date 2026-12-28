from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from pathlib import Path

from .conversations import cmd_agent, cmd_models
from .config import config_path, default_agent, request_settings
from .execution import cmd_restart, cmd_start
from .guide import cmd_emit, cmd_guide, cmd_helpers
from .lifecycle import cmd_kill
from .maintenance import cmd_purge
from .parsing import _ADAPTERS_BY_NAME
from .polling import cmd_status
from .queries import cmd_grep, cmd_section, cmd_wait_for
from .scoreboard import cmd_list
from .settings import BLOCKING_WAIT_SEC, STATE_HOME, VERSION, _agents_module
from .supervisor import cmd_supervise


def command_tree():
    parser = argparse.ArgumentParser(
        prog="runner",
        description="runner -- fire-and-forget script execution with structured telemetry",
    )
    sub = parser.add_subparsers(dest="operation", required=True)

    # start
    p = sub.add_parser("start", help="spawn a script detached")
    p.add_argument("--cmd", required=True, help="full shell command to execute")
    p.add_argument("--cwd", help="working directory (default: current)")
    p.add_argument("--remote-host", help="SSH alias, cwd is on that host")
    p.add_argument("--name", help="display name, preserved as supplied (default derived from command)")
    p.add_argument("--description", help="optional free-text description of what the run is doing or why")
    p.add_argument(
        "--blocking",
        action="store_true",
        help=f"wait for completion (max {BLOCKING_WAIT_SEC}s). A timeout leaves the job running.",
    )
    p.add_argument(
        "--no-blocking", dest="blocking", action="store_false", help="fire-and-forget; return immediately"
    )
    p.set_defaults(blocking=True)
    p.add_argument(
        "--parser",
        choices=["auto", "none", *_ADAPTERS_BY_NAME],
        default="auto",
        help="output parser: auto (default), none (markers only), or a specific adapter name",
    )
    p.add_argument(
        "--bypass-sanity-filter",
        action="store_true",
        help="skip sanity checks for intentional shell composition",
    )
    p.add_argument("--pretty", action="store_true", help="pretty-print JSON (used in blocking response)")
    p.set_defaults(func=cmd_start)

    # restart
    p = sub.add_parser("restart", help="kill + respawn an existing run under the same runId")
    p.add_argument("--run-id", required=True)
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument("--remote-host", help="SSH alias, inherited when omitted")
    p.set_defaults(func=cmd_restart)

    # status
    p = sub.add_parser("status", help="get run status (delta-aware; auto-waits for blocking-mode runs)")
    p.add_argument("--run-id", required=True)
    p.add_argument("--agent", help="agent identifier for delta tracking (default: 'default')")
    p.add_argument("--since", type=int, help="line cursor to use instead of tracker")
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument(
        "--verbose", action="store_true", help="include line numbers, full sections, raw events, meta"
    )
    p.add_argument(
        "--wait",
        dest="wait",
        action="store_true",
        default=None,
        help="force auto-wait (default: yes for blocking-mode runs, no for services)",
    )
    p.add_argument(
        "--no-wait",
        dest="wait",
        action="store_false",
        help="return immediately even if the run is blocking-mode",
    )
    p.add_argument("--pretty", action="store_true", help="pretty-print JSON")
    p.add_argument("--grep", help="optional regex; embeds grep matches in the response")
    p.add_argument("--grep-stream", choices=["stdout", "stderr", "both"], default="both")
    p.add_argument("--grep-a", type=int, default=0, help="lines of context after each match")
    p.add_argument("--grep-b", type=int, default=0, help="lines of context before each match")
    p.add_argument("--grep-limit", type=int)
    p.add_argument("--grep-ignore-case", action="store_true")
    p.set_defaults(func=cmd_status)

    # section
    p = sub.add_parser("section", help="drill into a single section")
    p.add_argument("--run-id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--occurrence", type=int, help="1-based occurrence (default: 1)")
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument(
        "--verbose",
        action="store_true",
        help="include passing/skipping per-test events for adapter-driven runs",
    )
    p.add_argument("--pretty", action="store_true")
    p.add_argument("--grep", help="optional regex; embeds grep matches in the response")
    p.add_argument("--grep-stream", choices=["stdout", "stderr", "both"], default="both")
    p.add_argument("--grep-a", type=int, default=0)
    p.add_argument("--grep-b", type=int, default=0)
    p.add_argument("--grep-limit", type=int)
    p.add_argument("--grep-ignore-case", action="store_true")
    p.set_defaults(func=cmd_section)

    # wait-for
    p = sub.add_parser(
        "wait-for",
        help=f"block until a regex appears in logs (or run exits / wait elapses, max {BLOCKING_WAIT_SEC}s)",
    )
    p.add_argument("--run-id", required=True)
    p.add_argument("--pattern", required=True, help="regex to look for")
    p.add_argument("--stream", choices=["stdout", "stderr", "both"], default="both")
    p.add_argument("--ignore-case", action="store_true")
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument("--pretty", action="store_true")
    p.set_defaults(func=cmd_wait_for)

    # grep (standalone)
    p = sub.add_parser("grep", help="search stdout.log + stderr.log for a regex")
    p.add_argument("--run-id", required=True)
    p.add_argument("--pattern", required=True)
    p.add_argument("--stream", choices=["stdout", "stderr", "both"], default="both")
    p.add_argument("--A", dest="a", type=int, default=0, help="lines of context after each match")
    p.add_argument("--B", dest="b", type=int, default=0, help="lines of context before each match")
    p.add_argument("--limit", type=int)
    p.add_argument("--ignore-case", action="store_true")
    p.add_argument(
        "--all-turns",
        dest="all_turns",
        action="store_true",
        help="for sub-agent runs, search the entire conversation history "
        "(all turns). Default scopes to the current turn only. "
        "Matches in --all-turns mode are annotated with `turn: N`.",
    )
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument("--pretty", action="store_true")
    p.set_defaults(func=cmd_grep)

    # list
    p = sub.add_parser("list", help="list runs (scoreboard with health signals)")
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument("--state", choices=["starting", "running", "exited"])
    p.add_argument("--name", help="regex (or substring) to filter by name")
    p.add_argument("--limit", type=int)
    p.add_argument("--pretty", action="store_true")
    p.set_defaults(func=cmd_list)

    # kill
    p = sub.add_parser("kill", help="kill a running script (SIGKILL on process group)")
    p.add_argument("--run-id", required=True)
    p.add_argument("--cwd", help="working directory used to find run root")
    p.set_defaults(func=cmd_kill)

    # purge
    p = sub.add_parser("purge", help="remove run directories with a structured report")
    p.add_argument("--run-id", help="purge a single run by id (resolved via global index)")
    p.add_argument(
        "--older-than",
        type=int,
        default=0,
        help="purge terminal runs whose endedAt is older than N seconds",
    )
    p.add_argument(
        "--result", choices=["success", "failed"], help="filter to terminal runs with this result"
    )
    p.add_argument("--cwd", help="working directory used to find run root")
    p.add_argument("--pretty", action="store_true")
    p.set_defaults(func=cmd_purge)

    # guide
    p = sub.add_parser("guide", help="print the agent-facing usage guide (markdown)")
    p.set_defaults(func=cmd_guide)

    # helpers
    p = sub.add_parser("helpers", help="describe where the runnerlog library lives")
    p.add_argument("--pretty", action="store_true")
    p.set_defaults(func=cmd_helpers)

    # emit (used by lib/runnerlog CLI shim)
    p = sub.add_parser("emit", help="emit one ::run:: protocol line (used by runnerlog helper)")
    p.add_argument("verb")
    p.add_argument("fields", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_emit)

    # _supervise (internal): the detached half of a spawn
    p = sub.add_parser("_supervise", help=argparse.SUPPRESS)
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=cmd_supervise)

    # agent (sub-agent conversations via research_and_code_assistant_agent)
    p = sub.add_parser(
        "agent",
        help="start, continue, adopt, or poll a sub-agent conversation",
    )
    # No argparse default: cmd_agent must distinguish "omitted" (inherit
    # the conversation's backend on continuation, configured default for new
    # conversations) from an explicit choice (mismatch-checked).
    p.add_argument(
        "--agent",
        default=None,
        help="agent runtime name (configured default for new "
        "conversations; continuations inherit the "
        "conversation's backend)",
    )
    p.add_argument(
        "--model",
        help="optional provider/model override (e.g. anthropic/claude-fable-5). "
        "Omit to use the backend's default. Only supply when the operator "
        "explicitly requests a specific model; invalid values are refused.",
    )
    p.add_argument(
        "--ask",
        help="prompt to send to the sub-agent. omit (with --run-id) to poll for the response on an existing run.",
    )
    p.add_argument(
        "--run-id",
        help="continue an existing conversation (UUIDv7), adopt an external backend session (when --ask is also set), or poll for the response on an existing agent run (when --ask is omitted)",
    )
    p.add_argument("--cwd", help="working directory for the sub-agent process")
    p.add_argument("--remote-host", help="SSH alias for a remote backend CLI")
    p.add_argument(
        "--blocking",
        action="store_true",
        default=True,
        help=f"wait for a reply (max {BLOCKING_WAIT_SEC}s). A timeout leaves the turn running.",
    )
    p.add_argument(
        "--no-blocking",
        dest="blocking",
        action="store_false",
        help="fire-and-forget; return immediately with the runId so the caller can poll later",
    )
    p.add_argument("--pretty", action="store_true")
    p.set_defaults(func=cmd_agent)

    # models (what each agent backend accepts for --model)
    p = sub.add_parser(
        "models",
        help="list the models each agent backend accepts for --model",
    )
    p.add_argument("--agent", default=None, help="only list models for this backend (default: all)")
    p.add_argument("--pretty", action="store_true", help="pretty-print JSON")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("diagnostics", help="Report resolved installation and plugin availability")
    p.set_defaults(func=diagnostics)
    return parser, sub.choices


def diagnostics(args):
    agents = _agents_module()
    details = {}
    try:
        default = default_agent(agents)
    except ValueError as exc:
        args.config_errors.append(str(exc))
        default = None
    for name in agents.names():
        backend = agents.get(name)
        command = getattr(backend, "command", None)
        error = agents.errors.get(name)
        try:
            executable = shutil.which(command()[0] if command else name)
        except (OSError, ValueError, RuntimeError) as exc:
            executable, error = None, str(exc)
            args.config_errors.append(error)
        details[name] = dict(executable=executable, loaded=backend is not None, error=error)
    print(
        json.dumps(
            dict(
                version=VERSION,
                root=str(Path(__file__).resolve().parents[1]),
                python=sys.executable,
                state=str(STATE_HOME),
                configPath=str(config_path()),
                configErrors=args.config_errors,
                defaultAgent=default,
                agents=details,
            )
        )
    )
    return 0


def main(argv=None, *, mcp=False) -> int:
    parser, _ = command_tree()
    args = parser.parse_args(argv)
    args.mcp = mcp
    try:
        with request_settings(args):
            return args.func(args)
    except (OSError, RuntimeError, ValueError, sqlite3.Error, re.error) as exc:
        print(json.dumps(dict(error=str(exc), code=type(exc).__name__)), file=sys.stderr)
        return 1
