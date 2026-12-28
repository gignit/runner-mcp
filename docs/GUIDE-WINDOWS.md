## Windows

From a development checkout, run `./build.ps1 -Install`. If `python` resolves
to the Store alias or an older interpreter, set `$env:RUNNER_PYTHON` to the
full path of an installed Python 3.10+ executable before building. The
installer saves this choice without changing the system Python.

The comparison build uses `runner2`, `runner2-cli.exe`, `runner2log.cmd`
and `.runner2`. Use the corresponding prefixed tools in the examples below.
After restarting your client, ask it to call `runner2_start` with
`cmd: "echo ready"`. OpenCode 2.3.2 on Windows can report an empty
`mcp list` even when the tools work. Check the actual call and the
`mcp.servers.runner2` entry in `opencode.json`.

- Runner tries Git Bash, PowerShell 7, Windows PowerShell, then cmd. Use normal Windows paths for `cwd`, e.g. `C:/src/app`. Quote spaces. Run PowerShell scripts with `pwsh -File Tools/build.ps1` or `powershell -NoProfile -File Tools/build.ps1`. `RUNNER_SHELL` can select pwsh, powershell or cmd. The sanity filter follows the selected executable. PowerShell invocation with `& "C:\Program Files\App\app.exe"` is allowed. Use `-File` for PowerShell scripts.
- Use Git Bash for agent turns. Their prompt redirection and renderer pipelines use Bash syntax. Setting `RUNNER_SHELL` affects agent turns too.
- Check `shell`, `shellPath` and `detach` in metadata. Modes `free`, `breakaway` and `wmi` survive disconnect. In `job-bound` mode the session can end the run. Launch from an independent terminal for persistence. Explicit kill and restart use a Job Object or process-tree termination.
- Separate stdout and stderr pipes can buffer native output. Check status during silence. Runner sets `PYTHONUNBUFFERED=1` and `COLUMNS=200`.
- Use `runner_helpers` for Git Bash, PowerShell and Python snippets. The installer places `runnerlog.cmd` and `runner-cli.exe` under `~/.local/bin`. Restart the client after installation to pick up PATH changes. Use `RUNNER_PYTHON` inside runs to avoid Store aliases.
