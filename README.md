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

On Windows, use `.\build.ps1 -Install`. Git Bash is recommended.
See the [Windows guide](docs/GUIDE-WINDOWS.md) for shell and process behavior.

The installer places Runner in `$XDG_DATA_HOME/runner-mcp` (default
`~/.local/share/runner-mcp`) and the CLIs in `~/.local/bin`. It checks PATH
before registering with OpenCode, Claude Code, Codex, GitHub Copilot and
Grok. It also checks for existing VS Code, Insiders and Cursor profiles.
These are MCP clients. The four delegation backends are listed below.
Set `RUNNER_MCP_NO_REGISTER=1` to skip registration.

Restart your MCP client. Ask it to call `runner_start` with `cmd: "echo hello"`,
then open `runner-cli` in that project. If a CLI is missing, check PATH and
run `make doctor` in the checkout. To check the installed build on Unix, run

```sh
python3 "${XDG_DATA_HOME:-$HOME/.local/share}/runner-mcp/core/runner_core.py" diagnostics
```

Rerun the installer if you remove the recorded interpreter. Preview removal
with `sh install.sh --uninstall` or `.\install.ps1 -Uninstall`. Add `--yes`
or `-Yes` respectively to remove the managed install. Logs and state remain.

## Packaging a release

`make package` checks the checkout and builds macOS, Linux and Windows
archives for AMD64 and ARM64, checksums and both installers in `dist/`.
It publishes nothing. For maintainers, `make release` publishes the committed
snapshot. Push the intended commit first. A dirty checkout, a tag pointing
to a different commit or an existing release stops publication.

## Design and storage

Python owns command execution, supervision, log adapters, storage, agent
integration, registration and the stdio server. The MCP catalog derives its
inputs from the CLI command definitions in `core/cli.py`. Each request
runs in an isolated worker. A detached supervisor owns each command so
clients can reconnect. Go remains confined to the Bubble Tea interface,
which calls the same Python commands. This keeps process and session policy
in one place while preserving the existing terminal controls.

The execution project's Git root holds each run under `.runner/<runId>/`.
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
retains both the name and ID. `runner_list` sorts by `startedAt`, newest
first. This is the current start time in Unix seconds. For a restarted
command or continued conversation, the ID still dates from first creation.
Inspect the command, prompt or output if multiple starts share a second.

Runner tries to add `.runner` to Git's local exclude file, including for
linked worktrees. Check `git status` before committing, especially if Git
or its exclude file was unavailable when the run started.

Outside Git, runs live under `$XDG_STATE_HOME/runner-mcp/runs`.
The SQLite lookup index lives alongside that directory. The default state
home is `~/.local/state`. Version 1 requires its own run metadata and
does not import earlier runs. Stop older services before upgrading.
Installers retain unmarked installations in a sibling directory. From 1.0.5,
the installer marks its program files and removes the replaced payload after
a successful swap. Existing backups are left alone.

## Extending Runner

Add a backend module under `lib/agents/`, implement the contract in
`lib/agents/__init__.py` and register the name in `registry.json`.
The backend owns native session matching, how to launch and resume, and
how to interpret turn events. Add a fixture for both turns in
`tests/test_mcp.py`. Client registration is a separate concern in
`core/register.py`.

To verify a local installation with two authenticated Copilot prompts, run

