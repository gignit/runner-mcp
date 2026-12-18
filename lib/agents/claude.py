"""Claude Code print mode with JSONL events and persisted UUID sessions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .common import (
    _current_turn_byte_bounds,
    _output_line_count,
    _python_sh,
    _sh_path,
    _sh_quote,
    _summarize_tool_input,
    _tool_one_liner,
    event_object,
    turn_view,
)
from .common import uuid_session_id as looks_like_session_id


def find_session(session_id: str, cwd: str | None = None) -> dict[str, Any] | None:
    """Locate a Claude Code session on disk and report which project owns it.

    Claude Code stores transcripts at
    ~/.claude/projects/<munged-project-dir>/<session-id>.jsonl and
    `--resume` only finds a session when the process cwd is that
    project. The munging is lossy ('/', '.', '_' all become '-'), so we
    don't decode the directory name -- each JSONL record carries the
    real `cwd`, and we read it from the file instead.

    Returns None when no transcript exists. Otherwise:
      {
        "projectDir":  str | None,   # real cwd to spawn claude in
        "sameProject": bool,         # projectDir == caller's cwd
        "transcript":  str,          # the .jsonl path
      }
    projectDir is None when the transcript has no cwd field (never seen
    in practice); callers should then fall back to their own cwd.
    """
    if not looks_like_session_id(session_id):
        return None
    projects = Path.home() / ".claude" / "projects"
    try:
        matches = sorted(projects.glob(f"*/{session_id}.jsonl"))
    except OSError:
        return None
    if not matches:
        return None
    caller = str(Path(cwd).resolve()) if cwd else None

    def _session_cwd(transcript: Path) -> str | None:
        try:
            with transcript.open("r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i >= 50:
                        break
                    rec = event_object(line) or {}
                    c = rec.get("cwd")
                    if isinstance(c, str) and c:
                        return c
        except OSError:
            pass
        return None

    # A session id existing under two projects is near-impossible, but if
    # it happens prefer the one owned by the caller's project.
    best = matches[0]
    best_cwd = _session_cwd(best)
    for m in matches[1:]:
        c = _session_cwd(m)
        if caller and c and str(Path(c).resolve()) == caller:
            best, best_cwd = m, c
            break
    same = bool(caller and best_cwd and str(Path(best_cwd).resolve()) == caller)
    return {
        "projectDir": best_cwd,
        "sameProject": same,
        "transcript": str(best),
    }


MODELS_NOTE = "Advisory Claude Code catalog. Full model IDs are also accepted."


def command() -> list[str]:
    """Prefer the operator's override, then PATH and the native install."""
    for candidate in (os.getenv("RUNNER_MCP_CLAUDE_BIN"), "claude", str(Path.home() / ".local/bin/claude")):
        path = shutil.which(candidate) if candidate else None
        if not path:
            continue
        if os.name == "nt" and path.lower().endswith(".cmd"):
            # Use the npm entry point directly for model listing and agent turns.
            cli = Path(path).parent / "node_modules/@anthropic-ai/claude-code/cli.js"
            if cli.is_file():
                return [shutil.which("node") or "node", str(cli)]
        return [path]
    return ["claude"]


