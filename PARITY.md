# Runner feature comparison and review history

## 1.0.2 baseline

The baseline is the original working tree at `cbf3e3d` **including** the
local Copilot changes and the corresponding 0.1.0 install. Comparing only
against the commit would incorrectly count Copilot as a new NXGen feature.
The Go comparison used parsed declarations to ignore file moves and formatting.
Before the 1.0.2 edits, 140 of 141 declarations matched. The one changed
method reported whether a kill succeeded. Most differences were at the
Python boundary.

## Agent context

| Measurement | Original | 1.0.1 | 1.0.2 |
|---|---:|---:|---:|
| MCP tools | 12 | 13 | 12 |
| Compact tool catalog | 3,076 | 3,265 | 1,623 |
| Guide on request | 2,660 | 2,714 | 845 |
| Windows supplement | 1,159 | 1,159 | 250 |

Counts use `o200k_base` over the compact JSON array from `tools/list` and
the guide text. An MCP client can defer discovery or reformat schemas, so
these numbers measure payload size, not the actual charge to a conversation.
The guide is available through both `runner_guide` and `runner://guide`.
The installation check remains available through `make doctor` or the
Python CLI's `diagnostics` command. The earlier 1.0.x MCP diagnostics tool
was removed. All 63 input fields from the original 12 tools retain their
names, types, required status and sets of allowed values.

## Feature comparison

| Area | Assessment | Behavior and rationale |
|---|---|---|
| MCP and CLI | Changed | Python generates MCP inputs from the command definitions. Node and the TypeScript server are gone. Unknown fields, wrong types and invalid choices are rejected at the protocol boundary. The original bridge sometimes coerced or ignored them. |
| Commands | Same | Blocking by default, nonblocking for services, 540-second wait window, quote-aware local pipe and chain gating, deliberate bypass, project scripts and quoted SSH commands. Execution cwd and run storage scope remain separate. |
| Logs and helpers | Same | Separate streams, ANSI normalization, sections, metrics, warnings, URLs, port detection, grep context, Bash, Python and CLI instrumentation. Windows retains PowerShell snippets. |
| Tests | Improved | Go and pytest preserve failure-first summaries, package-only success, incomplete sections, suppressed details, log references and follow-up calls. Explicit pytest selection now works at the CLI boundary. See `57a2a02`, `f1dbbad`, `4f23538`, `903e762` and `33146c7`. |
| Waiting and disconnect | Improved | The caller can stop waiting without stopping the command. Reconnect and inspect status. A match alone does not establish readiness or success (`6539fd1`). Incremental scanning again recognizes standalone carriage returns like grep. |
| Process control | Improved | The original POSIX double fork becomes a detached supervisor with two PTYs. Explicit kill targets its verified group, even if the shell exited first. Immediate force termination can discard buffered output. Restart retains run ID and blocking mode. Failed termination prevents replacement. Windows retries transient file sharing errors. |
| Storage | Intentional break | Project logs remain under `.runner`. A SQLite index and non-Git runs live under XDG state, outside the installation. Generation and absolute-path ownership checks exclude old or relocated run trees. No legacy import. |
| List, status and purge | Improved | Project-local listing, health and two-stream stalls, generation-aware terminal cache, independent named readers, replay and monotonic cursors. Purge checks for a live supervisor, recognizes dead commands, combines filters and keeps active runs even by explicit ID. Partial deletion and index failures are reported. See `34b1cc2` and `ac51874`. |
| Agent conversations | Restored | Four CLI backends, OpenCode default, first-message framing, native adoption, original project directory, model persistence, append-only logs, prompt archive, current-turn search and turn outcomes distinct from process exit. A new ask redirects immediately. Before a session ID exists the new turn reports `agent.contextReset`. Generic restart is for commands. See `e60a594`, `61f7a55`, `98ef5ef` and `cbf3e3d`. |
| Claude | Restored | Native CLI replaces the SDK. A promptless initialization asks for the advisory model list. The executable override, PATH, home fallback, Windows npm launcher lookup and failure propagation are retained. Missing or incompatible CLIs can return an empty catalog. |
| Install and release | Changed | PATH detection gates CLI clients. Editor profiles use their directories. The shared registrar repairs missing script targets and duplicate uncustomized Claude scopes while retaining custom entries (`33cced7`). Installers verify artifacts and keep application files separate from state. Six release targets remain. Python 3.10+ with SQLite is required. |
| Windows | Source reviewed | Git Bash, shell overrides, pipes, Job Objects, breakaway and WMI remain (`784f980`). In the last-resort job-bound mode the caller's session can still end the run. Native Windows validation remains outstanding. |

