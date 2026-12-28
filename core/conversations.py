from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from . import remote
from .config import remote_host
from .identity import AGENT, PREFIX
from .lifecycle import stop_process
from .logs import _count_lines
from .polling import _block_until_terminal
from .session import _maybe_capture_agent_session, extract_session_id
from .settings import (
    _AGENTS_DIR,
    FILE_META,
    FILE_STDERR,
    FILE_STDOUT,
    FILE_TRACKER,
    IS_WINDOWS,
    _agents_module,
    _win,
)
from .storage import (
    _atomic_write_json,
    _is_runner_run_id,
    _read_json,
    _resolve_run_dir,
    check_cwd,
    find_run_root,
    gen_run_id,
    project_root,
    publish_run,
    resolve_entry,
    run_context,
    run_dir,
    run_lock,
)
from .supervisor import _spawn_into


def _find_run_wrapping_session(run_root: Path, runtime_name: str, session_id: str) -> Path | None:
    """Scan run_root for a runner run already wrapping this backend session.

    Used by the adoption codepath in cmd_agent: if the agent passes a
    backend session id but runner already has a runId wrapping it (from a
    previous successful adoption or first-turn capture), we point them at
    that existing runId rather than create a parallel duplicate. Two
    runner runs claiming the same backend session is a footgun -- each
    turn could steer the same session from a different log.
    """
    if not run_root.exists():
        return None
    for entry in sorted(run_root.iterdir()):
        resolved = resolve_entry(entry)
        if resolved is None:
            continue
        d, meta = resolved
        if meta.get("remote") or meta.get("agentRuntime") != runtime_name:
            continue
        if meta.get("agentSessionId") == session_id:
            return d
        # The session id may not have been persisted yet (lazy capture);
        # check the backend stderr/NDJSON via the runtime's extractor.
        agents = _agents_module()
        if agents is None:
            continue
        runtime = agents.get(runtime_name)
        if runtime is None:
            continue
        try:
            info = runtime.extract(d) or {}
        except Exception:
            info = {}
        if info.get("sessionId") == session_id:
            return d
    return None


def _session_project_dir(runtime: Any, session_id: str | None, cwd: str | None) -> str | None:
    """The directory a backend session belongs to, or None when unknown.

    Used by continuation turns so they spawn where the session lives.
    None (no session id yet, no find_session hook, session not found, or
    lookup failure) uses an explicit cwd, then the conversation's recorded cwd.
    """
    finder = getattr(runtime, "find_session", None)
    if not session_id or finder is None:
        return None
    try:
        info = finder(session_id, cwd) or {}
    except Exception:
        return None
    project_dir = info.get("projectDir")
    return project_dir if isinstance(project_dir, str) and project_dir else None


def _resolve_session_adoption(
    agents: Any,
    session_id: str,
    requested_runtime: str | None,
    cwd: str,
) -> dict[str, Any]:
    """Decide which backend runtime should adopt `session_id`.

    After runner run lookup misses, ask each eligible plugin to match the
    ID shape and verify the session in its own store. UUIDs can overlap.

    Returns {"runtime": name, "projectDir": str|None} on success
    (projectDir set only when the backend must run in another
    directory), or {"error": ..., ...} when nothing claims the id.
    """
    names = [requested_runtime] if requested_runtime else agents.names()
    verified: list[dict[str, Any]] = []
    detail: list[str] = []
    for name in names:
        rt = agents.get(name)
        if rt is None:
            continue
        looks = getattr(rt, "looks_like_session_id", None)
        if looks is None or not looks(session_id):
            detail.append(f"{name}: id shape not recognized")
            continue
        finder = getattr(rt, "find_session", None)
        if finder is None:
            detail.append(f"{name}: session adoption unsupported")
            continue
        try:
            info = finder(session_id, cwd) or None
        except Exception:
            info = None
        if info is None:
            detail.append(f"{name}: no session transcript on disk")
            continue
        project_dir = info.get("projectDir")
        verified.append(
            {
                "runtime": name,
                "projectDir": None if info.get("sameProject") else project_dir,
            }
        )
    if len(verified) == 1:
        return verified[0]
    if len(verified) > 1:
        matches = [match["runtime"] for match in verified]
        return {
            "error": (
                f"session id {session_id!r} exists in more than one agent backend: {', '.join(matches)}"
            ),
            "matches": matches,
            "hint": "repeat the request with an explicit agent value",
        }
    return {
        "error": (
            f"{session_id!r} is neither a known runner runId nor a "
            f"backend session id that any agent runtime recognizes"
        ),
        "detail": detail or None,
        "hint": (
            "runner runIds come from a previous "
            f"{AGENT} response (see "
            f"{PREFIX}_list). For an external session, use its full ID "
            "and check that its local transcript is available."
        ),
    }


