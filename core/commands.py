from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

from .identity import PREFIX
from .guide import bash_source
from .storage import find_run_root

# Tools treated as pure output-filters when they appear AFTER a pipe.
_FILTER_TOOLS = {
    "head",
    "tail",
    "grep",
    "egrep",
    "fgrep",
    "rg",
    "ack",
    "less",
    "more",
    "wc",
    "cat",
    "awk",
    "sed",
    "cut",
    "sort",
    "uniq",
    "tee",
    "column",
    "fold",
    "fmt",
    "tr",
}


def _split_shell(cmd: str, operators: set[str]) -> tuple[list[str], list[str]]:
    """Keep the original text of each step. Only split outside shell quotes."""
    parts, ops = [], []
    quote = ""
    i = start = 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        else:
            op = cmd[i:i + 2] if cmd[i:i + 2] in operators else c
            if op in operators:
                part = cmd[start:i].strip()
                if part:
                    parts.append(part)
                    ops.append(op)
                i += len(op)
                start = i
                continue
        i += 1
    if tail := cmd[start:].strip():
        parts.append(tail)
    return parts, ops


def _command_words(segment: str) -> list[str]:
    """Look through assignments and common transparent command prefixes."""
    try:
        words = shlex.split(segment)
    except ValueError:
        return []
    i = 0
    while i < len(words):
        name = os.path.basename(words[i])
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]):
            i += 1
        elif name == "command":
            i += 1
            while i < len(words) and words[i] in ("-p", "--"):
                i += 1
        elif name == "env":
            i += 1
            while i < len(words):
                if words[i] in ("-u", "--unset", "-C", "--chdir"):
                    i += 2
                elif words[i] in ("-i", "--ignore-environment", "--"):
                    i += 1
                else:
                    break
        else:
            return [name, *words[i + 1:]]
    return []


def analyze_command(cmd: str, depth: int = 0) -> dict[str, Any]:
    """Detect common ways to hide output or exit status. Never rewrite a command."""
    steps, ops = _split_shell(cmd, {"&&", "||", ";", "\n"})
    filters = []
    wrapped = False
    for step in steps:
        # Bash |& sends stderr through the same filter and masks the producer's exit too.
        segments, _ = _split_shell(step, {"|", "|&"})
        for index, segment in enumerate(segments):
            words = _command_words(segment)
            if not words:
                continue
            if index and words[0] in _FILTER_TOOLS:
                filters.append(words[0])
            # Only inspect obvious local shell programs. SSH arguments,
            # ordinary quoted text and script filenames remain opaque.
            if (depth < 3 and len(words) >= 3 and words[0] in {"bash", "sh", "dash", "zsh"}
                    and re.fullmatch("-[a-zA-Z]*c", words[1])):
                inner = analyze_command(words[2], depth + 1)
                filters.extend(inner["filterPipes"])
                wrapped |= inner["shouldGate"]
    return dict(filterPipes=filters, logicSteps=steps, logicOps=ops, wrapped=wrapped,
                shouldGate=bool(filters or wrapped or len(steps) > 1))


def _suggest_split(analysis: dict, cwd: Path) -> list[dict]:
    """Only offer calls for independent commands or a literal leading cd."""
    steps, ops = analysis["logicSteps"], analysis["logicOps"]
    if (analysis["wrapped"] or analysis["filterPipes"] or len(steps) < 2
            or len(ops) != len(steps) - 1 or len(set(ops)) != 1):
        return []
    if any(re.search(r"[$`#(){}<>|&]|\\\n", step) for step in steps):
        return []
    if len(steps) == 2 and ops == ["&&"] and steps[0].startswith("cd ") and os.name != "nt":
        words = _command_words(steps[0])
        if (len(words) != 2 or words[1].startswith(("-", "~"))
                or not re.fullmatch(r"[\w./ -]+", words[1])):
            return []
        directory = cwd / words[1]
        try:
            if not directory.is_dir() or directory.resolve() != directory.absolute():
                return []
        except (OSError, RuntimeError):
            return []
        cwd, steps = directory, steps[1:]
    # Shell builtins, substitutions and assignments can carry state between
    # steps. Offer the script instead of a plausible but incorrect sequence.
    stateful = set(
        "cd export unset set source . pushd popd eval exec trap read alias umask exit return "
        "ulimit declare typeset shift for if while case until do then else".split()
    )
    for step in steps:
        words = _command_words(step)
        if (not words or words[0] in stateful or re.match(r"\w+=", step)
                or analyze_command(step)["shouldGate"]):
            return []
    return [dict(tool=f"{PREFIX}_start", cmd=step, cwd=str(cwd)) for step in steps]


