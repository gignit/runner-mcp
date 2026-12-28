# Adding a Runner agent

A backend is a Python module that lets `research_and_code_assistant_agent`
start, adopt, poll, steer and continue a native CLI conversation. A provider
that can also host MCP servers has a separate installer integration in
`core/register.py`. Registering Runner as a client tool there does not add
a delegation backend.

## Acceptance rule

Implement the provider in `lib/agents/<name>.py`. Reuse a compatible event
adapter or add a renderer alongside it. Add the name and one sentence of
model guidance to `lib/agents/registry.json` and add the test data described
below. A provider-specific branch in the dispatcher, transport, MCP schema,
storage, or TUI means the module boundary needs work.

Runner imports only registered names. The Python module provides the
methods directly. It need not inherit a class. A broken module appears in
`make doctor` with its load error and stays out of the MCP choices. Keep
imports cheap. Probe authentication, binaries, stores and models on demand.
A missing local executable is distinct from a broken Python module. The
executable might be installed on a different host.

## Start with the installed CLI

1. Record the CLI version. Check its noninteractive help and run two minimal
   turns in a trusted project. Inspect the actual input, output, diagnostics,
   process status and native store. Never commit real transcripts or secrets.
2. Confirm an exact multiline prompt survives stdin, EOF, redirection,
   continuation and shell punctuation. Confirm which flags persist sessions,
   how models are named, when the ID appears, and which event closes a turn.
3. Capture small **synthetic** examples of progress, success and failure.
   Determine how the provider reports retries, tool calls and their results.
   Treat authentication and model availability as environment-dependent.
4. Inspect the contract in `lib/agents/__init__.py`. With Coder, start with
   a Python snapshot of `lib/agents`, then inspect individual functions
   and their callers. Grok is a short example of reusing an event format.
   Codex is an example of a distinct format.

## Required module interface

| Member | Responsibility |
|---|---|
| `command(*, remote=False) -> list[str]` | Return an unquoted executable prefix, including any interpreter and script. Use `core.config.agent_executable(name)` for local overrides before provider discovery. For a destination return the executable name on its PATH. |
| `turn_args(session_id, model) -> list[str]` | Return ordered, unquoted argument tokens for one unattended turn. Omit absent overrides. Use the explicit native ID to resume. Never use “latest session”. |
| `render_command(prompt_path, cmd) -> str` | Bind the local prompt and renderer to the prepared command. Prefer `common.renderer(path)`. It feeds the UTF-8 file to stdin. Use `wraps_process=True` when the renderer starts the command itself and checks for a terminal event. |
| `available_models() -> list[dict]` | Return entries with `model` and optional `description`. Use a bounded, noninteractive probe. Return an empty list when discovery is unavailable. |
| `MODELS_NOTE: str` | Describe the source and authority of the model list. A short advisory list can be valid. |
| `validate_model(model) -> (bool, list[str])` | Validate a changed local override. Return choices or format hints for an invalid ID. Return `(False, [])` if discovery produced no catalog. Keep the current turn running on either failure. |
| `looks_like_session_id(value) -> bool` | Match the complete native ID with `common.session_matcher(pattern)` or reuse `common.uuid_session_id`. Reject path fragments. |
| `find_session(session_id, cwd=None) -> dict or None` | Verify native storage and return `projectDir` and `sameProject`, optionally a transcript or database path. Resolve the actual owner directory. A regex alone cannot distinguish providers sharing UUIDs. |
| `extract(rdir) -> dict` | Recover the first valid `sessionId` from the conversation log. The other summary fields are `lastReason`, `lastTokens` and `toolCallCount`. Only Runner persists metadata. |
| `compact_view(rdir, *, terminal) -> dict` | Parse only the current turn and return the normalized view described below. Keep provider-specific event names and recovery rules inside the adapter. |

For an existing wire format, a module may re-export all three event hooks
from a shared adapter. See `messages.py` and `messages_render.py`. For a
new format, mirror complete native events to stderr alongside CLI diagnostics
and write human-readable assistant text to stdout. Flush both as work arrives.
Never put tool payloads, reasoning or raw event streams in a final answer.
Keep prompt text out of argv, shell code and metadata. Never join backend
arguments into shell text inside `turn_args`. Runner quotes them at launch.

## Turn semantics

- Runner owns the run ID, project references, detached supervisor, process
  groups, status, wait, logs, prompt archive and cursors. A wait timeout or
  client disconnect leaves the supervisor running. A new ask on an active
  run deliberately interrupts it. A poll never submits a prompt.
- Resolve a Runner ID before interpreting an external native ID. Check
  every plausible module's store unless the caller selected one. Require
  an explicit choice for multiple matches. Reuse the existing Runner ID
  when the conversation already has a wrapper. The session owner directory
  takes precedence over a supplied directory for local continuation.
