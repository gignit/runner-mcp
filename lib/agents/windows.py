"""Windows equivalent of a plugin's prompt redirection and renderer pipe."""

import json
import shutil
import subprocess
import sys
from pathlib import Path


def pipeline(prompt: Path, argv: list[str], package: str, renderer: Path, mode: str = "stdin") -> str:
    # The supervisor passes this directly to CreateProcess. Only the prompt
    # path goes on this command line, never the operator's message.
    return subprocess.list2cmdline(
        [
            sys.executable,
            "-X",
            "utf8",
            str(Path(__file__).resolve()),
            str(prompt),
            str(renderer),
            mode,
            package,
            *argv,
        ]
    )


def native_command(argv: list[str], package: str) -> list[str]:
    """Bypass npm batch shims so cmd.exe cannot interpret prompt characters."""
    exe = Path(shutil.which(argv[0]) or argv[0])
    if exe.suffix.lower() not in (".cmd", ".bat"):
        return [str(exe), *argv[1:]]
    modules = exe.parent.parent if exe.parent.name == ".bin" else exe.parent / "node_modules"
    root = modules / package
    if not (root / "package.json").is_file():
        raise ValueError(f"Cannot resolve {exe}. Use a native executable or the {package} npm shim.")
    manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
    entry = manifest["bin"]
    target = root / (entry[exe.stem] if isinstance(entry, dict) else entry)
    if target.suffix.lower() == ".exe":
        return [str(target), *argv[1:]]
    node = exe.with_name("node.exe")
    return [str(node) if node.is_file() else "node", str(target), *argv[1:]]


def run(prompt: str, renderer: str, mode: str, package: str, *args: str) -> int:
    argv = native_command(list(args), package)
    python = [sys.executable, "-X", "utf8"]
    with open(prompt, "rb") as source:
        if mode == "wrapped":
            # The plugin's own renderer starts its CLI and inherits stdin.
            return subprocess.call([*python, renderer, *argv], stdin=source)
        if mode != "stdin":
            argv.append(mode + source.read().decode("utf-8"))
        with subprocess.Popen(
            argv, stdin=source if mode == "stdin" else subprocess.DEVNULL, stdout=subprocess.PIPE
        ) as cli:
            with subprocess.Popen([*python, renderer], stdin=cli.stdout) as reader:
                cli.stdout.close()
                code = reader.wait()
            return code or cli.wait()


if __name__ == "__main__":
    try:
        sys.exit(run(*sys.argv[1:]))
    except (OSError, ValueError, KeyError) as exc:
        print(f"runner: agent launch failed: {exc}", file=sys.stderr)
        sys.exit(1)
