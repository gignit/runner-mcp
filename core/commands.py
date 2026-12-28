import os
import re
import shlex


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