def _build_command_gate(cmd: str, analysis: dict[str, Any], cwd: Path) -> dict[str, Any]:
    """Suggest independent steps or a script without modifying the command."""
    scripts_dir = find_run_root(cwd) / "scripts"
    task = scripts_dir / "task.sh"
    reasons = []
    if analysis["filterPipes"]:
        names = ", ".join(sorted(set(analysis["filterPipes"])))
        reasons.append(f"Piping into {names} can hide output and the producer's exit code.")
    if len(analysis["logicSteps"]) > 1:
        labels = ", ".join(dict.fromkeys(repr(op) for op in analysis["logicOps"]))
        reasons.append(f"Command chain ({labels}) obscures individual results.")
    if analysis["wrapped"]:
        reasons.append("The local shell wrapper contains a gated command.")
    payload: dict[str, Any] = {
        "error": "command gated (not run)",
        "why": " ".join(reasons),
        "fix": f"Run the producer directly with {PREFIX}_start and search with {PREFIX}_grep. "
               "Use a script for shared state or dependent steps. Preserve exit codes.",
    }
    calls = _suggest_split(analysis, cwd)
    if calls:
        condition = {"&&": "Continue only on success.", "||": "Continue only on failure."}
        payload["optionA_splitIntoSeparateRunnerStarts"] = {
            "note": "Check cwd before submitting. Separate calls do not share shell state. "
                    + condition.get(analysis["logicOps"][0], "Check each exit code before continuing."),
            "calls": calls,
        }
    payload["optionB_scriptWorkflow"] = {
        "note": (
            "Put reusable/one-off runner scripts in this project's "
            f".{PREFIX}/scripts/ directory. Check git status before committing. "
            "Instrument them with the "
            "runnerlog helpers so each step reports structured status "
            "(section_start/end, metric, event) -- much better than parsing "
            "raw stdout, and easier than escaping everything by hand."
        ),
        "scriptsDir": str(scripts_dir),
        "suggestedPath": str(task),
        "template": (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"{bash_source()}\n\n"
            "runnerlog_section_start step1\n"
            "if your_command_here; then\n"
            "  runnerlog_section_end step1 ok exit=0\n"
            "else\n"
            "  rc=$?\n"
            "  runnerlog_section_end step1 failed exit=$rc\n"
            '  exit "$rc"\n'
            "fi\n"
        ),
        "thenRun": f"{PREFIX}_start "
        + json.dumps({"cmd": "bash " + shlex.quote(task.as_posix()), "cwd": str(cwd)}),
        "helpersTool": (
            f"Call {PREFIX}_helpers for ready-to-paste bash/python/CLI "
            "instrumentation snippets and exact paths."
        ),
    }
    payload["escapeHatch"] = (
        "If this chain is truly one atomic step that MUST share shell state "
        "(e.g. `cd x && ./run`) and neither option above fits, re-send with "
        "noScrub: true to run the exact string verbatim."
    )
    payload["yourCommand"] = cmd
    return payload


def _derive_name(cmd: str) -> str:
    """Derive a default human label from the command.

    Skips no-op shell prefixes that aren't representative of what the
    command is actually doing -- agents commonly write
    `cd /path && go test ./...` and we'd rather call that "go-test"
    than "cd". We unwrap:
      - `cd <dir> && <real cmd>`
      - leading env-var assignments (FOO=bar baz)
      - `bash -c "<real cmd>"` / `sh -c "..."`
    Then take the first 1-2 tokens of the real cmd, joined by `-`,
    so `go test ./...` -> `go-test`, `make reinstall` -> `make-reinstall`.
    """
    if not cmd:
        return "run"

    SKIP_PREFIXES = {"sudo", "time", "nice", "ionice", "exec", "command"}
    SHELL_DASH_C = {"bash", "sh", "zsh", "dash"}

    def first_real_segment(s: str) -> tuple[list[str], str]:
        # Walk past `cd <dir> &&`, `bash -c "..."`, env-var prefixes, and
        # other no-op shell wrappers. Returns the post-skip token list.
        while True:
            try:
                tokens = shlex.split(s, posix=True)
            except ValueError:
                return (s.split(), s)
            if not tokens:
                return (tokens, s)
            # Skip env-var assignments (FOO=bar) -- always.
            i = 0
            while i < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[i]):
                i += 1
            if i >= len(tokens):
                return (tokens, s)
            head = os.path.basename(tokens[i])
            if head == "cd" and i + 1 < len(tokens):
                # Look for `&&` / `;` after the directory
                rest_idx = i + 2
                if rest_idx < len(tokens) and tokens[rest_idx] in ("&&", ";"):
                    s = " ".join(_shell_quote(t) for t in tokens[rest_idx + 1 :])
                    continue
            if (
                head in SHELL_DASH_C
                and i + 1 < len(tokens)
                and tokens[i + 1] == "-c"
                and i + 2 < len(tokens)
            ):
                s = tokens[i + 2]
                continue
            if head in SKIP_PREFIXES and i + 1 < len(tokens):
                s = " ".join(_shell_quote(t) for t in tokens[i + 1 :])
                continue
            # Reached a real command -- return tokens with env-vars stripped.
            return (tokens[i:], s)

    parts, _real = first_real_segment(cmd)
    if not parts:
        return "run"
    base = os.path.basename(parts[0])
    if "." in base:
        base = base.rsplit(".", 1)[0]
    if not base:
        return "run"
    # Include the second token if it looks like a subcommand / target
    # (`go test`, `make reinstall`, `npm run`, `cargo build`).
    if len(parts) >= 2:
        second = parts[1]
        if re.match(r"^[A-Za-z][A-Za-z0-9_-]*$", second) and not second.startswith("-"):
            return f"{base}-{second}"
    return base


def _shell_quote(s: str) -> str:
    """Re-quote a shlex token for embedding back into a shell string."""
    if not s or re.search(r"[\s'\"\\$`&|;<>()*?{}\[\]!~#]", s):
        return "'" + s.replace("'", "'\"'\"'") + "'"
    return s