```sh
RUNNER_LIVE_COPILOT=1 RUNNER_TEST_ROOT="$HOME/.local/share/runner-mcp" python3 tests/test_mcp.py -v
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
names and arguments.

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

`blocking: true` (default) holds the response until the run is terminal;
if it's still running when the wait window elapses, you get
`stillRunning: true` and just call `runner_status { runId }` until
`terminal: true`. Check `result` and `exitCode`. Short output is in `stdout`.
Long output uses `stdoutHead` and `stdoutTail`. Warnings and endpoints appear
when detected.

**`go test` and `pytest` are auto-parsed** into a normalized,
failure-first `testSummary` (same shape for both; only `framework`
differs). Green collapses to counts; red inlines each failing test's
assertion detail with a `logRef` and ready-to-run `runner_section`
`nextCalls`:

```json
"testSummary": {
  "framework": "go-test",
  "status": "failed",
  "packages": { "run": 5, "passed": 4, "failed": 1 },
  "tests": { "passed": 89, "failed": 1, "skipped": 0 },
  "failures": [
    { "package": "example/pkg/store", "test": "TestEtag",
      "detail": ["store_test.go:42: want 200, got 500"],
      "logRef": { "section": "example/pkg/store", "fromLine": 40, "toLine": 55 } }
  ],
  "nextCalls": [
    { "tool": "runner_section",
      "args": { "runId": "...", "name": "example/pkg/store" } }
  ]
}
```

The raw per-package stream is suppressed for adapter runs (a 200-test run
returns a handful of events, not 200); `verbose: true` or `runner_section`
restores it. Field set evolves -- the tool descriptions and `runner_guide`
are the source of truth.

### 3. Instrumented scripts (optional)

If you write a script yourself, you can emit explicit
`section_start` / `section_end` / `metric` / `event` / `fail` markers
through the `runnerlog` helpers (bash sourceable, python module + CLI
shim) -- giving the runner explicit structure rather than relying on
output adapters.

```bash
source "${XDG_DATA_HOME:-$HOME/.local/share}/runner-mcp/lib/runnerlog.sh"
runnerlog_section_start build
if go build ./...; then
  runnerlog_section_end build ok exit=0
else
  rc=$?
  runnerlog_section_end build failed exit=$rc
  exit "$rc"
