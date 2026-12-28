"""Messages-format stream adapter for backends with UUID sessions."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import (
    _current_turn_byte_bounds,
    _output_line_count,
    _summarize_tool_input,
    _tool_one_liner,
    event_object,
    renderer,
    turn_view,
    uuid_session_id,
)

render_command = renderer(Path(__file__).with_name("messages_render.py"), wraps_process=True)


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
                if uuid_session_id(sid) and out["sessionId"] is None:
                    out["sessionId"] = sid
                kind = ev.get("type", "")
                if kind in ("assistant", "user") and (
                    not isinstance(ev.get("message"), dict) or not isinstance(ev["message"].get("content"), list)
                ):
                    continue
                if kind == "assistant":
                    content = ((ev.get("message") or {}).get("content")) or []
                    for block in content:
                        if isinstance(block, dict) and block.get("type") in ("tool_use", "server_tool_use"):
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
    """Context-size total from a Messages usage block: input + cache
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
                    # The provider's own stderr (free-form text).
                    # Same classification approach as the opencode parser:
                    # hard API failures fire the interrupt path, other
                    # error-looking lines are captured as soft context.
                    text_lc = raw.lower()
                    # A retry is still in flight. A numeric ID containing a
                    # status code is not evidence of a terminal HTTP failure.
                    is_hard_error = "retry" not in text_lc and (
                        "rate limit" in text_lc
                        or "ratelimit" in text_lc
                        or "overloaded" in text_lc
                        or "credit balance" in text_lc
                        or re.search(r"\b(?:http|status|error)[: ]+(401|429)\b", text_lc)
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
                    if "error:" in text_lc or "retry" in text_lc:
                        out.append({"kind": "backend_error", "text": raw[:240]})
                    continue
                sid = ev.get("session_id")
                if sid and not seen_sid:
                    out.append({"kind": "session_id", "value": sid})
                    seen_sid = True
                kind = ev.get("type", "")
                if kind in ("assistant", "user") and (
                    not isinstance(ev.get("message"), dict) or not isinstance(ev["message"].get("content"), list)
                ):
                    continue
                if kind in ("assistant", "user"):
                    content = ev["message"]["content"]
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype in ("tool_result", "web_search_tool_result"):
                            tuid = block.get("tool_use_id")
                            tool = tool_by_id.get(tuid) if isinstance(tuid, str) else None
                            if tool:
                                tool["status"] = "error" if block.get("is_error") else "completed"
                                tool["outputLines"] = _tool_result_line_count(block.get("content"))
                        elif kind != "assistant":
                            continue
                        elif btype == "text" and isinstance(block.get("text"), str):
                            text = (block.get("text") or "").rstrip()
                            if text:
                                out.append({"kind": "text", "text": text})
                        elif btype in ("tool_use", "server_tool_use"):
                            input_obj = block["input"] if isinstance(block.get("input"), dict) else {}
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
                            if isinstance(tuid, str) and tuid:
                                tool_by_id[tuid] = tool_ev
                elif kind == "result":
                    subtype = ev.get("subtype")
                    failed = bool(ev.get("is_error")) or str(subtype).startswith("error_")
                    text = ev["result"].rstrip() if isinstance(ev.get("result"), str) else ""
                    errors = ev.get("errors")
                    if failed and not text and isinstance(errors, list):
                        text = next((e[:500] for e in errors if isinstance(e, str) and e), "")
                    out.append(
                        {
                            "kind": "result",
                            "reason": ev.get("subtype") or "?",
                            "tokens": _usage_total(ev.get("usage")),
                            "text": text,
                            "isError": failed,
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


def live_progress(events: list[dict]) -> dict[str, Any]:
    """Small "what's happening now" view for an in-flight turn. Same
    shape as opencode.live_progress."""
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


def compact_view(rdir: Path, *, terminal: bool) -> dict:
    events = _parse_events(rdir)
    progress = live_progress(events)
    reply = final_reply(events)
    error = _interrupted(events) if terminal and reply is None else None
    return turn_view(progress, reply, error)
