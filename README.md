# Runner MCP

Run commands and collaborate with coding agents from an MCP client. The
`runner-cli` terminal UI shows the same jobs, logs and prompts. Commands
can keep running when the client disconnects.

## Install

Use Python 3.10 or later with SQLite and a Python interpreter you intend to
keep. The installer records its path for GUI clients. Install and authenticate
the agent CLIs you want to use. Runner itself does not require Node.

**Use trusted projects.** A delegated agent can run commands and modify files
without further approval. Prompts and logs can contain private data.
If upgrading from the original Node bridge, finish or stop its services
first. This version starts with a separate run history.

For a published version, download the appropriate installer from
[GitHub Releases](https://github.com/gignit/runner-mcp/releases), review it,
and run `sh install.sh` on macOS or Linux, or `.\install.ps1` in Windows
PowerShell. The installer downloads the matching archive and checks its
SHA-256 digest. Source builds also need Go 1.25+ and, on Unix, Make and Bash.

From a source checkout on macOS or Linux, run

```sh
make check
make install
```

On Windows, use `.\build.ps1 -Install`. Commands default to PowerShell. Agent sessions require Git Bash.
See the [Windows guide](docs/GUIDE-WINDOWS.md) for shell and process behavior.

### Upgrading an existing Runner

The default [INSTALL_PREFIX](INSTALL_PREFIX) is `runner`. Run the same
install command as for a fresh install. Leave the existing installation
in place. Make sure the agent CLIs are on PATH so the installer can
update their user registrations from `mcp/dist/index.js` to
`core/server.py`. Restart each client after installing.

The installer retains the original Node installation and its index in a
sibling directory named `runner-mcp.previous.*`. It prints the exact path.
Existing project logs stay in `.runner/`. The new server uses its own
index and only manages runs created with the new format. An optional
`runner2` comparison installation, its settings and its `.runner2/`
history stay separate.

### Standard installation

The installer places Runner in `$XDG_DATA_HOME/runner-mcp` (default
`~/.local/share/runner-mcp`) and the CLIs in `~/.local/bin`. It checks PATH
before registering with OpenCode, Claude Code, Codex, GitHub Copilot and
Grok. OpenCode 2 uses `mcp.servers` and earlier versions use `mcp`.
The installer also checks for existing VS Code, Insiders and Cursor profiles.
VS Code uses the profile's `User/mcp.json` under `servers`. Cursor uses
`~/.cursor/mcp.json` under `mcpServers`.
These are MCP clients. The delegation backends are listed below.
Set `RUNNER_MCP_NO_REGISTER=1` to skip registration.
If a client registration fails, the installer still finishes installing or
removing the CLIs and returns a nonzero exit code. Fix the reported client
and rerun the install, or remove its leftover entry after uninstalling.

Restart your MCP client. Ask it to call `runner_start` with `cmd: "echo hello"`,
then open `runner-cli` in that project. If a CLI is missing, check PATH and
run `make doctor` in the checkout. To check the installed build on Unix, run

```sh
python3 "${XDG_DATA_HOME:-$HOME/.local/share}/runner-mcp/core/runner_core.py" diagnostics
```

Rerun the installer if you remove the recorded interpreter. Preview removal
with `sh install.sh --uninstall` or `.\install.ps1 -Uninstall`. Add `--yes`
or `-Yes` respectively to remove the managed install. Logs and state remain.

### Optional side-by-side install

For a separate development install, change `INSTALL_PREFIX` before running
`make install` or `build.ps1 -Install`. Standalone installers accept
`RUNNER_MCP_PREFIX` on Unix or `-Prefix` on Windows. Use a lowercase letter
followed by up to 19 lowercase letters or digits. For example, `runner2`
gives you `runner2_start`, `runner2_research_and_code_assistant_agent`,
`runner2-cli`, `runner2log`, `runner2://guide` and `.runner2/`.
Use `runner2_helpers` for paths. Changing the prefix does not move jobs.

To remove only that install, preview with
`RUNNER_MCP_PREFIX=runner2 sh install.sh --uninstall` and add `--yes`
to confirm. On Windows use `.\install.ps1 -Prefix runner2 -Uninstall`
and add `-Yes`.

## Packaging a release

`make package` checks the checkout and builds macOS, Linux and Windows
archives for AMD64 and ARM64, checksums and both installers in `dist/`.
It publishes nothing. For maintainers, `make release` publishes the committed
snapshot. Push the intended commit first. A dirty checkout, a tag pointing
to a different commit or an existing release stops publication.

## Settings and SSH hosts

Runner uses `~/.config/runner-mcp/config.json`. On Windows, `~` is the user
profile. `XDG_CONFIG_HOME` replaces `~/.config` and `RUNNER_MCP_CONFIG`
overrides the entire path. Edits apply on the next request. The file
is optional. The installer leaves your settings alone.

```json
{
  "blockingWaitSec": 540,
  "agents": {
    "default": "opencode",
    "executables": {},
    "stallSec": 300
  },
  "mcp": {
    "previewChars": 64000,
    "grepLimit": 200
  },
  "remoteHosts": {
    "enabled": false,
    "connectTimeoutSec": 10,
    "allowedHosts": ["winbox", "buildbox"],
    "hosts": {
      "winbox": {"shell": "powershell"},
      "buildbox": {"shell": "bash", "allowedCommands": ["^make check$"]}
    }
  }
}
```

### Runtime preferences

| Key | Default | Effect |
|---|---|---|
| `blockingWaitSec` | 540 | Wait 1–540 seconds per blocking start, status, readiness check or agent call. A shorter wait helps clients with shorter timeouts. The job keeps running. |
| `agents.default` | `opencode` | Select the backend for a new conversation when `agent` is omitted. Continuation and adoption retain the original backend. |
| `agents.executables` | `{}` | Map a local backend name to an executable name on PATH or an absolute path. Paths can contain spaces. |
| `agents.stallSec` | 300 | Flag an active turn in the list after 1–86,400 seconds of silence on both streams. This never stops it. |
| `mcp.previewChars` | 64,000 | Share 32,000–64,000 characters across the log text and search excerpts in an MCP reply. Files, local CLI output, TUI output and final agent replies are unchanged. |
| `mcp.grepLimit` | 200 | Return 1–200 matches by default. Explicit `limit` on grep and `grepLimit` on status or section take precedence. |

Use integer values for limits. For example, set `agents.executables` to
`{"codex":"~/.local/bin/codex"}`. Each backend checks
`RUNNER_MCP_<BACKEND>_BIN` first (for example `RUNNER_MCP_CODEX_BIN`),
then its configured executable, then its usual discovery paths. Supply
one executable without flags. An invalid override fails before steering
an active turn. Local paths apply to dispatch and model discovery.
SSH launches use the backend installed on the destination. Installer
registration still detects CLIs independently on PATH.

Run `make doctor` for source checkout diagnostics.
Check `configPath`, `configErrors`, `defaultAgent` and `agents`.
During an invalid edit, inspection and polling can use built-in defaults.
SSH authorization still requires valid configuration.

### Shell and host selection

Local commands use `RUNNER_SHELL`, then `shell`, then platform defaults.
Omit `shell` for Bash on macOS/Linux or PowerShell on Windows. Agent
pipelines always use Bash locally. The sanity filter checks user commands
against the selected shell. A bypass only skips that check.

To opt in, configure a working noninteractive alias in `~/.ssh/config`
and set `remoteHosts.enabled` to `true`. Runner uses OpenSSH in batch
mode. Authentication, host keys and network access stay with SSH.
Omitting `allowedHosts` permits any plain alias. An empty list permits
none. Optional `allowedCommands` entries are regular expressions matched
against the command or backend invocation. Anchor them to match the
whole command. These are workflow checks. A permitted agent or script
can run other commands under your SSH account.

For example, pass this to `runner_start`.

```json
{"remoteHost":"winbox","cwd":"D:/src/app","cmd":"Get-Location"}
```

Runner selects the host, switches to the requested directory there,
then runs the command. Omitting the directory uses the login directory.
A failed directory change stops execution. Configure `bash` on POSIX
hosts. Windows hosts support `cmd` (the remote default), `powershell`
and `pwsh`. The Windows wrapper requires PowerShell even for cmd.
The CLI flag is `--remote-host`. The TUI Start form has SSH host and
directory fields.

Logs and the run ID belong to the local project. Resolve paths in output
against `remote.cwd` on `remote.alias`. This differs from `remoteSession`,
which marks another project on this computer. Use the usual status,
search, wait, kill and restart operations by ID. Restart inherits the
SSH host and directory. Stop and restart require access to the host.
Keep the host enabled until jobs are stopped. If an SSH connection fails,
check the service on the host before starting another copy. A disconnected
MCP client leaves the supervisor running, but a network outage can break SSH.

Every registered agent can run on an SSH host without Runner installed
there. Install and authenticate the backend there. Send `remoteHost` and
`cwd` on the first ask, then use the Runner ID for polling and follow-ups.
A new ask interrupts an active turn. The backend session stays on the
same host and in its original directory. Model discovery and adoption
of existing native sessions are local.

## Design and storage

Python owns command execution, supervision, log adapters, storage, agent
integration, registration and the stdio server. The MCP catalog derives its
inputs from the CLI command definitions in `core/cli.py`. Each request
runs in an isolated worker. A detached supervisor owns each command so
clients can reconnect. Go remains confined to the Bubble Tea interface,
which calls the same Python commands. This keeps process and session policy
in one place while preserving the existing terminal controls.

The execution project's Git root holds each run under `.runner/<runId>/`.
Runner writes both streams to `stdout.log` and `stderr.log` without a
line or byte limit. Preview limits apply only to what clients display.
Nested directories share that root. When A launches a command or agent in
B, A stores only `reference.json`. Both projects can follow and control the
same ID. A's TUI marks it with ↗ and shows the execution directory. B sees a
local run and none of A's other work. When `remoteSession` is true, resolve
output paths against `cwd` and find the logs at `runRoot`. Event cursors are
independent per project and reader label.

A conversation keeps one transcript. On continuation a known backend session
directory takes precedence, followed by an explicit `cwd`, then the saved
directory. Restarting a command reuses its original execution directory.
**Purge scope matters.** Bulk purge in A deletes eligible local runs and
removes references to eligible runs in B. It leaves B's logs in place.
Purging the completed run by ID from either project, or bulk purging it in
B, removes the run and its reference. Active runs stay. Unavailable
references remain visible until the project returns or you purge that ID
without filters, which removes just the unavailable reference.

Names are labels. Runner preserves a supplied name and derives omitted
names from the command or agent. Multiple runs can share the same name.
The TUI displays the last four ID characters beside duplicate names as
a visual hint. Use the full run ID for actions. A restart or follow-up
retains both the name and ID. Restart clears command logs and event
cursors. Start a new run with the same label to keep each result. `runner_list` sorts by `startedAt`, newest
first. This is the current start time in Unix seconds. For a restarted
command or continued conversation, the ID still dates from first creation.
Inspect the command, prompt or output if multiple starts share a second.

Runner tries to add `.runner` to Git's local exclude file, including for
linked worktrees. Check `git status` before committing, especially if Git
or its exclude file was unavailable when the run started.

Outside Git, all existing directories share one history under
`$XDG_STATE_HOME/runner-mcp/runs`. A bulk purge there applies to **all**
non-Git runs that match the filters. Use a run ID for a single job.
List and purge reject a missing directory or a file passed as `cwd`.
The SQLite lookup index lives alongside that directory. The default state
home is `~/.local/state`. Version 1 requires its own run metadata and
does not import earlier runs. Stop older services before upgrading.
Installers retain unmarked installations in a sibling directory. From 1.0.5,
the installer marks its program files and removes the replaced payload after
a successful swap. Existing backups are left alone.

## Extending Runner

See [Adding a Runner agent](docs/AGENT-BACKENDS.md) for the module
contract, provider comparison, event semantics and integration tests.
Register a backend in `lib/agents/registry.json`. Runner loads it from
`lib/agents/<name>.py`. Each backend owns CLI invocation, session identity,
models and event interpretation. The dispatcher, MCP schema and TUI
use the shared contract. Client registration lives in `core/register.py`.

To verify an installed payload, choose a comma-separated list of authenticated
backends. This opt-in test sends two real prompts per backend, restarts
the MCP server between turns and checks recall. It uses each CLI's normal
model selection. It may incur usage charges and create native sessions.

```sh
RUNNER_LIVE_AGENTS=codex,copilot RUNNER_TEST_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/runner-mcp" \
  python3 tests/test_mcp.py StdioTests.test_live_agents -v
```

## TUI interface (`runner-cli`)

Run the TUI from your project to watch input, stdout and stderr. Viewing
logs does not consume status events. The Status action uses its own
`runner-cli` cursor.

```sh
runner-cli
```

- **Job list** with per-run state (running / exited), result, and age.
- **Input / Stdout / Stderr panels** show the command or prompt and the
  live tail of each log (up to 2 MiB per stream).
- **Actions** on the selected run: `grep`, `status`, `wait-for`, `start`,
  `restart`, `kill`, `purge` just like the agent can do.
- **Keys:** `1` / `2` / `3` toggle the stdout / stderr / input panels,
  `Tab` cycles actions, `a` toggles auto-selection, `Enter` opens the
  selected action, mouse clicks select. During Status and Wait-for,
  `Esc` stops the wait and leaves the job alone. Kill explicitly stops the selected job.

<p align="center">
  <img src="docs/assets/1-runner-cli-failed-job-overview.webp" width="900" alt="runner-cli TUI showing the run list with a selected failed job and its captured stdout/stderr panels"><br>
  <em>The run list with a failed job selected, stdout/stderr captured.</em>
</p>

<p align="center">
  <img src="docs/assets/2-runner-cli-failed-job-panels.webp" width="900" alt="runner-cli TUI showing the Input, Stdout, and Stderr panels side by side for a failed run"><br>
  <em>Input, Stdout, and Stderr panels side by side -- full captured output, no log-grepping.</em>
</p>

<p align="center">
  <img src="docs/assets/3-runner-cli-successful-job.webp" width="900" alt="runner-cli TUI showing a successful run with its full passing test output captured"><br>
  <em>A successful run with its complete output captured and replayable.</em>
</p>

## Agent workflows

The [agent guide](docs/GUIDE.md) is also available through `runner_guide`
and the MCP resource `runner://guide`. The examples below use MCP tool
names and arguments. A blocking call waits up to `blockingWaitSec` (default 540 seconds). Clients may
end their own waits earlier. Use `blocking: false` for long jobs if your
client has a shorter timeout. If you lose a call before receiving its ID,
check `runner_list { limit: 20 }` before retrying. Include completed runs,
widen the search as needed and check the intended ID with `runner_status`.

### 1. Client / server dev loop (background services)

Start the frontend and backend as detached services, wait for each to
signal ready, then restart on change:

```
runner_start { cmd: "npm run dev", name: "fe", blocking: false, cwd: "client" }
-> { runId, pid, ... }                                    (returns immediately)
runner_wait_for { runId, pattern: "ready in" }
-> { outcome: "matched", endpoints: ["http://localhost:5801/"] }

runner_start { cmd: "go run ./server", name: "api", blocking: false }
runner_wait_for { runId, pattern: "listening" }

runner_restart { runId }        # refresh after a code change
runner_kill    { runId }        # stop
```

**Two rules that matter:**
- **Never `runner_start` the same service twice** -- `runner_restart`
  refreshes it under the same `runId`. Lost the id? `runner_list { state:
  "running", name: "fe" }`.
- **`runner_status` is the only source of truth.** A `runner_wait_for`
  `matched`/`timeout`/aborted result says nothing authoritative about the
  run -- the process is detached and is never killed by a wait. `matched`
  just means the pattern appeared. For real `state`/`result`/`exitCode`,
  call `runner_status { runId }`.

### 2. One-shot builds, tests, installs (default)

```
runner_start { cmd: "go test ./...", cwd: "/path/to/project" }
runner_start { cmd: "pytest", cwd: "/path/to/project" }
runner_start { cmd: "npm run build" }
```

When `stillRunning` is true, poll `runner_status` with the same ID. Check
`terminal`, `result` and `exitCode`. For a completed plain command, each
nonempty stream (`stdout` and `stderr`) shows up to 400 numbered lines.
Longer streams show the first 80 and last 80 with a gap marker.

MCP previews share **up to 64,000 characters of log text** per reply across
both streams, runnerlog messages, test names, assertion details and
embedded grep. This includes line numbers, section failure reasons,
section tails, agent diagnostic text, tool summaries and stderr returned
when a readiness wait ends on exit. Agent views show the five most recent
backend diagnostics and count earlier ones in `backendErrorsOmitted`.
When `outputTruncated` is true, long lines
show both ends with an omission marker. Short lines keep their space.
Metadata, metric fields, test counts, section links and `finalReply.text` are
separate from this budget.

`runner_grep` searches complete lines and shows the area around the
first match on each long line. When `truncated` is true, matches or
context may be shortened or omitted. `totalMatches` counts all matching
lines. `runner_wait_for` marks a shortened match with `match.truncated`.
The full streams remain in `stdout.log` and `stderr.log` under `runRoot`.
Local CLI and TUI views keep their existing display rules.

For structured events, `runner_status` keeps a cursor per project and
reader. Supply a stable `agent` label for independent readers. If
`delta.truncatedEvents` appears, pass `delta.cursor` as `since` to fetch
later lines. Use `since: 0` to replay from the start. Events on the same
line share a cursor. Use `runner_section` to inspect that section.

**Go and pytest** return a compact `testSummary` in place of raw stdout.
Here is an abbreviated failure response.

```json
{
  "testSummary": {
    "framework": "go-test",
    "status": "failed",
    "packages": {
      "run": 5,
      "passed": 4,
      "failed": 1
    },
    "tests": {
      "passed": 89,
      "failed": 1,
      "skipped": 0,
      "perTestCountsAvailable": true
    },
    "failures": [
      {
        "package": "example/pkg/store",
        "test": "TestEtag",
        "detail": [
          "store_test.go:42: want 200, got 500"
        ],
        "logRef": {
          "section": "example/pkg/store",
          "fromLine": 40,
          "toLine": 55
        }
      }
    ],
    "nextCalls": [
      {
        "tool": "runner_section",
        "args": {
          "runId": "...",
          "name": "example/pkg/store"
        }
      }
    ]
  }
}
```

Check `tests.perTestCountsAvailable` before interpreting the counts.
Ordinary Go output names failures and shows their assertions, but omits
passing tests. Runner reports package totals and sets
`perTestCountsAvailable: false` in that case.
Run `go test -v` or `pytest -v` for per-test results. Quiet pytest
output can name just the failed files. Suite totals come from its final
result line when available. Use the supplied `nextCalls` to inspect a
failure, or `verbose: true` for the detailed event stream.

### 3. Instrumented scripts (optional)

Call `runner_helpers` for the installed paths and Bash, Python, CLI and
Windows PowerShell examples. Emit events and metrics inside the section
they describe. Pass the complete message or section name as one argument,
including any literal `=` characters. Extra fields follow as `key=value`.

```bash
source "${XDG_DATA_HOME:-$HOME/.local/share}/runner-mcp/lib/runnerlog.sh"
runnerlog_section_start build
if go build ./...; then
  runnerlog_event "stage=build complete"
  runnerlog_section_end build ok exit=0
else
  rc=$?
  runnerlog_section_end build failed exit=$rc
  exit "$rc"
fi
```

Helpers write one line per event with the reserved `::run:: ` prefix.
A malformed marker appears as a `malformed` event. Inspect its raw text
with `runner_status` using `verbose: true` and `since: 0`. A fatal marker,
failed section or unfinished section can make `result` failed even if the
shell exits zero. The CLI and Python `fail` helpers exit with code 1.
The sourced Bash function `runnerlog_fail` exits the calling script.

### 4. Agent collaboration (multi-turn)

Delegate a self-contained task to a peer agent and hold a real
conversation across turns using the same run ID.

```
# Start a conversation (returns a runId for the sub-agent run):
research_and_code_assistant_agent { ask: "Audit src/auth for missing input validation and report findings." }
-> { runId, ... }

# Continue the SAME conversation -- the sub-agent still remembers turn 1:
research_and_code_assistant_agent { runId, ask: "Now fix the two highest-severity issues you found and run the tests." }

# Fire-and-forget while you do other work, then poll for the reply:
research_and_code_assistant_agent { ask: "...", blocking: false } -> { runId, stillRunning: true }
research_and_code_assistant_agent { runId }   # poll: returns the reply when ready
research_and_code_assistant_agent { runId, blocking: false }   # check progress without waiting

# Choose a backend or omit agent to use agents.default
research_and_code_assistant_agent { ask: "...", agent: "claude" }
research_and_code_assistant_agent { ask: "...", agent: "codex" }
research_and_code_assistant_agent { ask: "...", agent: "copilot" }
```

A new ask redirects the active turn immediately. If the provider has not yet issued a session ID,
`agent.contextReset` signals a fresh provider conversation under the existing Runner ID.

By default the sub-agent works in the same project, so
it can read, edit, build, and test alongside you.

**Sub-agent framing.** The first turn of every conversation (fresh or
adopted) reaches the backend prefixed with a short note telling it that it
is a sub-agent, that another agent is coordinating and will read its
reply, and that it should handle the message directly rather than
delegating to further sub-agents. The note is advisory and yields to the
message: ask it to coordinate its own sub-agents and it will. `prompt.md`
in the run dir keeps your exact `ask`; the framed first-turn text is in
`prompt.backend.md`.

**What comes back.** A finished call returns `finalReply.text` -- the
sub-agent's complete reply for that turn (not a transcript dump) -- plus
an `agent` block (`runtime`, `turn` count, tokens, `lastReason`) and a
`transcriptHint` pointing at the full log for drill-down. If the turn is
still running you get `stillRunning`; poll with `runId` alone to collect
the reply. `runner_list` surfaces each conversation's `agent` block and
flags a wedged turn as `stalled: true`.

For a sub-agent run, `terminal: true` means the turn's outcome is final
(`agent.turnState`: `complete`, `interrupted`, or `failed`) and `result`
follows the turn. `state` and `exitCode` describe the backend process,
which can still be shutting down when the reply arrives
(`agent.processAlive`; `processLingering` in `runner_list`). Read
`terminal` to decide whether to poll. `durationSec` follows the process.
For a complete or interrupted turn, `agent.turnDurationSec` estimates
elapsed time from launch through the last provider log write, bounded
by the process duration. Reading old results does not restart the clock.

**Backends.** Choose `"opencode"` (built-in default), `"claude"`, `"codex"`,
`"copilot"` or `"grok"` with `agent` on the first turn. Later turns stay
on that backend.
Each must be installed and authenticated. Model overrides use each
backend's own naming (`provider/model` for opencode, an alias/id for
claude, a slug for codex, a model ID or `auto` for Copilot, or an ID from `grok models`).
Use `{"agent":"claude","listModels":true}` to discover choices for one
backend. For example, when the operator requests Haiku, send
`{"agent":"claude","model":"haiku","ask":"Review the test plan."}`.
Follow up with `runId` and `ask` to keep that choice. Include a different
`model` with the next ask to switch within the same conversation. With no
override, the CLI controls its default. Replies, status and list report
the selected override in `agent.model`. Aliases and `auto` may resolve to
different underlying models.