def available_models() -> list[dict]:
    """Initialize a promptless CLI session, the native equivalent of supportedModels()."""
    request = dict(type="control_request", request_id="models", request=dict(subtype="initialize"))
    try:
        proc = subprocess.run(
            [
                *command(),
                "-p",
                "--verbose",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--strict-mcp-config",
            ],
            input=json.dumps(request) + "\n",
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    for line in proc.stdout.splitlines():
        try:
            message = json.loads(line)
            response = message["response"]
            if response["request_id"] != "models":
                continue
            models = response["response"]["models"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(models, list):
            return [
                dict(
                    model=item["value"],
                    description=" -- ".join(
                        value for value in (item.get("displayName"), item.get("description")) if value
                    ),
                )
                for item in models
                if isinstance(item, dict) and item.get("value")
            ]
    return []


def validate_model(model: str) -> tuple[bool, list[str]]:
    """Sanity-check a model override for the claude backend.

    Claude Code accepts aliases (sonnet, opus, haiku) or full model ids
    (claude-sonnet-5, claude-opus-4-8, ...) -- there is no cheap local
    catalog to enumerate, so anything plausible passes through and an
    actually-unknown model surfaces as an API error in the turn. The one
    shape we reject up front is opencode's `provider/model` form, since
    that's the likeliest cross-backend mistake.
    """
    hints = [
        "sonnet",
        "opus",
        "haiku",
        "(or a full model id like claude-sonnet-5)",
    ]
    if not model or "/" in model:
        return (False, hints)
    return (True, hints)


def build_cmd(prompt_path: Path, session_id: str | None, model: str | None = None) -> str:
    renderer = Path(__file__).with_name("claude_render.py")
    flags = "-p --verbose --output-format stream-json --dangerously-skip-permissions"
    if os.name == "nt":
        from .windows import pipeline

        argv = [*command(), *flags.split()]
        if session_id:
            argv.extend(["--resume", session_id])
        if model:
            argv.extend(["--model", model])
        return pipeline(prompt_path, argv, "@anthropic-ai/claude-code", renderer, "wrapped")

    parts = [
        _python_sh(),
        _sh_path(renderer),
        *(_sh_path(arg) for arg in command()),
        flags,
    ]
    if session_id:
        parts.append("--resume " + _sh_quote(session_id))
    if model:
        parts.append("--model " + _sh_quote(model))
    return " ".join(parts) + f" < {_sh_path(prompt_path)}"


def extract(rdir: Path) -> dict[str, Any]:
    """Extract session info from the run dir's stderr.log (raw NDJSON).

    Returns at minimum:
      {sessionId: str | None, lastTokens: int | None,
       lastReason: str | None, toolCallCount: int}

    Scans the WHOLE file (not just the current turn) since the first
    session_id may predate the current turn. Safe to call repeatedly.
    """
    stderr_path = rdir / "stderr.log"
    out: dict[str, Any] = {
        "sessionId": None,
        "lastTokens": None,
        "lastReason": None,
        "toolCallCount": 0,
    }
    if not stderr_path.exists():
        return out
    try:
        with stderr_path.open("r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                ev = event_object(raw)
                if ev is None:
                    continue
                sid = ev.get("session_id")
                if isinstance(sid, str) and sid and out["sessionId"] is None:
                    out["sessionId"] = sid
                kind = ev.get("type", "")
                if kind in ("assistant", "user") and not isinstance(ev.get("message"), dict):
                    continue
                if kind == "assistant":
                    content = ((ev.get("message") or {}).get("content")) or []
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            out["toolCallCount"] += 1
                    toks = _usage_total(((ev.get("message") or {}).get("usage")))
                    if toks is not None:
                        out["lastTokens"] = toks
                elif kind == "result":
                    toks = _usage_total(ev.get("usage"))
                    if toks is not None:
                        out["lastTokens"] = toks
                    out["lastReason"] = ev.get("subtype") or None
    except OSError:
        pass
    return out


def _usage_total(usage: Any) -> int | None:
    """Context-size total from an Anthropic usage block: input + cache
    reads/writes + output. None when the block is missing/malformed."""
    if not isinstance(usage, dict):
        return None
    total = 0
    seen = False
    for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"):
        v = usage.get(key)
        if isinstance(v, (int, float)):
            total += int(v)
            seen = True
    return total if seen else None


def _parse_events(rdir: Path) -> list[dict[str, Any]]:
    """One-pass parser over the CURRENT TURN's slice of stderr.log NDJSON.

    Produces the same normalized event list shapes as
    opencode._parse_events so the view-builders below stay parallel:

      {"kind": "session_id", "value": "..."}                  # first only
      {"kind": "text", "text": str}
      {"kind": "tool", "name", "description", "status",
                        "outputLines", "startedAtMs"}
      {"kind": "result", "reason": str, "tokens": int|None,
                          "text": str, "isError": bool}
      {"kind": "backend_error", "text": str}                  # soft error
      {"kind": "backend_event_error",
         "errorClass": str, "errorKind": str|None, "message": str}

    Tool events are created on tool_use and mutated in place when the
    matching tool_result arrives (status/outputLines), keyed by the
    Anthropic tool_use id.
    """
    out: list[dict[str, Any]] = []
    stderr_path = rdir / "stderr.log"
    if not stderr_path.exists():
        return out
    byte_start, _ = _current_turn_byte_bounds(rdir, "stderr")
    seen_sid = False
    tool_by_id: dict[str, dict[str, Any]] = {}
    try:
        with stderr_path.open("r", encoding="utf-8", errors="replace") as f:
            if byte_start > 0:
                f.seek(byte_start)
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                ev = event_object(raw)
                if ev is None:
                    # The claude subprocess's own stderr (free-form text).
                    # Same classification approach as the opencode parser:
                    # hard API failures fire the interrupt path, other
                    # error-looking lines are captured as soft context.
                    text_lc = raw.lower()
                    is_hard_error = (
                        "rate limit" in text_lc
                        or "ratelimit" in text_lc
                        or "overloaded" in text_lc
                        or "credit balance" in text_lc
                        or "401" in raw
                        or "429" in raw
                        or "api error" in text_lc
                    )
                    if is_hard_error:
                        if "rate limit" in text_lc or "429" in raw:
                            reason, kind_hint = "Rate limited", "rate_limit_error"
                        elif "overloaded" in text_lc:
                            reason, kind_hint = "Overloaded", "overloaded_error"
                        else:
                            reason, kind_hint = raw[:120], "backend_error"
                        out.append(
                            {
                                "kind": "backend_event_error",
                                "errorClass": "BackendStderr",
                                "errorKind": kind_hint,
                                "message": reason,
                            }
                        )
                        continue
                    if "Error:" in raw or "error:" in raw:
                        out.append({"kind": "backend_error", "text": raw[:240]})
                    continue
                sid = ev.get("session_id")
                if sid and not seen_sid:
                    out.append({"kind": "session_id", "value": sid})
                    seen_sid = True
                kind = ev.get("type", "")
                if kind in ("assistant", "user") and not isinstance(ev.get("message"), dict):
                    continue
                if kind == "assistant":
                    content = ((ev.get("message") or {}).get("content")) or []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "text":
                            text = (block.get("text") or "").rstrip()
                            if text:
                                out.append({"kind": "text", "text": text})
                        elif btype == "tool_use":
                            input_obj = block.get("input") or {}
                            description = (
                                input_obj.get("description")
                                or _summarize_tool_input(block.get("name") or "", input_obj)
                                or None
                            )
                            tool_ev = {
                                "kind": "tool",
                                "name": block.get("name") or "?",
                                "description": description,
                                "status": "running",
                                "outputLines": None,
                                "startedAtMs": None,
                            }
                            out.append(tool_ev)
                            tuid = block.get("id")
                            if tuid:
                                tool_by_id[tuid] = tool_ev
                elif kind == "user":
                    content = ((ev.get("message") or {}).get("content")) or []
                    if not isinstance(content, list):
                        continue
                    for block in content:
                        if not isinstance(block, dict) or block.get("type") != "tool_result":
                            continue
                        tool_ev = tool_by_id.get(block.get("tool_use_id") or "")
                        if tool_ev is None:
                            continue
                        tool_ev["status"] = "error" if block.get("is_error") else "completed"
                        tool_ev["outputLines"] = _tool_result_line_count(block.get("content"))
                elif kind == "result":
                    out.append(
                        {
                            "kind": "result",
                            "reason": ev.get("subtype") or "?",
                            "tokens": _usage_total(ev.get("usage")),
                            "text": (ev.get("result") or "").rstrip()
                            if isinstance(ev.get("result"), str)
                            else "",
                            "isError": bool(ev.get("is_error")),
                        }
                    )
                elif kind == "runner_error":
                    out.append(
                        {
                            "kind": "backend_event_error",
                            "errorClass": "RunnerError",
                            "errorKind": "backend_error",
                            "message": ev.get("message") or "runner_error",
                        }
                    )
    except OSError:
        pass
    return out


def _tool_result_line_count(content: Any) -> int | None:
    """Line count for a tool_result's content, which is either a string
    or a list of {type:"text", text} blocks."""
    if isinstance(content, str):
        return _output_line_count(content)
    if isinstance(content, list):
        total = 0
        seen = False
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                n = _output_line_count(block["text"])
                if n is not None:
                    total += n
                    seen = True
        return total if seen else None
    return None


def _terminal_result(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The turn's successful `result` event, or None. Errored results
    (subtype error_*, is_error) are handled by _interrupted."""
    for ev in reversed(events):
        if ev["kind"] == "result":
            return ev if not ev.get("isError") else None
    return None


def final_reply(events: list[dict]) -> dict[str, Any] | None:
    """If the turn has completed (successful result message), return the
    agent's final answer in the shared finalReply shape. Otherwise None."""
    result = _terminal_result(events)
    if result is None:
        return None
    text = result.get("text") or "\n\n".join(ev["text"] for ev in events if ev["kind"] == "text").strip()
    tool_evs = [ev for ev in events if ev["kind"] == "tool"]
    backend_errs = [ev["text"] for ev in events if ev["kind"] == "backend_error"]
    return {
        "text": text,
        "totalToolCalls": len(tool_evs),
        "totalTokens": result.get("tokens"),
        "recentToolCalls": [_tool_one_liner(ev) for ev in tool_evs[-8:]],
        "backendErrors": backend_errs or None,
    }


def live_progress(events: list[dict], *, started_at: int | None = None) -> dict[str, Any]:
    """Small "what's happening now" view for an in-flight turn. Same
    shape as opencode.live_progress."""
    import time

    tool_evs = [ev for ev in events if ev["kind"] == "tool"]
    tokens_so_far: int | None = None
    last_reason: str | None = None
    for ev in events:
        if ev["kind"] == "result":
            if ev.get("tokens") is not None:
                tokens_so_far = ev["tokens"]
            if ev.get("reason"):
                last_reason = ev["reason"]
    current: dict[str, Any] | None = None
    if tool_evs:
        last = tool_evs[-1]
        current = {
            "tool": last["name"],
            "description": last.get("description"),
            "status": last["status"],
            "startedAtMs": last.get("startedAtMs"),
        }
    backend_errs = [ev["text"] for ev in events if ev["kind"] == "backend_error"]
    return {
        "currentActivity": current,
        "tokensSoFar": tokens_so_far,
        "lastReason": last_reason,
        "toolCallCount": len(tool_evs),
        "recentToolCalls": [_tool_one_liner(ev) for ev in tool_evs[-5:]],
        "turnDurationSec": (int(time.time()) - started_at) if started_at else None,
        "backendErrors": backend_errs or None,
    }


def _interrupted(events: list[dict]) -> dict[str, Any] | None:
    """Detect a recoverable interruption: the turn ended without a
    successful result message AND there's an error signal (errored
    result, synthetic runner_error, or hard stderr error)."""
    if _terminal_result(events) is not None:
        return None
    # An errored result message is the clearest terminal-failure signal.
    for ev in reversed(events):
        if ev["kind"] == "result" and ev.get("isError"):
            return {
                "reason": ev.get("text") or ev.get("reason") or "unknown",
                "code": "ResultError",
                "kind": ev.get("reason"),
            }
    last_err: dict[str, Any] | None = None
    for ev in events:
        if ev["kind"] == "backend_event_error":
            last_err = ev
    if last_err is None:
        return None
    return {
        "reason": last_err.get("message") or last_err.get("errorClass") or "unknown",
        "code": last_err.get("errorClass") or "?",
        "kind": last_err.get("errorKind"),
    }


def compact_view(rdir: Path, *, terminal: bool, started_at: int | None = None) -> dict:
    events = _parse_events(rdir)
    progress = live_progress(events, started_at=started_at)
    reply = final_reply(events)
    error = _interrupted(events) if terminal and reply is None else None
    return turn_view(progress, reply, error)
