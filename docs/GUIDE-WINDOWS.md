## Windows

From a development checkout, run `.\build.ps1 -Install`. Runner checks
`RUNNER_PYTHON`, the interpreter saved by this installation, then
`python3`, `python` and `py -3`. Each must pass a Python 3.10+ and SQLite
check before use. If Python is missing from PATH on first install, replace
the example path below with the full path to your interpreter.

```powershell
$env:RUNNER_PYTHON = 'C:\Path\To\python.exe'
.\build.ps1 -Install
```

Repeat installs reuse the saved interpreter without changing the system Python.

After restarting your client, ask it to call `runner_start` with
`cmd: "echo ready"`. OpenCode 2.3.2 on Windows can report an empty
`mcp list` even when the tools work. Check the actual call and the
`mcp.servers.runner` entry in `opencode.json`.

- Runner tries PowerShell 7, Windows PowerShell, Git Bash, then cmd. Use normal Windows paths for `cwd`, e.g. `C:/src/app`. Quote spaces. Run PowerShell scripts with `pwsh -File Tools/build.ps1` or `powershell -NoProfile -File Tools/build.ps1`. Set `shell` in the user configuration file or override it with `RUNNER_SHELL`. Choose bash, pwsh, powershell or cmd for commands. The sanity filter follows the selected executable. PowerShell invocation with `& "C:\Program Files\App\app.exe"` is allowed. Use `-File` for PowerShell scripts.
- Agent turns always use Git Bash for prompt redirection and renderer pipelines. Install Git for Windows to run agents. A command shell override leaves agent turns on Bash.
- Check `shell`, `shellPath` and `detach` in metadata. Modes `free`, `breakaway` and `wmi` survive disconnect. In `job-bound` mode the session can end the run. Launch from an independent terminal for persistence. Explicit kill and restart use a Job Object or process-tree termination.
- Separate stdout and stderr pipes can buffer native output. Check status during silence. Runner sets `PYTHONUNBUFFERED=1` and `COLUMNS=200`.
- Use `runner_helpers` for Git Bash, PowerShell and Python snippets. The installer places `runnerlog.cmd` and `runner-cli.exe` under `~/.local/bin`. Restart the client after installation to pick up PATH changes. Use `RUNNER_PYTHON` inside runs to avoid Store aliases.