Copilot queries the signed-in CLI's chat model catalog. If only `auto`
appears, check `/model` in Copilot. Some accounts only allow automatic
selection and some CLI versions lack catalog discovery. An unavailable
named model can fail at the provider.

Claude runs
unattended with `--dangerously-skip-permissions` and can discover the
MCP servers configured for the CLI. Codex runs with `--dangerously-bypass-approvals-and-sandbox`. Copilot runs
with `--allow-all-tools`. Grok runs with `--always-approve` and needs a CLI
with verbatim stdin and `streaming-messages-json` support. Use `grok login`
to authenticate. The integration targets Copilot CLI 1.0.129 and Grok Build 1.0.116.
Sessions started outside runner can be adopted -- opencode `ses_...` ids
and Claude/Codex/Copilot/Grok UUIDs, including from another project (resumed in their
original cwd).

Sub-agents run unattended with the same file access as you, so **only use
these backends in workspaces you trust.**

---

## Tools

| Tool | Purpose |
|------|---------|
| `runner_guide` | Read the short agent guide. Also available as `runner://guide`. |
| `runner_helpers` | Get installed helper paths and script examples. |
| `runner_start` | Start a command in an existing `cwd`. Defaults to blocking. Set `blocking: false` for services. |
| `runner_restart` | Relaunch a command with its saved ID, name and directory. Replaces the logs. |
| `runner_wait_for` | Wait for a log pattern, exit or timeout. Check status to confirm readiness. |
| `runner_status` | Read lifecycle state, event updates, output or test results. Defaults to the run's blocking mode. Use `wait: false` for a snapshot. |
| `runner_section` | Inspect a section or test package, including events, metrics and the last 10 lines. `occurrence` starts at 1. Embedded `grep` searches the run. |
| `runner_grep` | Search logs by regex with `A` lines of following context and `B` preceding. Agent searches default to the current turn. |
| `runner_list` | List runs by start time, with health and the last stdout line when available. Filter by `name` or `state`. |
| `runner_kill` | Stop the selected process group or Windows process tree. |
| `runner_purge` | Remove completed history. Filter by `result` or `olderThan` in seconds. Bulk removal keeps remote logs. Explicit IDs delete the completed run itself. |
| `research_and_code_assistant_agent` | Start with `ask`, poll with `runId` alone, redirect or continue with both. Use `listModels: true` for backend options. |