fi
```

You **never** write `::run::` protocol lines by hand. Always go
through a helper.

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

# Choose the backend with `agent` (default: opencode):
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
`terminal`, not `state`, to decide whether to poll.

**Backends.** `agent: "opencode"` (default), `"claude"`, `"codex"`, or `"copilot"`,
chosen when the conversation starts; later turns stay on that backend.
Each must be installed and authenticated. Model overrides use each
backend's own naming (`provider/model` for opencode, an alias/id for
claude, a slug for codex, a model ID or `auto` for Copilot).
`listModels: true` reports catalog coverage. For Copilot it lists `auto`,
and the CLI's `/model` command shows your account's choices. Claude runs
unattended with `--dangerously-skip-permissions` and can discover the
MCP servers configured for the CLI. Codex runs with `--dangerously-bypass-approvals-and-sandbox`. Copilot runs
with `--allow-all-tools` and resumes the saved session by UUID.
Sessions started outside runner can be adopted -- opencode `ses_...` ids
and Claude/Codex/Copilot UUIDs, including from another project (resumed in their
original cwd).

Sub-agents run unattended with the same file access as you, so **only use
these backends in workspaces you trust.**

---

## Tools

| Tool | Purpose |
|------|---------|
| `runner_guide` | Optional deeper reference. Each other tool's description is self-sufficient; reach for the guide when a response field needs context (e.g. unfamiliar `testSummary`, `suppressedTestEvents`, `warnings`, `stillRunning`). |
| `runner_helpers` | Paths to the bash/python/CLI helpers + ready-to-paste snippets. Use when WRITING an instrumented script. |
| `runner_start` | Spawn a command (runs it exactly, never rewritten). `blocking: true` (default) holds until terminal, else returns `stillRunning: true`. `blocking: false` for services. Gates filter pipes + multi-step chains: names the operator and returns the exact per-step split (or the script workflow); `noScrub: true` bypasses. Auto-detects known output formats. |
| `runner_restart` | Kill + respawn under the SAME runId. Use this for services -- never `runner_start` twice. |
| `runner_wait_for` | Block until a regex matches in stdout/stderr (or the run exits, or the wait window elapses). Use after a non-blocking start to wait for the service ready signal. Returns `matched` / `exited` / `timeout` -- **none of which is authoritative about the run** (see below); poll `runner_status` for the real state. |
| `runner_status` | Delta-aware status. **Auto-waits for blocking-mode runs** so the agent's protocol is just "call until terminal:true". Returns immediately for services. Surfaces `testSummary`, `endpoints`, `restartCount`, `warnings`, `stdoutTail`. Optional embedded grep. |
| `runner_section` | Drill into one section's structured detail. For go-test runs each section is a package; passing tests are filtered by default (verbose:true to see all). |
| `runner_grep` | Regex search over `stdout.log` + `stderr.log` with line numbers and `-A`/`-B` context. |
| `runner_list` | Scoreboard for the current project. Each entry: `state`, `lastLine`, `lastLineAgeSec`, `restartCount`, `stderrCount`, `endpoints`. Filters: `state`, `name` (regex/substring). |
| `runner_kill` | SIGKILL the run's process group (on Windows: terminate the run's Job Object, i.e. the whole process tree). |
| `runner_purge` | Remove run directories with a structured report. Bulk removes completed local runs and eligible remote references. `result: "success"`/`"failed"` filters by outcome. `olderThan: N` filters by age. `runId` removes one completed run and its reference. Active runs are never purged and are reported in `kept.active`. |
| `research_and_code_assistant_agent` | Delegate to a peer agent and hold a multi-turn conversation. `ask` (new conversation) -> `runId`; pass `runId` + `ask` to continue the same conversation; pass `runId` alone to poll for the reply. `blocking: false` to dispatch in the background. Use `cwd` to delegate in another project. `agent: "opencode"` (default), `"claude"`, `"codex"`, or `"copilot"` picks the backend. |

---

### Output adapters

When stdout has no `::run::` markers in the first ~60 lines, registered
output adapters get a chance to recognize the format. **`go-test` and
`pytest` adapters ship today**, both producing the same normalized
`testSummary`; the architecture is open for more (`jest`, `cargo test`,
etc.). An adapter sniffs early lines, then synthesizes
`section_start` / `event` / `metric` / `section_end` events for the
rest of the system to consume. `runner_status.parserUsed`
tells the agent which adapter (if any) built the structure.

### Command gating (safety + correct usage)

`runner_start` **runs your command exactly or not at all -- it never
rewrites it.** Before spawning, it inspects the cmd (without modifying it)
and gates two patterns, returning an instructional message instead of
executing:

1. **Filter/pager pipes** (`| grep`, `| tail`, `| head`, ...) -- redundant
   (the runner already captures everything; use `runner_grep` /
   `runner_section` / `stdoutTail`) and they hide output from the adapters.
2. **Multi-step chains** (`&&` / `||` / `;`) -- the gate names the operator
   and returns the exact per-step split or the `.runner/scripts/` workflow.

Why gate instead of silently rewriting? Executing a rewritten command is
unsafe -- a mis-parse could turn a benign command into a destructive one
you never wrote. The runner refuses to alter a command; `noScrub: true`
bypasses the gate and runs the exact string verbatim (e.g. a `cd x &&
./run` that must share shell state).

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
is this on?".

### Warning detection

After every terminal run, stdout+stderr are scanned (last 1 MB each,
bounded) for `ERROR` / `FAIL` / `panic:` / `fatal` / `Traceback ` /
`connection refused` patterns. If any match, the response includes:

```json
"warnings": {
  "count": 6,
  "sample": [{ "stream": "stdout", "lineNo": 91, "line": "ERROR: ..." }],
  "hint": "Output contains ERROR / FAIL / panic / fatal lines even though exit code may be 0..."
}
```

This catches the common case where a script (e.g. `make reinstall`
with optional seeding) reports `exitCode: 0` while individual steps
logged real errors.

---

## License

[GNU AGPLv3](LICENSE).
