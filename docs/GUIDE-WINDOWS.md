## Windows

- For commands, Runner tries Git Bash (optional), PowerShell 7, Windows PowerShell, then cmd. Use normal Windows paths for `cwd`, e.g. `C:/src/app`. Quote spaces. Run PowerShell scripts with `pwsh -File Tools/build.ps1` or `powershell -NoProfile -File Tools/build.ps1`. Use `cmd //c "dir /b"` from Git Bash. `RUNNER_SHELL` can select pwsh, powershell or cmd. The gate still parses Bash syntax.
- Agent turns use direct launch, independent of the command shell. Use a native executable or the CLI’s npm shim. The CLI can have its own shell requirements.
- Check `shell`, `shellPath` and `detach` in metadata. Modes `free`, `breakaway` and `wmi` survive disconnect. In `job-bound` mode the session can end the run. Launch from an independent terminal for persistence. Explicit kill and restart use a Job Object or process-tree termination.
- Separate stdout and stderr pipes can buffer native output. Check status during silence. Runner sets `PYTHONUNBUFFERED=1` and `COLUMNS=200`.
- Use `runner_helpers` for Git Bash, PowerShell and Python snippets. The installer places `runnerlog.cmd` and `runner-cli.exe` under `~/.local/bin`. Restart the client after installation to pick up PATH changes. Use `RUNNER_PYTHON` inside runs to avoid Store aliases.