---

### Output adapters

Runner checks the first 60 stdout lines for explicit markers before
selecting a Go or pytest adapter. Use `parser: "pytest"` for quiet suites
with a late summary, `"go-test"` to force Go or `"none"` to disable
automatic adapters. Explicit markers still work. Check `parserUsed` in
the response. Agent transcripts are separate from command events.

### Command sanity filter

Give `runner_start` a single command and set `cwd` separately. For example,
run `pytest -q` with `cwd: "backend"` and use `runner_grep` to search the
captured output. A pipeline such as `pytest -q | tail` can return the exit
code of `tail` and discard the evidence needed to diagnose a failure.

The filter checks common pipes, redirects, command chains, substitutions,
background jobs and inline interpreter flags before launch. A rejection
returns `executed: false`, the violations and a `scriptsDir` for temporary
work in the execution project. Runner allocates no job and never rewrites
the command. Use `blocking: false` to run a service.

Keep reusable work in project tooling. Prefer small functions, CLI options
and meaningful exit codes. Use `runner_helpers` for progress reporting.
Runner checks the invocation only. It leaves script contents and quoted
remote shell commands alone.

The [rules](core/sanity.py) use the resolved shell's basename. For example,
`bash`, `/usr/bin/bash` and `C:\Program Files\Git\bin\bash.exe` select
the same family. PowerShell and cmd have their own quoting and operator
rules. Unknown shells pass through. This is a heuristic for command quality.

