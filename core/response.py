from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from .lifecycle import _TURN_RESULT, _run_is_terminal
from .logs import _count_lines, _number_lines, _read_all_lines
from .parsing import ParsedEvent, Section, _read_log_line
from .search import _detect_endpoints
from .session import _maybe_capture_agent_session
from .settings import BLOCKING_WAIT_SEC, DEFAULT_POLL_SEC, FILE_STDERR, FILE_STDOUT
from .storage import run_context
from .summary import _build_test_summary


def _build_status_response(
    *,
    meta: dict[str, Any],
    sections: list[Section],
    synth: dict[str, Any],
    events: list[ParsedEvent],
    new_events: list[ParsedEvent],
    cursor_line: int,
    new_cursor_line: int,
    new_stderr_count: int,
    rdir: Path,
    verbose: bool,
    turn: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct the agent-friendly status response (compact shape).

    `turn` is the sub-agent turn state from _settle_agent_turn /
    _agent_turn_state (None for regular runs). For a sub-agent run it, not
    the process, decides `terminal`, `result` and the poll hints: the reply
    is final the moment the backend emits it, while `state` / `exitCode`
    keep describing the backend process, which may still be shutting down.
    """
    # For agent-conversation runs (research_and_code_assistant_agent), lazily
    # extract the backend sessionId from stderr.log NDJSON and persist it to
    # meta.json on first capture. No-op for regular runs.
    meta = _maybe_capture_agent_session(rdir, meta)
    state = synth["state"]
    result = synth["result"]
    exit_code = synth["exitCode"]
    terminal = _run_is_terminal(synth, turn)
    if turn is not None:
        result = _TURN_RESULT.get(turn["turnState"])
    started_at = meta.get("startedAt", int(time.time()))
    ended_at = meta.get("endedAt")
    duration_sec = (ended_at if ended_at is not None else int(time.time())) - started_at

    # Identify failed/unknown/active
    failed_names = [s.name for s in sections if s.status == "failed"]
    unknown_names = [s.name for s in sections if s.status == "unknown"]
    active = next((s for s in sections if s.status == "running"), None)
    sections_done = sum(1 for s in sections if s.status in ("ok", "failed", "unknown"))

    # Last event time + stall calculation
    last_event_at = max((e.at for e in events), default=started_at)
    stalled_for_sec = max(0, int(time.time()) - last_event_at) if not terminal else 0

    # active section snapshot (one section, compact)
    active_state: dict[str, Any] | None = None
    if active is not None:
        active_state = {
            "name": active.name,
            "status": active.status,
            "durationSec": active.duration_sec,
        }
        if active.metrics:
            active_state["metrics"] = active.metrics
        if active.last_event_msg:
            active_state["lastEvent"] = active.last_event_msg

    # Adapter detection (e.g. go-test). Computed HERE, before the response is
    # assembled, because it gates how much raw structure we surface: for an
    # adapter run the normalized testSummary (built below) is the authoritative
    # view, so the raw per-package `recentlyChangedSections` list and the
    # per-package `delta.newEvents` stream -- which just re-state, package by
    # package, what testSummary already carries -- are suppressed unless the
    # caller asks for verbose. A green 93-package run thus collapses from
    # ~11k tokens of duplicated section events to a compact summary.
    parser_used = next(
        (str(e.payload["synth"]) for e in events if e.kind == "section_start" and e.payload.get("synth")),
        None,
    )
    recently_changed, delta = _event_delta(
        sections, new_events, cursor_line, new_cursor_line, parser_used, verbose
    )
    # fatalMsg: surface from any "fail" event
    fatal_msg: str | None = meta.get("fatalMsg")
    for ev in events:
        if ev.kind == "fail":
            fatal_msg = ev.payload.get("msg")
            break

    # The response, decision-fields-first. Fields that are conditionally
    # interesting (active/failed sections, fatal messages, stale signals)
    # are added below only when they carry information -- so a clean
    # success response stays compact and a failure response highlights
    # exactly the keys the agent should look at.
    response: dict[str, Any] = {
        "runId": meta["runId"],
        **run_context(rdir, meta),
        "name": meta.get("name", "run"),
        "pid": meta.get("pid"),
        "startedAt": meta.get("startedAt"),
        "state": state,
        "terminal": terminal,
        "result": result,
        "exitCode": exit_code,
        "durationSec": duration_sec,
        "lastEventAt": last_event_at,
        "sectionsDone": sections_done,
        "sectionsFailed": len(failed_names),
        "delta": delta,
    }
    # Conditionally-emitted fields. Each is added only when it's actually
    # informative for the agent. Keeps clean-success responses compact.
    # recentlyChangedSections: only when non-empty. For adapter runs this is
    # now failed-sections-only (non-verbose), so a green run omits it and a
    # red run highlights exactly the packages that changed to a bad state.
    if recently_changed:
        response["recentlyChangedSections"] = recently_changed
    if fatal_msg:
        response["fatalMsg"] = fatal_msg
    if stalled_for_sec > 0:
        response["stalledForSec"] = stalled_for_sec
    if active is not None:
        response["activeSection"] = active.name
        if active_state is not None:
            response["activeSectionState"] = active_state
    if failed_names:
        response["failedSections"] = failed_names
    # unknownSections is a real signal for an INSTRUMENTED (non-adapter) run:
    # a section still open at exit means a crashed script. For a streaming
    # ADAPTER run (pytest) it's a polling artifact -- every in-flight test
    # file reads as `unknown` until the final result line -- so listing all of
    # them (the whole suite, on every mid-run poll) is pure noise. The genuine
    # crash signal for adapter runs is testSummary.status + result + exitCode.
    if unknown_names and not parser_used:
        response["unknownSections"] = unknown_names
    # stderrCount: always emitted (it's useful even when 0 -- "no stderr"
    # is itself a signal). stderrNewCount: only when nonzero (delta).
    stderr_total = _count_lines(rdir / FILE_STDERR)
    response["stderrCount"] = stderr_total
    if new_stderr_count > 0 and new_stderr_count != stderr_total:
        response["stderrNewCount"] = new_stderr_count
    # pollAfterSec is omitted entirely when terminal -- no point recommending
    # a poll cadence for a finished run.
    poll_after = None if terminal else _suggest_poll_after(state, stalled_for_sec, len(new_events))
    if poll_after is not None:
        response["pollAfterSec"] = poll_after
    # Local runRoot is verbose-only -- agents should never need to read raw logs;
    # the structured tools cover everything. Available via verbose for debug.
    if verbose:
        response["runRoot"] = str(rdir)

    # Adapter-driven test summary. `parser_used` was detected earlier (it
    # gates the raw-section suppression above). When set, build the
    # normalized, failure-proportional testSummary -- the authoritative
    # surface for adapter runs. The raw per-package stream lives on disk for
    # runner_section / runner_grep.
    if parser_used:
        response["parserUsed"] = parser_used
        response["testSummary"] = _build_test_summary(
            run_id=meta["runId"],
            sections=sections,
            parser_used=parser_used,
            failed_names=failed_names,
        )

    _attach_turn(response, meta, terminal, turn)

    # Surface the agent's own description back so they can remember why
    # they started this run. Only emitted when set -- keeps responses
    # compact for runs without one.
    if meta.get("description"):
        response["description"] = meta["description"]

    # Surface restart history so the agent can see if a service has been
    # cycled. Only when nonzero so quiet runs stay compact.
    if meta.get("restartCount"):
        response["restartCount"] = meta["restartCount"]
        if meta.get("previousEndedAt"):
            response["previousRunEndedAt"] = meta["previousEndedAt"]

    # Detected endpoints (URLs / ports). Lets services advertise themselves
    # without the agent having to grep.
    endpoints = _detect_endpoints(rdir)
    if endpoints:
        response["endpoints"] = endpoints

    _attach_output(response, meta, rdir, terminal, parser_used, failed_names)

    if verbose:
        response["sections"] = [_section_to_dict(s, verbose=True) for s in sections]
        response["meta"] = meta

    return response


# Stdout sizing thresholds for non-adapter terminal responses.
#
# STDOUT_FULL_LINES: include the entire stdout when it fits under this
#   line count. The whole point: agents put their actual operational
#   output anywhere in the cmd (start, middle, after a `&& tail logs`
#   suffix), and a trailing tail-only view often misses the part the
#   agent cares about. For typical build/test/install runs this fits
#   comfortably.
# STDOUT_HEAD_LINES + STDOUT_TAIL_LINES: when output is too large,
#   surface both the head (the cmd's prelude / setup output) and the
#   tail (final status / errors). The middle is reachable via
#   runner_grep, runner_section, or runner_status with `since`.
# STDOUT_MAX_LINES_HARD_CAP: bound _read_all_lines so a runaway log
#   can't load gigabytes into memory; lines beyond this aren't read.
STDOUT_FULL_LINES = 400


STDOUT_HEAD_LINES = 80


STDOUT_TAIL_LINES = 80


STDOUT_MAX_LINES_HARD_CAP = 50000


# Patterns that often signal a problem even when exit code is 0. Tight
# regex -- we want low false-positive rate. The scan runs on terminal-run
# stdout+stderr and surfaces a count + sample if anything matches.
_WARNING_REGEXES = [
    re.compile(r"^\s*ERROR\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*error:", re.MULTILINE),
    re.compile(r"^\s*FAIL\b"),
    re.compile(r"^\s*FAILED\b"),
    re.compile(r"^\s*FATAL\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*panic:"),
    re.compile(r"^\s*Traceback "),
    re.compile(r"connection refused", re.IGNORECASE),
]


_WARNING_SAMPLE = 5  # surface up to this many matching lines verbatim


_WARNING_SCAN_BYTES = 1024 * 1024  # cap stdout/stderr scan to 1 MB each


def _scan_for_warnings(rdir: Path) -> dict[str, Any] | None:
    """Scan stdout + stderr for error-shaped lines.

    Returns None if nothing concerning was found; otherwise a dict with
    `count`, `sample` (up to _WARNING_SAMPLE matching lines, with stream
    + lineNo), and a `hint` directing the agent to runner_grep for the
    full picture.

    The point: even when exit code is 0, an agent should not blindly
    trust `result: "success"` if a script tolerated failures. Many real
    builds (e.g. `make reinstall` with optional seeding steps) report
    success at the make level while individual steps logged ERRORs.
    """
    found: list[dict[str, Any]] = []
    total = 0
    for stream_name, path in (("stdout", rdir / FILE_STDOUT), ("stderr", rdir / FILE_STDERR)):
        if not path.exists():
            continue
        try:
            size = path.stat().st_size
            with path.open("r", encoding="utf-8", errors="replace") as f:
                if size > _WARNING_SCAN_BYTES:
                    f.seek(size - _WARNING_SCAN_BYTES)
                    f.readline()  # skip partial line
                for i, line in enumerate(f, start=1):
                    line = _read_log_line(line)
                    for rx in _WARNING_REGEXES:
                        if rx.search(line):
                            total += 1
                            if len(found) < _WARNING_SAMPLE:
                                found.append(
                                    {
                                        "stream": stream_name,
                                        "lineNo": i,
                                        "line": line[:200],  # cap each line
                                    }
                                )
                            break
        except OSError:
            continue
    if not found:
        return None
    return {
        "count": total,
        "sample": found,
        "hint": (
            "Output contains ERROR / FAIL / panic / fatal lines even though "
            "exit code may be 0. Use runner_grep with the same patterns or "
            "inspect stdoutTail / runRoot to confirm the run actually did "
            "what you wanted."
        ),
    }


def _attach_still_running(response: dict[str, Any], meta: dict[str, Any]) -> None:
    """Attach the standard 'still running, just call X again' fields to
    a status response. Used by both the runner_start blocking return
    path and runner_status's own auto-wait path so the agent sees the
    same protocol regardless of which tool surfaced it.

    The followUp message points at the right poll tool: sub-agent runs
    poll via research_and_code_assistant_agent (with just runId, no
    ask); everything else polls via runner_status.
    """
    response["stillRunning"] = True
    response["blockingWaitSec"] = BLOCKING_WAIT_SEC
    run_id = meta.get("runId")
    if meta.get("agentRuntime"):
        response["followUp"] = (
            f"The {BLOCKING_WAIT_SEC}s wait window elapsed; the sub-agent "
            f"turn is STILL ACTIVE (NOT killed). Call "
            f"research_and_code_assistant_agent with just runId={run_id!r} "
            f"(no ask) to keep waiting for the response -- it auto-waits "
            f"another {BLOCKING_WAIT_SEC}s and returns finalReply when "
            f"ready. Repeat until terminal:true. Use runner_kill to abort."
        )
    else:
        response["followUp"] = (
            f"The {BLOCKING_WAIT_SEC}s wait window elapsed; the run is STILL ACTIVE "
            f"(NOT killed). Just call runner_status with runId={run_id!r} "
            f"again -- it will automatically wait another {BLOCKING_WAIT_SEC}s for "
            f"this blocking run. Repeat until terminal:true. Use runner_kill to abort."
        )


def _suggest_poll_after(state: str, stalled_for_sec: int, new_event_count: int) -> int | None:
    """Heuristic poll cadence:
    - terminal: None (no point polling; field is omitted from response)
    - active + busy: 5s
    - active + quiet: 15s
    - stalled long: 30s (something's wrong; let agent decide to investigate)
    """
    if state == "exited":
        return None
    if stalled_for_sec > 60:
        return 30
    if new_event_count > 5:
        return 5
    return DEFAULT_POLL_SEC


def _section_to_dict(sec: Section, *, verbose: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "name": sec.name,
        "status": sec.status,
        "durationSec": sec.duration_sec,
        "startedAt": sec.started_at,
        "endedAt": sec.ended_at,
    }
    if sec.exit_code is not None:
        d["exitCode"] = sec.exit_code
    if sec.reason:
        d["reason"] = sec.reason
    if sec.metrics:
        d["metrics"] = sec.metrics
    if verbose:
        d["lineStart"] = sec.line_start
        d["lineEnd"] = sec.line_end
        d["events"] = sec.events
    elif sec.last_event_msg:
        d["lastEvent"] = sec.last_event_msg
    return d


def _attach_turn(response, meta, terminal, turn):
    # Sub-agent conversation summary -- present only for runs spawned via
    # research_and_code_assistant_agent. The caller never has to look at
    # the backend sessionId; it just keeps using runId across turns.
    # This block exists so the agent can confirm which backend, what the
    # last reason was (stop / tool-calls / etc.), and how many turns deep
    # the conversation is at a glance.
    agent_summary = meta.get("_agentSummary")
    if agent_summary:
        response["agent"] = {
            "runtime": agent_summary["runtime"],
            "turn": agent_summary.get("turnCount", 1),
        }
        if meta.get("agentContextReset"):
            response["agent"]["contextReset"] = meta["agentContextReset"]
        if agent_summary.get("sessionId"):
            response["agent"]["backendSessionId"] = agent_summary["sessionId"]
    # Compact agent-mode view: when a sub-agent backend rendered this run,
    # replace the normal verbose stdout/stderr dump with a per-backend
    # synthesized compact view. The verbose transcript is still on disk
    # (stdout.log) for runner_grep / runner_section drill-down -- we just
    # stop pushing it through the response by default because a typical
    # multi-tool turn produces ~700 lines of rendered transcript that
    # eats the caller's context window for no good reason. The compact
    # view: each text reply in full, plus one-line summaries per tool
    # call ("[tool: bash] description -> 142 lines (ok)").
    #
    # When the turn is still running, the compact view also surfaces a
    # currentActivity block (most recent tool + status + tokens + duration)
    # so the caller knows what the sub-agent is doing without dumping
    # partial transcript bytes.
    #
    # Each agent backend implements its own compact_view() because event
    # shapes are backend-specific (opencode NDJSON looks nothing like
    # what claude or other backends produce).
    #
    # The view was read once, by _agent_turn_state, together with the turn
    # state that shaped `terminal` above -- so the two can never disagree.
    agent_compact: dict[str, Any] | None = turn["view"] if turn is not None else None
    if turn is not None:
        agent_block = response.setdefault("agent", {"runtime": meta["agentRuntime"]})
        agent_block["turnState"] = turn["turnState"]
        if terminal and turn["processAlive"]:
            # Truthful about the process without leaving the caller in
            # doubt: `state` still says running, and that is not a reason
            # to poll.
            agent_block["processAlive"] = True
            agent_block["processNote"] = (
                "The turn's outcome is final; the backend process is still "
                "shutting down, which is why state is not 'exited' yet. Do "
                "not poll for it. A new ask on this runId replaces it."
            )
        if agent_compact:
            # Refresh the agent block's progress fields with the freshly
            # computed values (the extract() summary above is good for
            # cross-call persistence but compact_view sees the latest
            # state on each call).
            if "agent" not in response:
                response["agent"] = {"runtime": meta["agentRuntime"]}
            if agent_compact.get("tokensSoFar") is not None:
                response["agent"]["tokensSoFar"] = agent_compact["tokensSoFar"]
                response["agent"]["lastTokens"] = agent_compact["tokensSoFar"]
            if agent_compact.get("lastReason"):
                response["agent"]["lastReason"] = agent_compact["lastReason"]
            if agent_compact.get("toolCallCount"):
                response["agent"]["toolCallCount"] = agent_compact["toolCallCount"]
            if agent_compact.get("turnDurationSec") is not None:
                response["agent"]["turnDurationSec"] = agent_compact["turnDurationSec"]

            # TERMINAL: surface the focused final reply at the top level.
            # This is what the caller actually wants -- the sub-agent's
            # answer in full, NOT a tool-by-tool replay. The full rendered
            # transcript stays on disk for runner_grep / runner_section.
            #
            # IN-FLIGHT: surface the progress block (currentActivity +
            # recentToolCalls) so the caller can see what's happening
            # without streaming the whole thing.
            fr = agent_compact.get("finalReply")
            if fr:
                response["finalReply"] = {
                    "text": fr.get("text", ""),
                    "totalToolCalls": fr.get("totalToolCalls", 0),
                }
                if fr.get("totalTokens") is not None:
                    response["finalReply"]["totalTokens"] = fr["totalTokens"]
                if fr.get("recentToolCalls"):
                    response["finalReply"]["recentToolCalls"] = fr["recentToolCalls"]
                if fr.get("backendErrors"):
                    response["finalReply"]["backendErrors"] = fr["backendErrors"]
                # Note where the full transcript lives. Single hint, not
                # the per-call hint storm that lived in the old design.
                response["transcriptHint"] = (
                    "finalReply.text is the sub-agent's complete answer. "
                    "Full rendered transcript with every tool input/output "
                    "is on disk at stdout.log -- use runner_grep or "
                    "runner_section for specific detail."
                )

            pg = agent_compact.get("progress")
            if pg:
                if pg.get("currentActivity"):
                    response["agent"]["currentActivity"] = pg["currentActivity"]
                if pg.get("recentToolCalls"):
                    response["agent"]["recentToolCalls"] = pg["recentToolCalls"]
                if pg.get("backendErrors"):
                    response["agent"]["backendErrors"] = pg["backendErrors"]
                if pg.get("lastReason"):
                    response["agent"]["lastReason"] = pg["lastReason"]

            # INTERRUPTED: the wrapping process exited but the turn never
            # reached reason=stop, and the NDJSON has a backend error event
            # (rate limit, API outage, etc.). Surface it explicitly so the
            # caller doesn't see "terminal but no reply" and poll-bomb.
            # The hint tells them to dispatch 'continue' on the same runId
            # -- opencode preserves session state across LLM errors so the
            # sub-agent picks up where it left off.
            interrupted = agent_compact.get("interrupted")
            if interrupted:
                response["agent"]["interrupted"] = True
                response["agent"]["interruptReason"] = interrupted.get("reason", "")
                if interrupted.get("code"):
                    response["agent"]["interruptCode"] = interrupted["code"]
                if interrupted.get("kind"):
                    response["agent"]["interruptKind"] = interrupted["kind"]
                response["followUp"] = (
                    f"Sub-agent turn was interrupted by a backend error "
                    f"({interrupted.get('reason')!r}, code={interrupted.get('code')!r}). "
                    f"The conversation state is preserved. To resume, dispatch "
                    f"another turn on the SAME runId with ask='continue' (or "
                    f"any follow-up prompt) -- the sub-agent will pick up "
                    f"where it left off. Do NOT poll for this turn's reply; "
                    f"there isn't one."
                )
                # `result` is already "interrupted" (see _TURN_RESULT), so
                # the caller's checks for `result === "success"` don't
                # fire on an incomplete turn.


def _attach_output(response, meta, rdir, terminal, parser_used, failed_names):
    # stdout surfacing: for non-adapter terminal runs (plain build/make
    # commands, scripts without runnerlog markers), give the agent the
    # actual output -- not just a trailing tail. Agents commonly stuff
    # multi-step cmds (e.g. `cd && cmd && tail logs`) where the operation's
    # own output sits in the MIDDLE of the captured stdout, so a tail-only
    # view often misses the part the agent cares about.
    #
    # Sizing strategy (output is always line-numbered as `<lineNo>: <text>`
    # so the agent can see exactly what it has and where the gaps are):
    #   - Small output (<= STDOUT_FULL_LINES): include the entire stdout
    #     as `stdout`, line-numbered. The agent sees everything.
    #   - Larger output: include `stdoutHead` + a literal `... <N lines
    #     omitted> ...` marker line + `stdoutTail`, all line-numbered.
    #     The omission gap is unmistakable. Use runner_grep or
    #     runner_status `since: <lineNo>` to fetch arbitrary windows.
    #
    # Adapter-driven runs (e.g. go-test) already surface structured
    # decision data via testSummary / failedSections / etc., so the raw
    # stdout is omitted from the response unless verbose is set.
    #
    # Agent-mode runs are also skipped here: the compact agent view above
    # already supplies `transcript` (text + 1-line tool summaries) which
    # replaces the multi-hundred-line rendered stdout for context safety.
    # The full transcript lives on disk for runner_grep / runner_section.
    is_agent_run = bool(meta.get("agentRuntime"))
    if terminal and not parser_used and not is_agent_run:
        all_stdout = _read_all_lines(rdir / FILE_STDOUT, STDOUT_MAX_LINES_HARD_CAP)
        if all_stdout:
            total = len(all_stdout)
            response["stdoutTotalLines"] = total
            if total <= STDOUT_FULL_LINES:
                response["stdout"] = _number_lines(all_stdout, 1)
            else:
                head_count = STDOUT_HEAD_LINES
                tail_count = STDOUT_TAIL_LINES
                head_lines = all_stdout[:head_count]
                tail_lines = all_stdout[-tail_count:]
                omitted = total - head_count - tail_count
                tail_start_lineno = total - tail_count + 1
                # Single combined `stdout` block with a clear gap marker so
                # the agent never confuses a head+tail view for a continuous
                # one. Each line is prefixed with its file lineNo.
                response["stdout"] = (
                    _number_lines(head_lines, 1)
                    + [
                        f"... <{omitted} lines omitted; lines {head_count + 1}..{tail_start_lineno - 1}> ..."
                    ]
                    + _number_lines(tail_lines, tail_start_lineno)
                )
                response["stdoutOmittedLines"] = omitted
                response["stdoutOmittedRange"] = {
                    "fromLine": head_count + 1,
                    "toLine": tail_start_lineno - 1,
                }
                response["stdoutHint"] = (
                    f"Output too large for full inclusion ({total} lines). "
                    f"Lines 1..{head_count} and {tail_start_lineno}..{total} are shown above; "
                    f"the {omitted}-line middle was elided. Use runner_grep for specific patterns "
                    "or runner_status with `since: <lineNo>` to see arbitrary windows."
                )

    # stderr surfacing: same model as stdout. Surface FULL content when small,
    # otherwise line-numbered head+tail with an explicit gap marker. Applied
    # on every terminal run (not just failures) because tools commonly write
    # warnings/diagnostics to stderr even on success.
    #
    # Agent-mode skip: stderr.log for sub-agent runs is mostly raw NDJSON
    # (sometimes ~70KB+) that the caller doesn't want dumped into context.
    # If the backend wrote any real error text (e.g. "Session not found"),
    # the compact view above already captured it into the transcript.
    if terminal and not is_agent_run:
        all_stderr = _read_all_lines(rdir / FILE_STDERR, STDOUT_MAX_LINES_HARD_CAP)
        if all_stderr:
            stot = len(all_stderr)
            if stot <= STDOUT_FULL_LINES:
                response["stderr"] = _number_lines(all_stderr, 1)
            else:
                hc = STDOUT_HEAD_LINES
                tc = STDOUT_TAIL_LINES
                head_lines = all_stderr[:hc]
                tail_lines = all_stderr[-tc:]
                omitted = stot - hc - tc
                tail_start_lineno = stot - tc + 1
                response["stderr"] = (
                    _number_lines(head_lines, 1)
                    + [f"... <{omitted} lines omitted; lines {hc + 1}..{tail_start_lineno - 1}> ..."]
                    + _number_lines(tail_lines, tail_start_lineno)
                )
                response["stderrOmittedLines"] = omitted
                response["stderrOmittedRange"] = {
                    "fromLine": hc + 1,
                    "toLine": tail_start_lineno - 1,
                }
                response["stderrHint"] = (
                    f"stderr too large for full inclusion ({stot} lines). "
                    f"Lines 1..{hc} and {tail_start_lineno}..{stot} are shown above; "
                    f"the {omitted}-line middle was elided. Use runner_grep "
                    f"`stream: stderr` for specific patterns."
                )

    # Warning scan: even when exitCode == 0, output may contain ERROR/FAIL
    # lines from sub-processes (a common pattern in shell scripts that
    # tolerate partial failures). Surface a warning count + sample so the
    # agent doesn't trust a green result when stdout/stderr are screaming.
    # Cheap O(n) scan; bounded to terminal runs only.
    #
    # Agent-mode skip: a sub-agent's tool outputs (`go test`, grep, etc.)
    # routinely contain words like FAIL and panic as data. Scanning them
    # for "warnings" produces noise without signal.
    #
    # Adapter-failure skip: when an adapter (go-test) already produced a
    # structured testSummary.failures[] -- each failing test with its
    # assertion detail inlined -- the warning scan just re-surfaces those
    # same "FAIL"/"Error:" lines raw and tab-escaped. That's pure
    # duplication of what the agent already has cleanly. We still scan
    # adapter runs that exited GREEN (the "don't trust a green result"
    # case: error-shaped lines with a 0 exit still warrant a heads-up).
    adapter_failure = bool(parser_used) and bool(failed_names)
    if terminal and not is_agent_run and not adapter_failure:
        warnings = _scan_for_warnings(rdir)
        if warnings:
            response["warnings"] = warnings


def _event_delta(sections, new_events, cursor_line, new_cursor_line, parser_used, verbose):
    # For adapter runs the normalized testSummary is the surface; suppress the
    # raw section/event duplication unless verbose. Non-adapter runs keep the
    # delta stream (it's their only structured progress signal).
    suppress_raw_for_adapter = bool(parser_used) and not verbose

    # recently changed sections: those whose section_end appeared after cursor.
    # For adapter runs, only surface sections that FAILED (passing packages are
    # already counted in testSummary.packages); the full list is verbose-only.
    recently_changed = []
    if not suppress_raw_for_adapter:
        for sec in sections:
            if sec.line_end is not None and sec.line_end > cursor_line:
                entry = {
                    "name": sec.name,
                    "status": sec.status,
                    "durationSec": sec.duration_sec,
                }
                if sec.exit_code is not None:
                    entry["exitCode"] = sec.exit_code
                if sec.reason:
                    entry["reason"] = sec.reason
                if sec.metrics:
                    entry["metrics"] = sec.metrics
                recently_changed.append(entry)
    else:
        # Adapter run, non-verbose: keep only failed sections here so a red
        # run still shows what changed without the all-green package dump.
        # NOTE: only FAILED sections here. A streaming adapter (pytest) that
        # hasn't seen its result line yet closes every in-flight file as
        # `unknown` on each mid-run poll -- that's a polling artifact, not a
        # signal, and including it dumped the entire suite (47 files x3) into
        # a running-status response. The real "did it crash" signal for
        # adapter runs lives in testSummary.status + result + exitCode.
        for sec in sections:
            if sec.line_end is not None and sec.line_end > cursor_line and sec.status == "failed":
                entry = {
                    "name": sec.name,
                    "status": sec.status,
                    "durationSec": sec.duration_sec,
                }
                if sec.reason:
                    entry["reason"] = sec.reason
                recently_changed.append(entry)

    # delta.newEvents: tagged with kind+section+at+msg.
    #
    # CRITICAL: adapter-driven runs (e.g. go test with hundreds of tests) can
    # produce one event per test AND a section_start/metric/section_end triplet
    # per package. We compact this for the agent:
    #
    #   - For adapter runs (non-verbose), suppress the ok/passing section
    #     boundary + metric events entirely -- testSummary carries the totals.
    #     Only failing-test events and failed-section boundaries survive.
    #   - Always suppress passing/skipping per-test events (kept: failing
    #     tests, failure-detail lines).
    #   - Aggregate suppressed counts into delta.suppressed* so the agent
    #     knows what was hidden (and can ask for verbose if needed).
    #   - Cap the surviving event list so even a non-adapter pathological
    #     run can't blow out the agent's context.
    DELTA_EVENT_CAP = 200 if not verbose else 2000
    delta_events: list[dict[str, Any]] = []
    suppressed_pass = suppressed_skip = 0
    suppressed_section_events = 0
    suppressed_detail_events = 0
    truncated_events = 0
    last_delivered = cursor_line
    split_line = False
    # Some adapters emit whole files at once. Page their deltas in source
    # order, keeping section construction in the original adapter order.
    if len(new_events) > DELTA_EVENT_CAP and parser_used:
        new_events = sorted(new_events, key=lambda event: event.line_no)
    for ev in new_events:
        # Filter passing/skipping test events from adapters when not verbose
        if (
            not verbose
            and ev.kind == "event"
            and ev.payload.get("status") in ("pass", "skip")
            and ev.payload.get("test")
        ):
            if ev.payload.get("status") == "pass":
                suppressed_pass += 1
            else:
                suppressed_skip += 1
            continue
        # For adapter runs (non-verbose), drop the raw failure-DETAIL lines
        # (assertion text) from the delta stream: testSummary.failures[] now
        # carries them cleaned + attributed per test, so streaming each
        # Error/Error Trace/expected/actual line here is pure duplication.
        # The `FAIL <test>` summary events are kept (a cheap at-a-glance
        # signal); only the multi-line detail is elided.
        if suppress_raw_for_adapter and ev.kind == "event" and ev.payload.get("kind") == "failure-detail":
            suppressed_detail_events += 1
            continue
        # For adapter runs (non-verbose), drop ok/section-boundary + metric
        # events -- they only re-state testSummary. Keep ONLY failed-section
        # boundaries. `unknown` section_ends are suppressed too: a streaming
        # adapter (pytest) re-closes every in-flight file as `unknown` on each
        # mid-run poll, which would otherwise flood the delta with one event
        # per test file on every poll of a running suite.
        if suppress_raw_for_adapter:
            if ev.kind == "metric":
                suppressed_section_events += 1
                continue
            if ev.kind in ("section_start", "section_end"):
                status_val = ev.payload.get("status")
                if ev.kind == "section_start" or status_val != "failed":
                    suppressed_section_events += 1
                    continue
        if len(delta_events) >= DELTA_EVENT_CAP:
            truncated_events += 1
            split_line |= ev.line_no == last_delivered
            continue
        entry: dict[str, Any] = {
            "kind": ev.kind,
            "at": ev.at,
        }
        if ev.section:
            entry["section"] = ev.section
        if ev.kind == "event":
            entry["msg"] = ev.payload.get("msg", "")
            # Tag failing test events so agents can spot them at a glance
            if ev.payload.get("status") == "fail" and ev.payload.get("test"):
                entry["test"] = ev.payload["test"]
                entry["status"] = "fail"
        elif ev.kind == "section_end":
            if "exit" in ev.payload:
                entry["exit"] = ev.payload["exit"]
            if "status" in ev.payload:
                entry["status"] = ev.payload["status"]
        elif ev.kind == "metric":
            entry["kv"] = {k: v for k, v in ev.payload.items() if k not in ("v", "section", "ts")}
        elif ev.kind == "fail":
            entry["msg"] = ev.payload.get("msg", "")
        if verbose:
            entry["lineNo"] = ev.line_no
            entry["raw"] = ev.payload
        delta_events.append(entry)
        last_delivered = ev.line_no

    return recently_changed, {
        "cursor": last_delivered if truncated_events else new_cursor_line,
        "since": cursor_line,
        "newEvents": delta_events,
        "newEventCount": len(delta_events),
        **(
            {
                "suppressedTestEvents": {
                    "passed": suppressed_pass,
                    "skipped": suppressed_skip,
                    "hint": "Per-test pass/skip events hidden to keep response compact. Pass verbose:true to see them, or call runner_section to drill into a package.",
                }
            }
            if (suppressed_pass + suppressed_skip) > 0
            else {}
        ),
        **(
            {
                "suppressedSectionEvents": suppressed_section_events,
                "suppressedSectionHint": "Passing-package section/metric events hidden; testSummary carries the totals. Pass verbose:true for the raw per-package stream.",
            }
            if suppressed_section_events > 0
            else {}
        ),
        **(
            {
                "suppressedDetailEvents": suppressed_detail_events,
                "suppressedDetailHint": "Raw assertion-detail lines hidden; the same detail is inlined + attributed per test in testSummary.failures[]. Pass verbose:true for the raw stream.",
            }
            if suppressed_detail_events > 0
            else {}
        ),
        **(
            {
                "truncatedEvents": truncated_events,
                "truncatedHint": (
                    f"Multiple events share line {last_delivered}. Use runner_section for omitted details on that line. "
                    if split_line
                    else ""
                )
                + f"Pass since={last_delivered} to runner_status for later lines.",
            }
            if truncated_events > 0
            else {}
        ),
    }
