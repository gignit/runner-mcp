"""Noninteractive SSH transport. The supervisor and output files remain local."""
from __future__ import annotations

import base64
import re
import shlex
import subprocess

from .config import remote_host
from .identity import PREFIX


def _ssh(host: dict, script: str) -> list[str]:
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={host['connectTimeoutSec']}",
            host["alias"], script]


def _marker(generation: str) -> str:
    if not re.fullmatch("[0-9a-f]{32}", generation):
        raise ValueError("Invalid SSH run generation")
    return f"{PREFIX}-{generation}"


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode("utf-16-le")).decode("ascii")


def _powershell(shell: str, script: str) -> str:
    exe = "pwsh" if shell == "pwsh" else "powershell"
    return f"{exe}.exe -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand {_encoded(script)}"


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _header(marker: str) -> str:
    # Whole base64 blocks let stop match this invocation without a PID file.
    return ("#" + marker).ljust(((len(marker) + 3) // 3) * 3) + "\n"


def argv(host: dict, generation: str, command: str, *, agent=False) -> list[str]:
    marker = _marker(generation)
    cwd, shell = host["cwd"], host["shell"]
    if shell == "bash":
        # Job control gives the waiting wrapper a group of its own. Keep
        # stdin attached for agent prompts even though the job is asynchronous.
        wrapper = 'bash -c "$1"; exit $?'
        body = (f"cd -- {shlex.quote(cwd)} || exit 1; " if cwd else "")
        if agent:
            body += 'export PATH="$HOME/.local/bin:$PATH"; '
        body += "set -m; " + shlex.join(["bash", "-c", wrapper, marker, command, marker])
        body += ' <&0 & child=$!; wait "$child"'
        return _ssh(host, "exec bash -c " + shlex.quote(body))

    script = _header(marker)
    if cwd:
        script += f"Set-Location -LiteralPath {_literal(cwd)} -ErrorAction Stop\n"
    if agent:
        script += '$env:PATH="$HOME\\.local\\bin;$env:PATH"\n'
    if shell == "cmd":
        # Pass the full command line to cmd.exe without PowerShell re-parsing it.
        script += "$ErrorActionPreference='Stop'\n$p=New-Object System.Diagnostics.ProcessStartInfo\n"
        script += "$p.FileName=$env:ComSpec\n$p.UseShellExecute=$false\n$p.WorkingDirectory=$PWD.Path\n"
        script += "$p.Arguments=" + _literal('/d /s /c "' + command + '"') + "\n"
        script += "$child=[Diagnostics.Process]::Start($p)\n$child.WaitForExit()\nexit $child.ExitCode"
    else:
        script += command + "\nif (!$?) { if ($LASTEXITCODE) {exit $LASTEXITCODE}; exit 1 }"
    return _ssh(host, _powershell(shell, script))


def stop(meta: dict) -> None:
    """Signal only the wrapper belonging to this launch, never a saved PID."""
    host = meta["remote"]
    alias, shell = host["alias"], host["shell"]
    marker = _marker(meta["generation"])
    remote_host(alias, host["cwd"], meta["cmd"])
    if shell == "bash":
        # Match the live group leader by its final argument. No stale PID
        # files after exits and no reliance on a remote Runner installation.
        body = (
            "set -e; p=$(ps -axww -o pid=,pgid=,command= | "
            f"""awk -v tag={marker} '$1==$2 && $NF==tag {{print $1}}'); """
            '[[ "$p" =~ ^[0-9]+$ ]] || exit 3; kill -KILL -- "-$p"'
        )
        script = "bash -c " + shlex.quote(body)
    else:
        tag = _encoded(_header(marker)[:-1])
        script = _powershell(shell, (
            "$ErrorActionPreference='Stop'\n"
            "$p=@(Get-CimInstance Win32_Process -Filter \"Name='powershell.exe' OR Name='pwsh.exe'\" | "
            f"Where-Object {{$_.CommandLine -like '* -EncodedCommand {tag}*'}})\n"
            "if ($p.Count -ne 1) {exit 3}\n"
            "taskkill.exe /PID $p[0].ProcessId /T /F\nexit $LASTEXITCODE"
        ))
    try:
        result = subprocess.run(_ssh(host, script), stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=host["connectTimeoutSec"] + 10)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Timed out stopping SSH job on {alias}") from exc
    if result.returncode:
        detail = result.stderr[-320:].decode("utf-8", "replace").strip()
        raise RuntimeError(f"Could not confirm stop on {alias} (exit {result.returncode}). Check status. {detail}")


def agent_command(runtime, session_id, model):
    # The three supported backends use single-token model and session IDs.
    # Keep the prompt out of shell code, including on cmd.exe.
    def identifier(value):
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./:@+-]*", value):
            raise ValueError("Invalid model or session ID for an SSH agent")
        return value

    if not hasattr(runtime, "turn_command") or not hasattr(runtime, "render_command"):
        raise ValueError("SSH agent turns require a backend with stdin and stream rendering support")
    return runtime.turn_command(session_id, model, identifier)


def pipeline(rdir, meta):
    from .settings import _agents_module

    runtime = _agents_module().get(meta["agentRuntime"])
    prompt = rdir / meta["agentPrompt"]
    ssh = shlex.join(argv(meta["remote"], meta["generation"], meta["cmd"], agent=True))
    return "set -o pipefail; export MSYS2_ARG_CONV_EXCL='*'; " + runtime.render_command(prompt, ssh)