FILE_BACKEND_PROMPT = "prompt.backend.md"


def _write_turn_prompts(rdir: Path, ask: str, turn_count: int, agents: Any) -> Path:
    """Write this turn's prompt files and return the one the backend reads.

    prompt.md always holds the caller's exact ask. On the first turn of a
    conversation (fresh or adopted) the backend instead reads
    prompt.backend.md: the ask prefixed with the sub-agent note, so the
    backend knows it is a sub-agent. Later turns already have that note in
    session context and read prompt.md directly; a stale first-turn
    prompt.backend.md is removed so the run dir never suggests otherwise.
    """
    prompt_path = rdir / "prompt.md"
    prompt_path.write_text(ask, encoding="utf-8")
    backend_path = rdir / FILE_BACKEND_PROMPT
    framer = getattr(agents, "frame_first_turn", None)
    if turn_count == 1 and framer is not None:
        backend_path.write_text(framer(ask), encoding="utf-8")
        return backend_path
    try:
        backend_path.unlink()
    except OSError:
        pass
    return prompt_path


def cmd_agent(args: argparse.Namespace) -> int:
    """Start, continue, adopt, or poll a sub-agent conversation.

    A runner UUID identifies an existing conversation first. Otherwise
    delegate external ID matching and transcript verification to plugins.
    A missing prompt on an existing run means poll without a new turn.
    """
    agents = _agents_module()
    if agents is None:
        print(
            json.dumps(
                {
                    "error": "agent runtimes unavailable: lib/agents package not importable",
                    "hint": f"ensure {_AGENTS_DIR}/agents/__init__.py exists (re-run the installer)",
                }
            ),
            file=sys.stderr,
        )
        return 1
    # The runtime the caller EXPLICITLY asked for (None when omitted).
    # Kept separate from the effective runtime_name because a
    # continuation inherits the run's own backend from meta.agentRuntime
    # -- callers shouldn't need to repeat `agent` on every turn.
    requested_runtime = (getattr(args, "agent", None) or "").strip() or None
    runtime_name = requested_runtime or agents.DEFAULT_AGENT
    runtime = agents.get(runtime_name)
    if runtime is None:
        available = agents.names() if hasattr(agents, "names") else []
        print(
            json.dumps(
                {
                    "error": f"unknown agent runtime: {runtime_name!r}",
                    "available": available,
                }
            ),
            file=sys.stderr,
        )
        return 2

    raw_run_id = getattr(args, "run_id", None)
    ask_text = getattr(args, "ask", None)
    alias = getattr(args, "remote_host", None)
    lookup_cwd = None if alias is not None else getattr(args, "cwd", None)

    # Mode 4: POLL. --run-id without --ask = "pull for response on the
    # existing run." Skip all spawn logic and jump to the standard
    # block-poll loop on the existing rdir.
    if raw_run_id and not ask_text:
        if not _is_runner_run_id(raw_run_id):
            print(
                json.dumps(
                    {
                        "error": f"polling mode requires a runner runId; got {raw_run_id!r}. "
                        f"To adopt a backend session, also pass --ask with a prompt.",
                    }
                ),
                file=sys.stderr,
            )
            return 2
        resolve_ns = argparse.Namespace(run_id=raw_run_id, cwd=lookup_cwd)
        rdir = _resolve_run_dir(resolve_ns)
        if rdir is None:
            return 1
        meta_existing = _read_json(rdir / FILE_META, default={}) or {}
        if not meta_existing.get("agentRuntime"):
            print(
                json.dumps(
                    {
                        "error": f"run {raw_run_id} is not a sub-agent run "
                        f"(meta.agentRuntime is not set); use {PREFIX}_status to "
                        f"poll regular runs.",
                    }
                ),
                file=sys.stderr,
            )
            return 1
        return _block_until_terminal(rdir, args)

    if not ask_text:
        print(
            json.dumps(
                {
                    "error": "either --ask (to send a turn) or --run-id alone (to poll for the response) is required",
                }
            ),
            file=sys.stderr,
        )
        return 2

    origin = find_run_root()

    # Resolve mode: new / continuation / adoption
    rdir: Path | None = None
    meta: dict[str, Any] = {}
    adopting_session_id: str | None = None
    adopt_cwd: str | None = None
    raw_run_id = getattr(args, "run_id", None)
    if raw_run_id:
        if _is_runner_run_id(raw_run_id):
            # A backend ID can also be a UUIDv7. Prefer an existing
            # runner run, then let the plugins check their own stores.
            resolve_ns = argparse.Namespace(run_id=raw_run_id, cwd=lookup_cwd)
            rdir = _resolve_run_dir(resolve_ns, quiet=True)
        if rdir is not None:
            meta = _read_json(rdir / FILE_META, default={}) or {}
            if meta.get("agentRuntime"):
                if requested_runtime and meta["agentRuntime"] != requested_runtime:
                    print(
                        json.dumps(
                            {
                                "error": f"run {raw_run_id} is a {meta['agentRuntime']} conversation, "
                                f"cannot continue with {requested_runtime}",
                            }
                        ),
                        file=sys.stderr,
                    )
                    return 1
                # No explicit --agent (or it matches): continue on the
                # backend the conversation started with.
                runtime_name = meta["agentRuntime"]
                runtime = agents.get(runtime_name)
                if runtime is None:
                    available = agents.names() if hasattr(agents, "names") else []
                    print(
                        json.dumps(
                            {
                                "error": f"run {raw_run_id} uses agent runtime "
                                f"{runtime_name!r}, which is not available",
                                "available": available,
                            }
                        ),
                        file=sys.stderr,
                    )
                    return 1
        else:
            if alias is not None:
                raise ValueError("Continue a remote agent with its local Runner runId")
            # Mode 3: adoption. Treat raw_run_id as a backend session id
            # and ask the runtimes which one recognizes it.
            resolved = _resolve_session_adoption(
                agents, raw_run_id, requested_runtime, getattr(args, "cwd", None) or os.getcwd()
            )
            if "error" in resolved:
                print(json.dumps(resolved), file=sys.stderr)
                return 1
            runtime_name = resolved["runtime"]
            runtime = agents.get(runtime_name)
            adopt_cwd = resolved.get("projectDir")
            # Check if runner already wraps it; if so, redirect.
            existing = _find_run_wrapping_session(origin, runtime_name, raw_run_id)
            destination = project_root(Path(adopt_cwd or args.cwd or "."))
            if existing is None and destination != origin:
                existing = _find_run_wrapping_session(destination, runtime_name, raw_run_id)
            if existing is not None:
                existing_meta = _read_json(existing / FILE_META, default={}) or {}
                print(
                    json.dumps(
                        {
                            "error": f"backend session {raw_run_id!r} is already wrapped by "
                            f"runner run {existing_meta.get('runId')}",
                            **run_context(existing, existing_meta, origin),
                            "existingRunId": existing_meta.get("runId"),
                            "hint": f"use runId {existing_meta.get('runId')!r} to continue this conversation",
                        }
                    ),
                    file=sys.stderr,
                )
                return 1
            adopting_session_id = raw_run_id
            # Fall through to the fresh-conversation path with the session
            # id pre-populated so build_cmd uses -s on the first spawn.

    previous = meta.get("remote", {})
    if meta and alias is not None and alias != previous.get("alias"):
        raise ValueError("A conversation cannot change hosts. Start a new turn without runId.")
    if alias is None:
        alias = previous.get("alias")

    # Continuation path: capture session id from prior turn's logs now (so
    # the cmd we build below has -s available).
    if rdir is not None:
        meta = _maybe_capture_agent_session(rdir, meta)

    backend_session_id = (
        meta.get("agentSessionId")
        if rdir is not None
        else adopting_session_id  # adoption: spawn with -s on the FIRST turn
    )
    turn_count = int(meta.get("agentTurnCount", 0)) + 1

    # A known backend directory outranks a caller-supplied cwd on every
    # turn. Otherwise OpenCode can lose events and Claude may fail to resume.
    agent_project_dir = adopt_cwd
    if alias is None and agent_project_dir is None and rdir is not None:
        agent_project_dir = meta.get("agentProjectDir") or _session_project_dir(
            runtime, backend_session_id, getattr(args, "cwd", None) or meta.get("cwd")
        )

    # Resolve the model for this turn. An explicit --model always wins and
    # is validated against the backend's real catalog; on a continuation
    # with no new --model, we reuse the model persisted from the turn that
    # first set it (meta.agentModel), which was already validated when it
    # was introduced. No model anywhere => opencode's configured default.
    #
    # Model switching is operator-driven, not agent-driven: the dispatch
    # tool only forwards a model the caller explicitly passed. When an
    # invalid one comes through we refuse the turn (before any spawn) and
    # return the exact valid list so the caller can correct it.
    requested_model = getattr(args, "model", None)
    if requested_model is not None:
        requested_model = requested_model.strip() or None
    if alias is None and requested_model is not None and hasattr(runtime, "validate_model"):
        is_valid, valid_models = runtime.validate_model(requested_model)
        if not is_valid:
            model_list = "\n".join(valid_models) if valid_models else "(none found)"
            print(
                json.dumps(
                    {
                        "error": (
                            "Invalid model, only specify a model if the operator has "
                            "requested specific tasks to use a model other than the "
                            "default. These are the valid models to choose from: \n"
                            f"{model_list}"
                        ),
                        "invalidModel": requested_model,
                        "validModels": valid_models,
                    }
                ),
                file=sys.stderr,
            )
            return 2
    model_for_turn = requested_model or (meta.get("agentModel") if rdir is not None else None)

    # Resolve native session ownership before allocating its durable run directory.
    host = None
    if alias is not None:
        remote_cwd = previous.get("cwd") if previous else args.cwd
        backend_cmd = remote.agent_command(runtime, backend_session_id, model_for_turn)
        host = remote_host(alias, remote_cwd, backend_cmd)
        cwd = Path(meta.get("cwd") or ".").resolve()
    else:
        cwd = Path(agent_project_dir or getattr(args, "cwd", None) or meta.get("cwd") or ".").resolve()
    check_cwd(cwd)
    # Validate the pipeline interpreter before interrupting an existing turn.
    if IS_WINDOWS:
        kind, shell = _win.resolve_shell(agent=True)
    if rdir is None:
        run_root = find_run_root(cwd)
        # Fresh conversation OR adoption (same scaffold path)
        run_id = gen_run_id()
        rdir = run_dir(run_root, run_id)
        rdir.mkdir(mode=0o700, parents=True, exist_ok=False)
        role = "adopted" if adopting_session_id else "agent"
        name = f"{runtime_name}-{role}"
    else:
        # Continuation preserves the append-only transcript.
        run_id = meta.get("runId") or args.run_id
        name = meta.get("name") or f"{runtime_name}-agent"
        if not meta.get("agentRuntime"):
            raise ValueError("This run is not an agent conversation")
    with run_lock(rdir):
        if meta:
            current = _read_json(rdir / FILE_META)
            if not current or current.get("generation") != meta.get("generation"):
                raise RuntimeError("Another turn replaced this run")
            # A new ask is an explicit steering request, even mid-turn.
            # Polling alone must leave completed backends free to shut down.
            stop_process(current)
            # A provider can announce the session while we are stopping it.
            # Prefer that ID. An explicit redirect must still work before
            # the first event, but we cannot promise memory in that case.
            if not backend_session_id:
                backend_session_id = current.get("agentSessionId") or extract_session_id(runtime, rdir)
            # Archive before replacement. A failed copy must leave the old prompt intact.
            prompts = rdir / "prompts"
            prompts.mkdir(exist_ok=True)
            previous = rdir / "prompt.md"
            if previous.exists():
                (prompts / f"{meta['agentTurnCount']}.md").write_bytes(previous.read_bytes())
            (rdir / FILE_TRACKER).unlink(missing_ok=True)

        # Write the new turn's prompt. Backends consume it via file or stdin
        # redirection in the spawned shell pipeline (see runtime.build_cmd).
        # prompt.md is always the caller's exact ask (what the TUI and the
        # prompts/<turn>.md archive show); the backend may receive a framed
        # copy instead.
        context_reset = turn_count > 1 and not backend_session_id
        try:
            backend_prompt_path = _write_turn_prompts(
                rdir, args.ask, 1 if context_reset else turn_count, agents
            )
        except OSError as e:
            print(json.dumps({"error": f"failed to write prompt.md: {e}"}), file=sys.stderr)
            return 1

        # Build the backend invocation command. The renderer in the pipeline
        # converts NDJSON to readable text on stdout and mirrors raw NDJSON
        # to stderr -- both captured by runner's normal stdout.log / stderr.log
        # routing, so all the existing tools (status / grep / section) work.
        generation = uuid.uuid4().hex
        if host:
            # A provider ID may have arrived during an immediate redirect.
            backend_cmd = remote.agent_command(runtime, backend_session_id, model_for_turn)
            host = remote_host(alias, remote_cwd, backend_cmd)
            cmd_to_run = backend_cmd
        else:
            cmd_to_run = runtime.build_cmd(backend_prompt_path, backend_session_id, model_for_turn)
        started_at = int(time.time())

        # Capture turn-start cursors BEFORE spawn. Since logs are append-only
        # across the conversation, the current EOF of each log is where this
        # turn's output will begin. Stored in meta.agentTurnCursors so all
        # readers (compact_view, runner_grep, runner_section) can scope to
        # the right turn slice.
        prior_cursors = list(meta.get("agentTurnCursors") or [])

        def _file_size(p: Path) -> int:
            try:
                return p.stat().st_size if p.exists() else 0
            except OSError:
                return 0

        new_cursor = {
            "turn": turn_count,
            "startedAt": started_at,
            "stdoutByte": _file_size(rdir / FILE_STDOUT),
            "stderrByte": _file_size(rdir / FILE_STDERR),
            "stdoutLine": _count_lines(rdir / FILE_STDOUT, include_partial=False),
            "stderrLine": _count_lines(rdir / FILE_STDERR, include_partial=False),
        }
        turn_cursors = prior_cursors + [new_cursor]

        # Compose meta. Identity fields mirror cmd_start's; agent-specific
        # fields use the `agent*` prefix so they never collide with the
        # generic run schema.
        new_meta: dict[str, Any] = {
            "runId": run_id,
            "name": name,
            "description": meta.get("description") or f"{runtime_name} sub-agent conversation",
            "cmd": cmd_to_run,
            "generation": generation,
            "cwd": str(cwd),
            "startedAt": started_at,
            "endedAt": None,
            "exitCode": None,
            "state": "starting",
            "result": None,
            "fatalMsg": None,
            "killedAt": None,
            "runRoot": str(rdir),
            # Parser stays "none": the renderer produces plain text, not
            # runnerlog markers, so the marker parser has nothing to do.
            "parser": "none",
            "restartCount": int(meta.get("restartCount", 0)),
            # Sub-agent runs always block: a turn is a single short interaction.
            "blockingMode": True,
            "agentRuntime": runtime_name,
            "agentSessionId": backend_session_id,  # may be None on first turn
            "agentProjectDir": agent_project_dir,
            "agentModel": model_for_turn,  # None => backend default
            "agentTurnCount": turn_count,
            "agentTurnCursors": turn_cursors,
        }
        if IS_WINDOWS:
            new_meta.update(shell=kind, shellPath=shell)
        if host:
            new_meta.update(remote=host, agentPrompt=backend_prompt_path.name)
        if context_reset:
            new_meta["agentContextReset"] = (
                "Prior turn returned no session ID. Started fresh without provider memory."
            )
        if meta:
            if "originRunnerDir" in meta:
                new_meta["originRunnerDir"] = meta["originRunnerDir"]
            _atomic_write_json(rdir / FILE_META, new_meta)
        else:
            publish_run(rdir, new_meta, origin)

    pid = _spawn_into(rdir, cmd_to_run, new_meta["cwd"], name, run_id)

    start_payload: dict[str, Any] = {
        "runId": run_id,
        "pid": pid,
        "name": name,
        "startedAt": started_at,
        "runRoot": str(rdir),
        **run_context(rdir, new_meta, origin),
        "blocking": bool(getattr(args, "blocking", True)),
        "agent": {
            "runtime": runtime_name,
            "turn": turn_count,
            "continued": backend_session_id is not None,
            "model": model_for_turn,  # None => backend default
            # Where the sub-agent process actually runs. Differs from
            # the caller's cwd when adopting a backend session that
            # belongs to another project. The origin holds a reference.
            "cwd": new_meta["cwd"],
        },
    }

    if context_reset:
        start_payload["agent"]["contextReset"] = new_meta["agentContextReset"]
    if not getattr(args, "blocking", True):
        # Fire-and-forget: return immediately with the runId so the
        # caller can poll later (or dispatch other work in parallel).
        # The spawned process continues; the caller polls via
        # research_and_code_assistant_agent with just runId, no ask.
        start_payload["stillRunning"] = True
        start_payload["followUp"] = (
            f"Sub-agent dispatched in background. Call "
            f"{AGENT} with just runId="
            f"{run_id!r} (no ask) to poll for the response when ready."
        )
        print(json.dumps(start_payload, indent=2 if getattr(args, "pretty", False) else None))
        return 0

    return _block_until_terminal(rdir, args)


