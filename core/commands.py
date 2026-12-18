from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

from .storage import find_run_root, resolve_entry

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


def analyze_command(cmd: str) -> dict[str, Any]:
    """Inspect a command WITHOUT modifying it.

    Returns a dict describing the shell patterns present so cmd_start can
    decide whether to gate the command and how to guide the agent:

        {
          "filterPipes": ["grep", "tail"],   # trailing pipe-to-filter tools
          "logicCount": 2,                    # number of &&/||/; -joined cmds
          "multiStep": True,                  # logicCount >= 2
          "shouldGate": True,                 # filterPipes OR multiStep
        }

    We never execute or rewrite; this is detection only.
    """
    result: dict[str, Any] = {
        "filterPipes": [],
        "logicCount": 1,
        "multiStep": False,
        "shouldGate": False,
        "logicSteps": [],
        "logicOps": [],
    }
    if not cmd or not cmd.strip():
        return result

    # Minimal quote-aware splitter (detection only -- never mutates).
    def split_top(s: str, twochar: set[str], onechar: set[str]) -> list[str]:
        out: list[str] = []
        buf: list[str] = []
        in_s = in_d = False
        i = 0
        while i < len(s):
            c = s[i]
            if c == "'" and not in_d:
                in_s = not in_s
                buf.append(c)
            elif c == '"' and not in_s:
                in_d = not in_d
                buf.append(c)
            elif c == "\\" and i + 1 < len(s):
                buf.append(c)
                buf.append(s[i + 1])
                i += 2
                continue
            elif not in_s and not in_d and i + 1 < len(s) and (s[i] + s[i + 1]) in twochar:
                out.append("".join(buf))
                buf = []
                i += 2
                continue
            elif not in_s and not in_d and c in onechar:
                out.append("".join(buf))
                buf = []
                i += 1
                continue
            else:
                buf.append(c)
            i += 1
        out.append("".join(buf))
        return out

    def first_tok(seg: str) -> str:
        try:
            toks = shlex.split(seg.strip(), posix=True)
        except ValueError:
            return ""
        for t in toks:
            if "=" in t and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
                continue
            return os.path.basename(t)
        return ""

    logic_parts = split_top(cmd, {"&&", "||"}, {";"})
    logic_parts = [p for p in logic_parts if p.strip()]
    result["logicCount"] = len(logic_parts)
    result["multiStep"] = len(logic_parts) >= 2
    # Record the individual steps and which chain operators actually appear, so
    # the gate message can NAME the operator and show the exact split into
    # separate runner_start calls (the #1 request from agents who kept
    # re-learning the rule).
    result["logicSteps"] = [p.strip() for p in logic_parts]
    ops_present: list[str] = []
    for op in ("&&", "||", ";"):
        # detect at top level only (reuse split_top: if splitting on just this
        # operator yields >1 part, it is present outside quotes)
        two = {op} if op in ("&&", "||") else set()
        one = {op} if op == ";" else set()
        if len(split_top(cmd, two, one)) > 1:
            ops_present.append(op)
    result["logicOps"] = ops_present

    filters: list[str] = []
    for part in logic_parts:
        pipe_segs = split_top(part, set(), {"|"})
        pipe_segs = [s for s in pipe_segs if s.strip()]
        for seg in pipe_segs[1:]:  # segments AFTER the producer
            tok = first_tok(seg)
            if tok in _FILTER_TOOLS:
                filters.append(tok)
    result["filterPipes"] = filters

    result["shouldGate"] = bool(filters) or result["multiStep"]
    return result


def _runnerlog_lib_dir() -> Path:
    """Absolute path to the installed lib/ dir (where runnerlog.sh lives)."""
    return Path(__file__).resolve().parent.parent / "lib"