- First and adopted turns receive the sub-agent note in `prompt.backend.md`.
  `prompt.md` holds the operator's exact ask. Later turns inherit the
  backend, captured ID and model. If steering precedes the first ID, Runner
  starts fresh immediately and reports `agent.contextReset`.
- Read from the latest `stderrByte` using `common._current_turn_byte_bounds`
  for the compact view. Previous completions cannot settle a new turn.
  `runner_grep` searches the current turn by default. `allTurns:true` and
  status grep label full-history matches. Missing or incomplete rows are
  not terminal evidence.
- Return `common.turn_view(progress, reply, interruption)`. Keep
  `tokensSoFar`, `lastReason` and `toolCallCount` consistent. Unknown usage
  stays unknown. Correlate tool starts and finishes by ID. Progress can
  include `currentActivity`, up to five recent calls, and diagnostics.
  Success returns `finalReply.text`, totals, and up to eight recent calls.
  An interruption includes `reason`, `code` and `kind`.
- `terminal` describes process exit. Report decisive turn events immediately,
  even when `terminal=False`. A transient diagnostic such as a Codex
  reconnect must not interrupt a healthy run. OpenCode's hard provider
  errors can end a stuck retry. A process exiting without an answer or explicit
  interruption is failed. Use the shared lifecycle and scoreboard so MCP
  and TUI agree. Preserve native exit codes even through a renderer.

## Provider inventory

| Module | Launch and model policy | Native identity and ownership | Terminal evidence |
|---|---|---|---|
| OpenCode | `run --format json`, `-s`, `-m`. Validate `provider/model` using `models <provider>`. | `ses_…`, `OPENCODE_DB` or XDG SQLite, `session_v2` then `session`. A readable miss rejects adoption. With no readable table OpenCode verifies in the caller's directory. Wrong cwd can silence events. | Last stop step, final step text, tool counts across the turn. |
| Claude | Print mode, verbose stream JSON, `--resume`, `--model`. Initialization returns advisory aliases. Windows npm can need Node plus a script. | UUID in the project JSONL under `CLAUDE_CONFIG_DIR` or `~/.claude`. Read the stored cwd. | Messages result, assistant fallback, tool results and cache-aware usage. |
| Codex | `exec --json`, global flags before `resume`, trailing `-`. Exclude hidden slugs from `debug models`. | UUID verified against rollout metadata in active and archived `CODEX_HOME` stores. | `turn.completed` and last agent message. Distinguish failed turns from tracing logs. |
| Copilot | JSON, streaming off, stdin alone, `--resume=ID`, `--model=ID`. SDK `models.list` returns account chat models. Fall back to `auto` for discovery only. | UUID in `session.start` or top-level `result`. Verify the first record of `COPILOT_HOME/session-state/<id>/events.jsonl`. | `result.exitCode` and last assistant answer without tool requests. No invented token count. |
| Grok | Headless `-p`, verbatim stdin, `streaming-messages-json`, `--resume`. Parse choices from `grok models`. | UUID from `session_id`. Verify `info.id` and read `info.cwd` in `GROK_HOME/sessions/*/<id>/summary.json`. | Messages result including error subtypes, `errors` and inline server tool results. |

## Integration checks

1. Add `tests/agents/<name>.json` with `session`, required `flags` and
   native `progress`, `success`, `error` event arrays. The fixture substitutes
   `$SID` and `$REPLY`. Include one tool, a final answer and an error
   containing `fixture failure`. Add provider-specific tests for session
   stores, model policy, malformed input and edge cases.
   Supply two valid IDs in `models` and the exact argument tokens in
   `modelArgs`, using `$MODEL` for the ID. If validation runs a CLI probe,
   include its `probeArgs` and `probeOutput`. Check model selection against
   native events when testing live. Runner's `agent.model` records the
   requested value even when the CLI resolves an alias or rejects it.
2. Run `make check`. The registry drives contract and stdio tests. Check
   diagnostics, MCP choices and model listing, first ask, poll, reconnect,
   continuation, immediate steering, current-turn search, previous turns,
   process status and TUI list data. Test a missing local executable too.
3. Check transports separately. Local agent pipelines use Bash, including
   Git Bash on Windows. SSH selects the destination and directory first,
   carries stdin to its CLI and renders locally. All modules support SSH
   turns. Native adoption and model listing inspect local stores only.
   Keep host and cwd fixed when continuing a remote Runner ID.
4. Run `make install` and test the installed payload in a fresh MCP client.
   Set `RUNNER_LIVE_AGENTS` as described in the README to check live recall
   and native ID stability. Also test duplicate adoption. Keep the provider's
   normal settings when isolating Runner tests. Changing `XDG_STATE_HOME` can change OpenCode's model.
   Record which cases used fixtures and which used authenticated accounts.