## Terminal interface

| Interaction | Assessment | What to expect |
|---|---|---|
| Jobs and navigation | Same | Oldest first, current selection by ID, bottom pinning, auto-selection of new active jobs, keyboard and mouse navigation, scrolling, drag-copy, panel toggles, split resizing and modal navigation. The one-second refresh continues when auto-selection is off. |
| Logs and input | Same | Current prompt for conversations, command for other jobs. Separate stdout and stderr tails, follow mode and a bounded 2 MiB read per log on refresh (`34b1cc2`). |
| Header and row state | Improved | Completed turns still show DONE while the backend exits. Interrupted or failed turns show failure. Header includes runtime, turn, stalls and restart count when applicable. |
| Start and restart | Improved | Start defaults to background. Typed j and k now reach text fields. Restart keeps identity for commands. Agent rows explain how to redirect instead of replaying a provider command. |
| Status and wait-for | Improved | The TUI has its own event cursor. Esc cancels a pending inspection wait. Kill can interrupt that wait and explicitly stop the selected job. |
| Grep | Improved | Current turn by default, optional all-turn history with turn labels. Invalid regexes surface as errors. Selection, restart or turn changes invalidate stale filters. |
| Kill and purge | Improved | Repeated kill reports that nothing stopped. Partial purge reports remain scrollable, including cleanup errors. |
| Scope | Same | The TUI remains a run monitor with seven actions. Agent dispatch, session adoption, model listing, section drill-down and instrumentation snippets remain available through MCP or the core CLI. |

## Evidence and limits

- Compared 19 stdio responses from the two implementations using the same
  Go, pytest, warning, endpoint, marker, gate, search and list fixtures.
  Run identity, timestamps and installation paths vary by construction.
- `make check` exercises the protocol, lifecycle, registration fixtures and
  Go client. The Go integration test calls Python for all seven actions,
  listing and direct log and prompt reads. It uses an isolated temporary
  project. The existing UI tests cover layout and interaction logic.
- The terminal smoke test used a macOS pseudo-terminal, captured streams,
  input panel, auto-selection, grep, status modal, cancel during wait,
  explicit kill during a second wait and quit. Mouse and
  clipboard behavior were compared in source, without a physical clipboard test.
- The native macOS install is the runtime target tested. Linux and Windows
  amd64 UI cross-builds and PowerShell syntax checks cannot validate native
  launch behavior. Live Copilot continuation and Claude catalog discovery
  are separate from the deterministic provider fixtures. No release was published.

Some older commit IDs belong to the pre-flattening history in the original
checkout and may be absent from a new clone.

## 1.0.3 platform follow-up

The post-install review used the original process model in `784f980` and the
turn semantics in `cbf3e3d` as the baseline. Disconnect still leaves runs
alone. Explicit kill can now reach a Windows job after its shell exits.
Startup uses the same metadata acknowledgement on both platforms. Status
rechecks an apparent crash against the supervisor's final record and logs.
Purge protects live processes and uses the turn outcome for agent runs.
Interrupted turns remain eligible for the failed filter. An unreadable
turn matches neither result filter.

- macOS ARM64 passed `make check`, the installed Go race suite, an interactive
  terminal smoke test and authenticated Copilot continuation across MCP restart.
  A fresh client saw 1.0.3 and 12 tools.
- Linux ARM64 with Python 3.10 and amd64 with Python 3.13 passed non-root
  installations from checksummed archives, 89 Python tests and 25 Go tests
  per architecture. Docker ran amd64 through emulation.
- PowerShell staged Windows amd64 and ARM64 archives and both checksums
  verified. Windows Python 3.11 on amd64 Wine ran 78 tests against the
  staged server and supporting code. Thirteen tests were skipped, including
  POSIX fixtures and the authenticated Copilot test. Coverage includes
  cmd.exe, separate pipes, disconnect, restart, purge and Job Object kill
  with an inherited pipe after shell exit.
- With the Wine 10 bcryptprimitives library added to Wine 8, all 25 Windows
  Go tests passed using Go 1.25.0, including the seven TUI actions. Go 1.27.4
  reported five failures in test cleanup with Wine's invalid-function error
  on unlinkat. No application assertion failed in that run.
- A native Windows host is still needed to verify user PATH registration,
  Git Bash and PowerShell launch, breakaway and WMI under a restrictive host
  job, and Go 1.27 cleanup. Windows ARM64 was cross-built only.

## 1.0.4 comparative review with Claude