`bypassSanityFilter` defaults to `false`. Set it to `true` only for deliberate
shell composition. The core CLI accepts `--bypass-sanity-filter` and the
TUI start form has **Bypass sanity filter**. Bypassing skips the check,
executes the supplied string unchanged and records the choice in metadata.

### `.runner/scripts/` -- the home for multi-step runner scripts

Use a script when commands need to share shell state. From the project
root, create `.runner/scripts/` and write your script there. Call
`runner_helpers` for example scripts and installed paths. For a nested
working directory, give Bash the absolute script path.

```
runner_start { cmd: "bash .runner/scripts/task.sh" }
```

### Endpoint detection

After every run completes (or whenever `runner_status` / `runner_list`
runs), the first ~200 lines of stdout+stderr are scanned for service-up
patterns -- vite "Local: http://...", go "listening on :PORT" / `addr:
":PORT"`, express "Server running on port N", uvicorn "Uvicorn running
on http://...", rails "Listening on http://...". Detected URLs/ports
are surfaced in `endpoints` so the agent never has to grep "what port
is this on?". If the detected endpoints exceed 2,048 characters for a run,
MCP returns distinct service origins and ports that fit, with
`endpointsTruncated: true`. Search the logs for full paths and queries.

### Warning detection

Runner scans the last MiB of each stream for completed commands. It
skips agent transcripts and failures already detailed by an adapter.
Patterns include `ERROR` / `FAIL` / `panic:` / `fatal` / `Traceback ` /
`connection refused` patterns. If any match, the response can include a warning like this.

```json
{
  "warnings": {
    "count": 6,
    "sample": [
      {
        "stream": "stdout",
        "lineNo": 91,
        "line": "ERROR: ..."
      }
    ],
    "hint": "Output contains ERROR / FAIL / panic / fatal lines even though exit code may be 0..."
  }
}
```

This catches the common case where a script (e.g. `make reinstall`
with optional seeding) reports `exitCode: 0` while individual steps
logged real errors.

---

## License

[GNU AGPLv3](LICENSE).
