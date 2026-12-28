"""Command quality hints for Runner starts. Never change the supplied command."""

from __future__ import annotations

import ntpath
import re
from dataclasses import dataclass
from pathlib import Path

from .identity import PREFIX
from .storage import find_run_root


@dataclass(frozen=True)
class Rules:
    shells: tuple[str, ...]
    escape: str
    quotes: str
    operators: dict[str, str]
    detached: tuple[str, ...] = ()
    substitutions: tuple[str, ...] = ()
    invoke: str = ""


# Keys are shell syntax, values are the short reasons shown to the caller.
COMMON = {
    "|": "Pipeline", ">": "Redirection", "<": "Redirection",
    "&&": "Command chain", "||": "Command chain", "\n": "Multiple statements",
}
SANITY_FILTERS = {
    "posix": Rules(
        ("bash", "sh", "zsh", "dash", "ksh", "git-bash"), "\\", "\"'",
        {**COMMON, ";": "Command chain", "|&": "Pipeline", "&": "Background execution",
         ">&": "Redirection", "<&": "Redirection", "&>": "Redirection"},
        detached=("nohup", "disown", "setsid"), substitutions=("$(", "`"),
    ),
    "powershell": Rules(
        ("powershell", "pwsh"), "`", "\"'",
        {**COMMON, ";": "Command chain", ">&": "Redirection", "&": "Background execution"},
        detached=("start-process", "start-job"), substitutions=("$(",), invoke="&",
    ),
    "cmd": Rules(
        ("cmd",), "^", '"', {**COMMON, "&": "Command chain", ">&": "Redirection"},
        detached=("start",),
    ),
}

# Full matches on executable basename and option. Stop at the script name.
INLINE_INTERPRETERS = {
    r"python(?:[23](?:\.\d+)?)?|py": r"-c",
    r"node|nodejs": r"-e|--eval(?:=.*)?",
    r"bash|sh|dash|ksh|zsh": r"-[a-zA-Z]*c",
    r"powershell|pwsh": r"(?i)-(?:command|c|encodedcommand|enc)",
    r"cmd": r"(?i)//?[ck]",
}
OPTIONS_WITH_VALUE = {"-X", "-W", "-executionpolicy", "-inputformat", "-outputformat"}
WRAPPERS = {"env", "command"}


def _basename(executable: str) -> str:
    # ntpath handles both slash styles on every host, including bare names.
    return ntpath.basename(executable).lower().removesuffix(".exe")


def _scan(cmd: str, rules: Rules) -> tuple[list[str], list[str]]:
    """Scan once for unquoted operators and the words of a simple invocation."""
    words, violations = [], []
    word = quote = ""
    i = 0
    cmd = cmd.strip()
    while i < len(cmd):
        ch = cmd[i]
        pair = cmd[i:i + 2]
        i += 1
        if ch == rules.escape and quote != "'" and i < len(cmd):
            if cmd[i] != "\n":
                word += cmd[i]
            i += 1
        elif ch == quote:
            quote = ""
        elif not quote and ch in rules.quotes:
            quote = ch
        elif quote != "'" and cmd.startswith(rules.substitutions, i - 1):
            violations.append("Command substitution")
        elif quote:
            word += ch
        elif ch == rules.invoke and not words and not word:
            continue
        elif ch in rules.operators or pair in rules.operators:
            op = pair if pair in rules.operators else ch
            violations.append(rules.operators[op])
            i += len(op) - 1
        elif ch.isspace():
            if word:
                words.append(word)
                word = ""
        else:
            word += ch
    if word:
        words.append(word)
    return words, list(dict.fromkeys(violations))


def _invocation(words: list[str], rules: Rules) -> str | None:
    args = iter(words)
    # Look past simple environment assignments and transparent wrappers.
    for word in args:
        program = _basename(word)
        if program not in WRAPPERS and not re.match(r"^[A-Za-z_]\w*=", word):
            break
    else:
        return None
    if program in rules.detached:
        return "Detached process"
    option = next((opt for exe, opt in INLINE_INTERPRETERS.items() if re.fullmatch(exe, program)), None)
    if option:
        for arg in args:
            if re.fullmatch(option, arg):
                return "Inline scripting"
            if not arg.startswith("-") or arg == "--":
                break
            if arg in OPTIONS_WITH_VALUE or arg.lower() in OPTIONS_WITH_VALUE:
                next(args, None)
    return None


def sanity_filter(cmd: str, shell: str, cwd: Path) -> dict | None:
    """Reject common mistakes before allocating a run. Unknown shells pass through."""
    name = _basename(shell)
    rules = next((r for r in SANITY_FILTERS.values() if name in r.shells), None)
    if rules is None:
        return None
    words, violations = _scan(cmd, rules)
    if not violations and (reason := _invocation(words, rules)):
        violations.append(reason)
    if not violations:
        return None
    return {
        "executed": False,
        "error": "Runner sanity filter rejected this command.",
        "violations": violations,
        "guidance": (
            "Run one command with cwd. Runner captures both streams and the exit code. "
            f"Use {PREFIX}_grep to search and blocking:false for services. "
            "For complex work, write a reusable script with CLI options, small functions "
            f"and meaningful exit codes. See {PREFIX}_helpers. Put temporary scripts in scriptsDir."
        ),
        "scriptsDir": str(find_run_root(cwd) / "scripts"),
        "override": "Use bypassSanityFilter=true only for intentional shell composition.",
    }