def _build_command_gate(cmd: str, analysis: dict[str, Any], cwd: Path) -> dict[str, Any]:
    """Build the positive, instructional rejection payload for a gated cmd.

    We do NOT run anything. The message ENCOURAGES runner use, explains why
    the pattern is gated, and shows the agent the productive path: write a
    small instrumented script under <project>/.runner/scripts/ using the
    runnerlog helpers, then run THAT. Framed so the agent sees this as
    easier than perfectly escaping a compound one-liner -- not as a scolding.
    """
    run_root = find_run_root(cwd)
    scripts_dir = run_root / "scripts"
    lib_sh = _runnerlog_lib_dir() / "runnerlog.sh"
    filters = analysis.get("filterPipes") or []
    multi = analysis.get("multiStep")

    if filters and not multi:
        why = (
            f"Your command pipes into filter/pager tool(s) "
            f"({', '.join(sorted(set(filters)))}). runner already captures the "
            f"FULL output and gives you runner_grep / runner_section / the auto "
            f"stdoutTail, so the pipe both hides output from runner's adapters "
            f"and isn't needed."
        )
        fix = (
            "Re-run just the producer command (drop the trailing filter pipe), "
            "then filter the captured output with runner_grep or runner_section."
        )
    else:
        ops = analysis.get("logicOps") or []
        steps = analysis.get("logicSteps") or []
        # Name the offending operator(s) explicitly up front -- agents reported
        # re-learning the rule because the message never said WHICH operator or
        # HOW to split. e.g. "chain operator '&&' detected".
        op_label = (
            f"chain operator {ops[0]!r} detected"
            if len(ops) == 1
            else "chain operators " + ", ".join(f"{o!r}" for o in ops) + " detected"
        )
        why = (
            f"{op_label}: your command joins {analysis.get('logicCount')} steps "
            f"with && / || / ; . As one line you lose per-step visibility (which "
            f"step failed, how long each took) and must escape quotes/pipes across "
            f"the whole thing. Pick ONE of the two fixes below."
        )
        fix = (
            "Split the chain -- run each step as its OWN runner_start "
            "(recommended for a few steps), OR put the steps in a reusable script "
            "and run that (best for repeated/complex work). Both give you "
            "structured per-step status for free."
        )

    payload: dict[str, Any] = {
        "error": "command gated (not run): use runner the productive way",
        "encouragement": (
            "You're using the right tool -- runner is the encouraged way to run "
            "builds, tests, servers, and scripts (don't fall back to raw bash). "
            "This is just the correct usage pattern."
        ),
        "why": why,
        "fix": fix,
    }

    # For a chain, show the EXACT split into separate runner_start calls as the
    # first, most direct option -- so an agent can act without re-deriving it.
    if multi:
        steps = analysis.get("logicSteps") or []
        payload["optionA_splitIntoSeparateRunnerStarts"] = {
            "note": (
                "Run each step as its own runner_start, in order. Best when the "
                "steps are few and you want per-step status. Note: separate runs "
                "do NOT share shell state -- if a later step depends on a `cd` or "
                "an env var set by an earlier one, fold that into the step's own "
                "cmd (or use cwd=), or use option B."
            ),
            "calls": [{"tool": "runner_start", "cmd": s, "cwd": str(cwd)} for s in steps],
        }
    payload["optionB_scriptWorkflow"] = {
        "note": (
            "Put reusable/one-off runner scripts in this project's "
            ".runner/scripts/ directory. It's already git-excluded (no "
            "project noise), lives next to your runs, and you can copy / "
            "reuse / enhance these scripts later. Instrument them with the "
            "runnerlog helpers so each step reports structured status "
            "(section_start/end, metric, event) -- much better than parsing "
            "raw stdout, and easier than escaping everything by hand."
        ),
        "scriptsDir": str(scripts_dir),
        "suggestedPath": str(scripts_dir / "task.sh"),
        "template": (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f'source "{lib_sh}"\n'
            "\n"
            'runnerlog_section_start "step1"\n'
            "# ... first command ...\n"
            'runnerlog_section_end "step1" ok exit=$?\n'
            "\n"
            'runnerlog_section_start "step2"\n'
            "# ... next command ...\n"
            'runnerlog_section_end "step2" ok exit=$?\n'
        ),
        "thenRun": "runner_start "
        + json.dumps({"cmd": f'bash "{scripts_dir / "task.sh"}"', "cwd": str(cwd)}),
        "helpersTool": (
            "Call runner_helpers for ready-to-paste bash/python/CLI "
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


_SUFFIX_DECIMAL_CAP = 10000  # 0000..9999


_SUFFIX_LETTER_BLOCK = 1000  # 000X..999X per letter


_SUFFIX_LETTER_CAP = _SUFFIX_DECIMAL_CAP + 26 * _SUFFIX_LETTER_BLOCK  # 36000


def _encode_suffix(index: int) -> str:
    """Encode a non-negative index into the 4-char suffix scheme."""
    if index < 0:
        index = 0
    if index < _SUFFIX_DECIMAL_CAP:
        return f"{index:04d}"
    over = index - _SUFFIX_DECIMAL_CAP
    if over < 26 * _SUFFIX_LETTER_BLOCK:
        letter_idx, head = divmod(over, _SUFFIX_LETTER_BLOCK)
        letter = chr(ord("A") + letter_idx)
        return f"{head:03d}{letter}"
    # Beyond 35999: fall back to plain decimal (rare; ~36k+ runs of one
    # base name in a single project).
    return str(index)


def _decode_suffix(s: str) -> int | None:
    """Decode a suffix string back to its index, or None if not a known
    encoding."""
    if not s:
        return None
    # Pure decimal (covers 0000..9999 and the fallback large numbers)
    if s.isdigit():
        return int(s)
    # 3-digit head + uppercase letter trailer
    if len(s) == 4 and s[:3].isdigit() and s[3].isupper() and "A" <= s[3] <= "Z":
        head = int(s[:3])
        letter_idx = ord(s[3]) - ord("A")
        return _SUFFIX_DECIMAL_CAP + letter_idx * _SUFFIX_LETTER_BLOCK + head
    return None


def _next_unique_name(
    run_root: Path, base_name: str, always_suffix: bool, origin: Path | None = None
) -> str:
    """Resolve a unique run name within the given project run root.

    `base_name` is the desired name (either explicit from the agent or
    auto-derived from the cmd).

    `always_suffix=True` (auto-derived) always appends a 4-char counter
    suffix so multiple runs of the same cmd are individually addressable
    (`go-test-0000`, `go-test-0001`, ...). The counter is monotonic from
    the existing max -- gaps are NEVER reused. If a session has
    go-test-0123 and 0000-0122 were purged, the next run is go-test-0124.
    This preserves chronological ordering.

    `always_suffix=False` (explicit name) honors the agent's chosen name
    exactly when no collision exists. On collision (or when -NNNN
    siblings exist), suffixes with the monotonic-from-max rule.

    Suffix encoding (see _encode_suffix): 0000-9999 then 000A-999Z.
    Stays exactly 4 chars across the first 36000 runs per base name.
    """
    existing: set[str] = set()
    max_index: int = -1
    suffix_re = re.compile(r"^" + re.escape(base_name) + r"-(\S+)$")
    for root in {run_root, origin or run_root}:
        if not root.exists():
            continue
        for entry in root.iterdir():
            resolved = resolve_entry(entry)
            if resolved is None:
                continue
            _, meta = resolved
            if not (meta and isinstance(meta.get("name"), str)):
                continue
            existing_name = meta["name"]
            existing.add(existing_name)
            m = suffix_re.match(existing_name)
            if m:
                idx = _decode_suffix(m.group(1))
                if idx is not None and idx > max_index:
                    max_index = idx

    # Explicit names: honor exactly when no collision and no suffixed siblings.
    if not always_suffix and base_name not in existing and max_index < 0:
        return base_name

    next_idx = max_index + 1 if max_index >= 0 else 0
    return f"{base_name}-{_encode_suffix(next_idx)}"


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