def cmd_models(args: argparse.Namespace) -> int:
    """List the models each agent backend accepts for --model.

    One command covering every registered runtime (or a single one via
    --agent). Each backend's optional available_models() supplies
    [{"model": id, "description"?: str}, ...]; its optional MODELS_NOTE
    explains how binding the list is (opencode/codex catalogs are
    authoritative, claude's is advisory pass-through). A backend whose
    lister is missing or returns nothing gets models: [] plus a hint --
    usually the backend CLI isn't installed.
    """
    agents = _agents_module()
    if agents is None:
        print(
            json.dumps(
                {
                    "error": "agent runtimes unavailable: lib/agents package not importable",
                    "hint": f"ensure {_AGENTS_DIR}/agents/__init__.py exists (re-run the installer)",
                }
            ),
            file=sys.stderr,
        )
        return 1
    requested = (getattr(args, "agent", None) or "").strip() or None
    names = [requested] if requested else agents.names()
    if requested and agents.get(requested) is None:
        print(
            json.dumps(
                {
                    "error": f"unknown agent runtime: {requested!r}",
                    "available": agents.names(),
                }
            ),
            file=sys.stderr,
        )
        return 2
    response: dict[str, Any] = {"agents": {}}
    for name in names:
        runtime = agents.get(name)
        entry: dict[str, Any] = {"models": [], "count": 0}
        note = getattr(runtime, "MODELS_NOTE", None)
        if note:
            entry["note"] = note
        if hasattr(runtime, "available_models"):
            try:
                models = runtime.available_models() or []
            except Exception as e:
                models = []
                entry["error"] = f"model listing failed: {e}"
            entry["models"] = models
            entry["count"] = len(models)
            if not models and "error" not in entry:
                entry["hint"] = (
                    f"no models found -- is the {name} CLI installed and authenticated on this machine?"
                )
        else:
            entry["hint"] = "this backend does not support model listing"
        response["agents"][name] = entry
    print(json.dumps(response, indent=2 if getattr(args, "pretty", False) else None))
    return 0