The baseline was the original working tree including Copilot and NXGen
1.0.3 at `8fd98e8`. Claude reviewed both in a Runner conversation and
revisited its findings on a second turn. The following decisions reflect
direct checks alongside that review.

- **Cursor round trip.** The original Node bridge converted a string cursor
  to a CLI argument. The stricter 1.0.3 bridge rejected its own output as
  `since`. Both `delta.cursor` and `delta.since` now use JSON integers.
  Readers, storage and replay rules are unchanged.
- **Recoverable errors.** A known tool returns `isError` for invalid input,
  consistent with [MCP tool error handling](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#error-handling).
  Unknown tools still return JSON-RPC errors. Whole numbers such as `1.0`
  are valid integers. Strings and fractional values fail integer validation.
- **Steering.** A new ask still interrupts the previous turn. A waiter for
  the earlier generation gets the exact ID to query instead of receiving a
  different turn's answer. This also applies when a service restarts.
  During initial launch the guard prevents two commands from starting.
  Cancellation during dispatch passed a real SQLite contention test.
  A hard crash before acknowledgement could still leave a starting record.
  No elapsed-time rule was added to declare a slow launch dead.
- **Claude integration.** The original SDK and native CLI both reported
  `bypassPermissions`, consistent with the unattended design in `33a5a71`.
  In a same-directory trial the SDK listed local servers as pending at init.
  The CLI already showed connections, including two cloud connectors.
  Both sessions discovered Runner via ToolSearch. Initial tool counts do
  not establish a change in effective access or prompt size. No settings
  were changed. The default system prompts were not compared.
- **TUI.** All seven command actions remain. The separate status cursor,
  wait cancellation, explicit kill during waits and turn-aware grep improve
  concurrent use. The seven-action integration test exercises the Python
  boundary. No new TUI actions or MCP tools were needed.
- **Installation.** The original bridge searched PATH at launch and offered
  `RUNNER_MCP_HOME` and `RUNNER_MCP_DEBUG`. The new server runs from its
  registered path and uses its own interpreter. This supports GUI clients
  with sparse environments. The old JSONL dispatch trace is absent.

## 1.0.5 review and cross-project checks

The original server stored commands under the caller and delegated agents
under the requested working directory. With separate Express and Go Git
roots, an original Codex run launched from Express into Go appeared only
in the Go list and TUI. Express could get status by ID while the index
was intact. With a fresh index that lookup failed.

1.0.4 and the 1.0.5 candidate keep both command and agent records under
the caller. Codex and Claude ran in Go, retained their session IDs and
recalled a token after reconnecting from Express. In each case the
Express list and TUI showed the runs and local status worked with a fresh
index. On a live session with the installed 1.0.4 tools, each agent also
started a command in the other's project. Each nested command belonged
to its immediate caller. Both agents could read the other's result by ID.

- **Execution.** A known backend session directory takes precedence on
  continuation (`61f7a55`). Otherwise an explicit working directory wins,
  then the saved directory. New commands save the absolute working directory
  so restarting from another client cannot reinterpret a relative path.
- **Waits and process checks.** A pending pattern wait now rejects a match
  from a replacement run. On macOS PID creation times use the host timezone
  even when clients have different `TZ` values.
- **Paging.** On truncation, pass the returned cursor as `since` to fetch
  later lines. Plain polling keeps its existing reader position. A test
  adapter can produce more events on one line than fit on a page. The
  response points to section details when the line cursor cannot separate them.
- **Installation.** Diagnostics follow backend command overrides. Only an
  installer-marked program directory is discarded after a successful swap.
  Older unmarked copies and existing backups remain untouched.

## 1.1.0 cross-project runs

The original TypeScript bridge forwarded an optional `--cwd` to Python.
Command starts used the caller's Git root for storage. Agent starts used
the requested root. The index could find either by ID, while a project
list only saw the entries in that root. Version 1.0.5 chose caller storage
for both. Version 1.1.0 changes where new runs are stored.

- A launch from A into B writes one run in B and a reference in A. The
  reference and the run record identify each other. Resolving the ID from
  A works with an empty index and repairs it for other clients. Listing
  still reads one project. A nested directory uses the nearest Git root.
- The execution directory remains distinct from the Git root. A known
  backend session directory wins on continuation as in `61f7a55`. Commands
  retain their original directory on restart. Each project has its own
  reader positions in the same tracker.
- Selected TUI actions use the run's working directory. Starting a new
  command and bulk purge use the TUI's project. Bulk purge in A removes
  eligible references in A. Explicit purge by ID removes the completed
  run in B and its reference in A. Active runs survive either operation.
- On the installed build, simultaneous Express and go TUIs displayed the
  same live PID and output. Only Express showed the remote marker. Each
  showed its own unrelated command. Claude, Codex and Copilot all resumed
  in go after reconnecting in Express and explicitly supplying Express as
  the second turn's cwd. Each kept the same backend ID and recalled a
  first-turn token. OpenCode used the protocol fixture in this round.

## 1.1.1 pre-release review

- The original and earlier NXGen builds scanned run directories for numeric
  name suffixes. Eight simultaneous requests for the same label produced
  eight IDs but sometimes only six labels. Labels are now allowed to repeat.
  The TUI includes a four-character ID hint on duplicate rows. Actions and
  event cursors retain the full run ID.
- A linked worktree uses a gitfile. The old literal `.git/info/exclude`
  lookup could expose logs to Git. Runner now asks Git for the shared
  exclude location in linked worktrees and submodules.
- The old README and CLI helper example reported a failed build as an
  `ok` section and returned zero. Examples now preserve the exit code.
  Fatal markers and incomplete sections prevent a successful result even
  when a wrapping shell exits zero.
- Installers check existing CLI ownership before changing the installation.
  Uninstall preserves unmarked program directories. Release builds use the
  committed tree and specify the target commit. `make package` stays local.

## 1.1.2 review of output and helper behavior

The comparison used the saved 0.1.0 MCP, the installed 1.1.1 MCP and an
isolated checkout. The original parser and display rules are visible in
`7c9b1bb` and `cbf3e3d`. The examples below distinguish inherited behavior
from this release's changes.

- Both earlier versions wrote all 50,002 numbered lines per stream but
  showed line 50,000 as the last one. The streaming preview now reaches
  50,002. The display rules remain 400 lines in full or 80 at each end
  with one omission marker. The TUI and list keep their own views.
- Both versions treated invalid JSON as a malformed marker but attempted
  to read `::run:: null` as an object. That broke start and list in the
  same project. Helpers and readers now share the event contract. Invalid
  markers stay in the log and appear as malformed events. Agent transcripts
  bypass marker parsing in list as well as status.
- The original Go and pytest adapter classes and summary builder matched
  NXGen before these edits. Eleven real invocations agreed on outcomes,
  counts and access to failure sections. Both versions lost passes and
  skips when pytest printed names only for failures. Suite totals now use
  the final counts independently of per-file details. A fully deselected
  run reports `no_tests` and keeps pytest's nonzero exit.
- Existing directories are checked before a new launch or replacement.
  Invalid paths leave the current run and its logs in place. Job labels
  remain repeatable. A literal equals sign in a helper's first message or
  section name is preserved. Additional fields retain key=value syntax.

## 1.1.3 review

- Non-Git directories keep the shared state directory. An invalid explicit
  working directory now fails before history selection. Previously a typo
  could purge unrelated runs from the shared directory.
- Raw log files remain uncapped. Capture retries short writes and reports
  failures separately from the child exit code. Searches keep matching line
  numbers across turns, partial lines and bounded status previews.
- Incomplete JSON from an agent no longer triggers an interruption when it
  contains error text. Malformed events do not hide later valid replies.
- The TUI keeps an active filter when leaving command mode. Confirmation
  dialogs take priority over action keys.
- Windows keeps the 1.1.2 shell selection for commands and agent turns.
  Agent prompt delivery and renderer pipelines still use Git Bash syntax.

## 1.1.4 review

- Both 0.1.0 and 1.1.3 returned a 2,500,000-character line in full from
  start, status and grep. A separate 300-line test showed why limiting
  individual lines alone would still allow oversized responses.
- MCP shares 64,000 characters across displayed log lines and embedded
  grep context. The 400-line and 80+80 selection rules still apply.
  Search and wait operations match against the original text. Log files
  remain complete, and local CLI and TUI behavior is unchanged.

## 1.1.5 side-by-side parity review

The reference is the archived original at `2ae578a`, including Copilot.
NXGen implementation through `d64d3f1` was tested with the installed-profile
suite at `893dde9`. The two repositories retain independent histories.

- [x] **Guide a new agent before the first expensive command** (improved, `7360824`). The start description now directs agents to capture once, search afterward, check existing services and recover a lost ID. The catalog retains 12 tools and 63 inputs. Compact JSON measured 13,607 characters for the original and 8,216 for unprefixed NXGen 1.1.5.
- [x] **Recover the same job after losing a wait** (met, `1bdfc3d`). The client disconnected before receiving a blocking start response. A new client recovered the ID from the list, saw the diagnostic and exit 7, and the launch counter was exactly one. Explicit cancellation also left a service running.
- [x] **Reuse the intended service and check readiness** (improved, `156da2a`). Two HTTP services called dev served distinct directories and loopback ports. After reconnecting, list and status identified both. Restart reused only the intended ID, and stopping it left the other PID serving the correct page.
- [x] **Keep the real failure visible and make the suggested fix usable** (improved, `7360824`). Both earlier builds returned 0 for false followed by a wrapped filter or a successful second line. NXGen gates those cases. A literal cd plus pwd suggested one call that ran in the correct directory. Filtered and stateful chains offered a script. Quoted SSH, data arguments and explicit bypass still work.
- [x] **Steer complex escaping toward a reusable script** (improved, `7360824`). The tool description and guide recommend scripts and file inputs before the first call. The installed gate returned a script path and helper instructions. A saved Python script read a JSON input with spaces and returned 42. The documented instrumented build examples propagated exit 17. No length-only refusal.
- [x] **Keep full streams available while bounding each reader’s cost** (improved, `1bdfc3d`). A 100,006-character event shared the preview with both logs and search. Two readers independently saw three events and then zero. Grep recovered an interior match. In 260 fixture runs, limit 20 reduced the list from 80,719 to 9,999 JSON characters. Unfiltered history and repeat terminal previews remain available and can be large.
- [x] **Show failures first without counting incomplete work as passed** (improved, `331babe`). Both earlier builds marked one complete Go package followed by an unfinished RUN as packages_ok. NXGen reports the unfinished package and a failed terminal result. Partial Go and pytest failures kept their section links and line ranges. Green package output stayed compact.
- [x] **Keep the execution directory across projects and continuations** (improved, `156da2a`). The installed suite checked shared run IDs, separate project readers, origin references, cross-project actions, restart, adoption rules and nested cwd visibility. All four backend fixtures resumed and returned a second reply. The TUI shows the selected directory without marking nested jobs remote.
- [x] **Distinguish a finished agent turn from a lingering process** (met, `156da2a`). A completed reply remained terminal while the provider process was still alive. The list showed processLingering, the TUI badge test showed DONE and a third turn returned the new reply while preserving the first two prompts.
- [x] **Run the original and configurable NXGen side by side** (improved, `d64d3f1`). The original and runner2 served identical normalized inputs in one project. Separate jobs appeared in the matching TUI only. Purging the NXGen fixture left the original intact. All seven detected clients registered both payloads. All 12 affected project exclude files matched .runner2.

### Verification scope

- macOS `make check` ran 132 Python tests with two skips, plus Go tests,
  vet and shell checks. The installed `runner2` stdio suite ran 41 tests
  with 40 passes and one Windows-only skip. Copilot recalled a random
  value after reconnecting. The remaining backend checks used fixtures.
- Both installed TUIs ran under separate pseudo-terminals in one project.
  Each displayed its own title and only its own job.
- Linux ARM64 Python 3.10 passed 128 of 132 tests with four skips. Linux
  amd64 Python 3.13 passed the same suite before the prefix change. After
  that change, six targeted amd64 tests passed and one required Git.
- Six platform artifacts built from a clean archive and their checksums
  matched. Both PowerShell scripts parsed successfully on macOS.

### Verification status and boundaries

- [x] Verify user PATH, both CLI names, shells, temporary-file cleanup,
  process trees, breakaway and WMI on native Windows x64. See 1.1.8 below.
  Agent turns still use Git Bash by default.
- [x] Compare both registrations in the operator's restarted MCP client.
  See the live checks below.
- [ ] If supporting downgrades, repair the old installer's JavaScript-only
  CLI entry detection. Installing 0.1.0 over a same-name Python payload
  can leave a stale script path. The side-by-side configuration avoids it.

The 64,000-character budget covers command previews, runnerlog messages,
section tails and embedded grep. It is not a whole-response ceiling.
The full list and repeated terminal snapshots remain available for recovery.
Use a list limit or state filter for small reads. The command gate detects
common mistakes and does not parse every shell construct.

### Live comparison from the restarted client on macOS

Both registrations responded in the same workspace. The original ran
0.1.0 with Copilot (`2ae578a`) as `runner`. NXGen ran 1.1.5 as `runner2`
with its own history. This check used real providers and a separate Git
project for the tasks. The earlier installed suite used fixtures for
three providers.

| Backend | Read the HTTP handler | Resume across MCP processes | Redirect while busy | Stop and resume |
| --- | --- | --- | --- | --- |
| Codex | Both passed | Both passed | Both passed | Both passed |
| Claude | Both passed | Both passed | Both passed | Both passed |
| OpenCode | Both passed | Both passed | Both passed | Both passed |
| Copilot | Both passed | Both passed | Both passed | Both passed |

Each conversation had a different test word. Turn 1 identified the HTTP
response body. A fresh MCP process dispatched turn 2 using only the run
ID and a new ask with blocking disabled, then exited before collection in the
original client. Turn 4 replaced a running turn 3 immediately. Turn 5
was explicitly killed and reported a failed turn with exit -9. Turn 6
resumed it. Turns 2, 4 and 6 returned the correct word in all eight
conversations with the original Runner and provider IDs. Final status
and the destination list showed turn 6 complete.

Immediate redirection is intentional (`cbf3e3d`, `ec48dbe`). A turn can
finish while its process is still exiting. The caller can use the reply
immediately. In this test the providers launched short sleeps in
separate process groups. Those sleeps finished independently after the
redirect. No late reply replaced the new one. Use the agent tool to
resume a conversation and the restart tool to relaunch a service.
NXGen rejected service restarts for all four agent IDs and directed the
caller to send a new ask. Turn 6 and its reply remained intact.

| Exercise | Original | NXGen |
| --- | --- | --- |
| HTTP service in a directory with spaces | Served the correct directory before and after restart, same ID, new PID and port, then stopped | Same |
| Discover runs from the two projects | The service appeared at the origin and the four conversations at the destination. Known conversation IDs still worked from the origin. | All five appeared in both lists. Only the origin marked them remote. |
| Go and pytest | Green suites passed. Red suites linked to the correct assertion through section calls. | Same |
| Finished Go package followed by an unfinished test, exit 0 | Reported success | Reported an incomplete suite and failed result |
| Malformed marker inside a failed section | Kept the failure despite exit 0 | Same |
| Independent readers and replay | First reader saw four events then zero, second saw four, explicit replay returned four | Same |
| Early ready banner followed by exit 3 | Wait matched and status showed failure | Same |
| `false \| command tail -1` | Ran and returned success | Blocked before launch |
| 50,002 lines on each stream | Reported 50,000 and omitted the final line from the preview. Grep found it at 50,063. | Reported 50,002 and showed the final line. Grep agreed on both streams. |
| Repeated requested name | Added a numeric suffix | Kept the name. Use ID and start time to distinguish runs. |

The original command path deliberately kept jobs discoverable from the
caller (`core/runner_core.py`, `cmd_start`). OpenCode also needs its own
session directory to deliver replies (`61f7a55`). NXGen preserves both
properties with an origin reference and one run at the destination
(`afdfae2`). Access from the origin depends on that destination remaining
available.

The extra path fields cost 166–167 characters in compactly reserialized
start results for the four cross-project suites. Actual MCP status text
was smaller with NXGen in the samples below. Counts sum all text blocks
for a fresh reader with replay from zero. They measure characters, not
model tokens.

| Status sample | Original | NXGen |
| --- | ---: | ---: |
| Passing Go suite | 1,477 | 1,289 |
| Failing pytest suite | 2,416 | 1,930 |
| 50,002 lines per stream | 7,080 | 5,398 |
| One 90,008-character event inside a section | 181,412 | 65,120 |

Both found an interior match in the long event. NXGen shortened the
preview. A reader who needs omitted text must search for it or open
the log.

## 1.1.6 configured test suites on macOS

The original release (`7c9b1bb`) defines a common summary for pytest and
Go. The agent should see what failed without reading every test or
running the command again. The earlier single-test checks missed failures
in real pytest output. The following checks used both installed MCPs,
then verified the NXGen changes in `fdbc395` through `runner2`.

### FastAPI

Used FastAPI `08b09e52`, its pytest configuration and pytest 8.4.2.
The selection covered path, query, security and router tests. A disposable
copy with two changed expectations produced four assertion failures,
including three parameter IDs with spaces. The collection errors came
from running before the optional test dependency `inline_snapshot` was
available. The dependency was added to the comparison environment.

| Check | Original 0.1.0 | NXGen 1.1.5 | NXGen 1.1.6 |
| --- | --- | --- | --- |
| Verbose green, 41 files | 248 passes | Correct total of 257, only 248 pass events | 257 passes and 257 pass events |
| Default and quiet green | 257 passes | 257 passes | Same summary format |
| Verbose red, 110 passed and 4 failed | Named 1 and reported 1 failure | Counted 4 but named 1 | Named all 4 with assertions and 2 file links |
| Quiet red, 86 lines | Missed automatic detection, rejected forced pytest | Missed automatic detection, forced mode named 1 | Both modes named all 4 |
| Two files failed during collection | Generic session failure | Generic session failure | Both filenames, exceptions and separate traceback links |

After installation, status on the existing run IDs recovered the missing
information. Each suggested section call returned the expected details.
New verbose and quiet failure runs confirmed the results. On a new green
run, replaying status from zero cost 1,195 characters across MCP text
blocks by default and 158,437 with verbose output. The default hid 257
passing tests and 123 section events. Verbose replay exposed all 380.

Use pytest `-v` for per-file coverage. Default and quiet modes can report
only session totals and named failures. For a long quiet suite without
distinctive output in the first 60 lines, set `parser:"pytest"` at start.

### Go

Both installations reported 33 passes for the verbose Runner TUI suite
and `packages_ok` without verbose output. A separate five-package Go
standard library run from the TUI module produced 228 passes and one
failure. Both named `net/url.TestParseRequestURI`, inlined three
diagnostics from `url_test.go:790` and linked to the correct section.
The TUI module declares Go 1.25. The installed Go 1.27.4 toolchain uses
the earlier URL behavior for that module. With `GODEBUG=urlstrictcolons=1`
on the comparison command, all 229 passed on both installations.

NXGen `make check` passed with 134 Python tests including two skips,
the TUI suite, shell syntax checks and Go vet. This comparison did not
exercise native Windows.

## 1.1.7 production checks after client restart

The comparison used the installed original 0.1.0 (`2ae578a`) and NXGen
under `runner2`. The client initially loaded 1.1.6. After the fixes,
`make install` installed 1.1.7 from `f89afa8`. Fresh stdio clients
exercised the installed payload. The original installation stayed in place.

### Waiting and elapsed time

Blocking intentionally holds a call until the outcome is available or
the wait window ends. No wait policy, cancellation, steering, or service
lifetime changed. These checks distinguish time spent inside a call from
the age of the saved run.

- With a four-second command, both returned a live snapshot on
  `wait:false`. Both then waited for the final line and exit 17 on
  `wait:true`. Reading that result again took under 0.2 seconds.
- A fresh OpenCode turn on each installation initially had no reply.
  Both `wait:true` calls waited about seven seconds for the expected
  reply and returned it while the backend was still shutting down.
  The next turn used the agent tool's default blocking mode. Both agents
  read the two requested files and identified the diagnostic, exit code
  and section marker. Their start times differed, so these checks do
  not measure relative speed.
- Reopening earlier OpenCode turns exposed a measurement bug. Both
  processes had lasted ten seconds. Both builds initially calculated
  turn time from the current clock, even after exit. A packaging test
  caught a one-second difference between two reads. On the same saved
  turns, a later read reported 1,223 seconds in the original and nine
  in the fixed version. NXGen estimates the turn end from the last
  provider log write, bounded by process lifetime. All four backends
  kept stable values on repeat reads. The test advances the clock an
  hour with both a lingering process and an exited one.
- Codex, Claude, OpenCode and Copilot each recalled a distinct value in
  a second turn on both installations. All eight kept the Runner ID,
  provider ID and nested working directory containing a space.

### Commands and test output

| Check | Original | NXGen 1.1.7 |
| --- | --- | --- |
| FastAPI, 41 files | 248 of 257 passes recognized | All 257 recognized |
| Quiet FastAPI failures | No adapter on the 86-line run | 110 passes, 4 failures with assertions |
| Empty pytest selection | Exit 5 with packages_ok | Exit 5 with no_tests |
| Runner TUI Go suite | 33 passed | 33 passed |
| Plain Go parallel and nested failures | Named four failures, missing three assertions, reported zero passes | Matched all three assertions to their owners, withheld unavailable pass totals |
| Verbose Go | Correct parallel and nested attribution | Same |
| Go compile failure | Failed package and compiler diagnostic on stderr | Same |
| Supplied CLI helper on a broken build | Reported success and exit 0 | Failed compile section and exit 1 |
| Supplied Bash helper on a broken build | Failed section with exit 0 | Failed section and exit 1 |
| Python helper with metrics and exception | Correct failed section and exit 1 | Same |
| Active purge by explicit ID | Removed tracking while the test process ran | Kept the active job |
| Service control | Same ID, new PID on restart, stopped and purged | Same, plus independent reader in the destination project and reference cleanup |

One original FastAPI start initially showed exit -1 before a status
read reported exit 0. Twelve additional concurrent short jobs on each
installation returned the expected exit codes at start and on reread,
including the last lines on both streams. The mismatch did not recur.

Two stress cases bypassed the earlier preview budget. Compact JSON
for a Go assertion went from 161,922 to 65,919 characters on replay.
A long pytest parameter ID went from 245,907 to 65,802. Test names
and assertions now share the existing 64,000-character log text budget
(`6ec20f4`). Metadata accounts for additional characters. Section links
remained usable and both embedded and standalone searches recovered
interior matches. The limit applies to preview text, not entire responses.

### Release evidence and limits

- A clean macOS package build passed 137 Python tests with two skips,
  the Go suite, vet and shell checks. The installed MCP suite passed
  43 of 45 tests, skipping Windows and opt-in Copilot. Live provider
  checks ran separately.
- Linux ARM64 with Python 3.10 and emulated AMD64 with Python 3.13 each
  passed 133 of 137 tests with four skips. Each checksummed Linux
  archive installed under an unprivileged account, passed 11 installed
  checks and uninstalled in an isolated container.
- All six archive checksums verified. Both PowerShell scripts parsed.
  Windows builds still need a native host for PATH, Job Object behavior,
  shell handling and cleanup. No release was published.

## 1.1.8 native Windows x64 validation

Tested the comparison build as `runner2` on Windows 10 x64 with Python
3.12.11, Go 1.27 and Git Bash. The existing Windows `runner` was a local
0.2.0 build. Its independent SSH host routing and PowerShell-first changes
are outside the Mac 0.1.0 baseline and remain a separate review.

- [x] `build.ps1 -Install` installed both comparison CLIs on the user PATH.
  Both MCPs returned the same marker from the same project, under separate
  history roots. Git excluded both directories.
- [x] 120 Python tests passed and 19 skipped. The Windows Job Object test
  killed a surviving child after the shell exited. All 33 Go tests passed
  against the installed core, including local and cross-project TUI actions.
  Go vet passed. Four shells ran commands and cleaned up temporary projects.
- [x] Both breakaway and WMI runs finished after a kill-on-close host exited.
  A live service restarted with a new PID under the same ID, became ready
  again and stopped on explicit request.
- [x] Codex on Windows used Runner2 to run the Go suite in a different
  project. Status reported the correct cwd, remote flag and 33 passes.
  The cross-project test previously hung when Git inherited the worker
  input pipe. It passed after isolating Git stdin.
- [x] Codex, OpenCode and Claude each recalled a unique word across two
  blocking turns with stable run and backend session IDs. OpenCode 2.3.2
  also called the installed MCP directly. Codex model discovery succeeded
  under code page 1252 with explicit UTF-8 decoding.
- [x] macOS `make check` passed with 137 Python passes and two skips,
  Go tests, vet and shell syntax checks. `make install` kept `runner2`.
- [ ] Windows ARM64 was built only. Copilot was absent on this Windows
  host. Linux results above apply to 1.1.7. No release was published.

### Reaper 0.2.0 review and Runner 1.3.0

Reaper's December changes were local descendants of 61f7a55. The Linux
checkout on gignit-dev still had 61f7a55. NXGen started from the GitHub
clone at cbf3e3d. The original Windows branch was reviewed separately.

- [x] 488d971 and a54abb1. Windows commands prefer PowerShell. Agent
  pipelines require Git Bash even under a command shell override. The
  installed Windows Codex backend completed two turns under this override.
- [x] dc611f2. Configure optional SSH hosts and shell defaults in the
  [user settings](README.md#settings-and-ssh-hosts). The NXGen MCP spelling
  is `remoteHost`. The CLI uses `--remote-host`. A remote directory is
  interpreted only on the selected host. The originating TUI keeps the job.
- [x] Live checks covered a Bash host and Windows cmd, PowerShell and pwsh.
  Verified a missing directory stops execution, native exit 37 propagates
  and Windows PowerShell returns Unicode. Confirmed a remote process was
  replaced once on restart and removed on stop. Each of Codex, Claude
  and OpenCode resumed its own backend ID over SSH and recalled turn one.
- [x] Reaper's uncommitted OpenCode 2 registration and Codex UTF-8 catalog
  fixes were already present. NXGen uses Python 3.10+ and its own version
  file, so the Python 3.7 workaround and Node version change do not apply.

SSH remains disabled by default. Native session adoption, model discovery
and Copilot are local. Tests used temporary host settings and fresh stdio
clients. A broken SSH transport can leave a service requiring inspection on
the target. No production cutover or release was performed.
