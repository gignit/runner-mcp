# Runner agent guide

## Commands and services

- Run the original command with `runner_start`. Blocking calls wait up to `blockingWaitSec` (default 540). If `stillRunning`, repeat `runner_status` with the same `runId` until `terminal`.
- Check `runner_list` with `state:"running"` before starting a service. Match the directory and endpoint, then reuse or restart the existing ID. For a new service, use `blocking:false`. Match its actual ready line with `runner_wait_for`, then check `runner_status` with `wait:false` for state, result, exit code and endpoints. An early banner can match before a failure. A timeout, cancelled call or disconnect ends the wait and leaves the command running independently.
- If a call ends before returning an ID, check `runner_list` with `limit:20` before retrying. Include completed jobs. Match `startedAt`, name and directory, then inspect `runner_status` by ID. Widen the search if needed. Names can repeat. Use the full run ID for actions. Restart a service with `runner_restart` to reuse its ID and clear logs. Use a fresh start to keep history. Explicit `runner_kill` stops its process group. `runner_purge` removes only completed history. Bulk purge deletes eligible local runs and local references, keeping remote logs. An explicit ID deletes the completed run and its reference.
- Use distinct, stable `agent` labels on `runner_status` for independent event cursors. Omitted labels share `default` within each project. Replay events with `since:0`. If `delta.truncatedEvents` appears, pass `delta.cursor` as `since` for later lines.

## User settings and SSH

Runner reads `~/.config/runner-mcp/config.json` per request. With `remoteHosts.enabled`, use `remoteHost` for an SSH alias. Runner changes to `cwd` on that host before running a command or agent. Resolve output against `remote.cwd` there. Logs stay local. Use the same ID for status, restart, stop and follow-ups. After an SSH failure verify the service before relaunching.

## Output and scripts

Capture the full command before filtering so failures and exit codes survive. Log previews, events, test names, assertions and embedded grep share `mcp.previewChars` (default 64,000). For gaps or `outputTruncated`, use `runner_grep`. It searches whole lines and shows text near the match. For `truncated` results, narrow the pattern or read the full logs at `runRoot`. Embedded `grep` in status or section searches the run.

Run one command with `cwd`. The sanity filter rejects common pipes, redirects, chains, background jobs, substitutions and inline code before launch. Quoted SSH commands stay intact. Use `blocking:false` for services. Reserve `bypassSanityFilter:true` for deliberate shell composition.

For reusable work, write small functions with CLI options and meaningful exit codes. Put one-off scripts in `.runner/scripts/` under the execution project's Git root. A rejection includes the absolute `scriptsDir`. From nested directories use an absolute script path. Use `runner_helpers` for sections, metrics and events. Keep events short and report failed steps as `failed`.

The execution Git root holds `.runner/<runId>/` with metadata and logs. Across projects, the origin lists a reference to the same ID. For `remoteSession:true`, resolve output paths against `cwd`. Read logs at `runRoot`. All non-Git directories share one history, including bulk purge, under `$XDG_STATE_HOME/runner-mcp/runs` (default `~/.local/state/runner-mcp/runs`).

## Test results

Run `go test -v ./...` or `python -m pytest -v` directly for named tests. Runner recognizes their output in the first 60 stdout lines. For long quiet suites, set `parser:"pytest"` on start. Read `parserUsed` and `testSummary` first.

- `status` can be `running`, `incomplete` (ended without a summary), `passed`, `failed`, `packages_ok` (success without individual counts) or `no_tests`. Pytest groups named tests by file. Use `-v` for individual results. If `tests.perTestCountsAvailable:false`, use package totals. Check `testSummary.packages.incomplete` for unfinished tests and `unknownSections` for unfinished instrumented sections.
- Read `failures[].detail`. A pytest `collection` failure identifies a file that could not load. Use `nextCalls` for section results or search the same run with `runner_grep` using the file or assertion from the failure. Green runs can include `slowestPackages`.
- Compact results suppress passing events and repeated details. Counts appear under `delta.suppressed*`. Use `verbose:true` for event fields. Long messages may be shortened. Failed adapter runs omit redundant warnings.

## Agent conversations

Use `research_and_code_assistant_agent` with `ask`. Omit `agent` to use `agents.default` for new conversations. Use `listModels:true` for model guidance. Delegated agents can act without confirmation. Use trusted projects. For parallel work, partition files, dispatch with `blocking:false` and poll each `runId` alone.

- Poll with `runId` alone to wait for the reply. Add `blocking:false` for an immediate progress check.
- Set `model` only at operator request. The override appears in `agent.model` and persists until another ask changes it.
- Read `finalReply.text`. For agents, `terminal` and `result` follow `agent.turnState` (complete, interrupted or failed). The process may still be shutting down. A complete reply needs no further poll. Check `runner_list` for `processLingering` or `stalled` and `idleSec`.
- A new `ask` with `runId` immediately interrupts the active turn. If no provider session ID was captured, `agent.contextReset` warns that the replacement starts without prior memory. To stop without redirecting, use `runner_kill`. Resume an interrupted session with a fresh ask. Restate important file locations after context compaction.
- To adopt an external session, pass its native ID as `runId` with `ask`. Specify the backend if ambiguous. The session's own project takes precedence.
- `prompt.md` holds the current ask, `prompts/<N>.md` earlier asks. Stdout holds the transcript and stderr the raw provider events. `runner_grep` searches the current turn. Its `allTurns:true` option and status `grep` search history and label hits by turn.
