from __future__ import annotations

from pathlib import Path
from typing import Any

from .settings import _agents_module
from .storage import update_run


def extract_session_id(runtime, rdir: Path) -> str | None:
    try:
        return (runtime.extract(rdir) or {}).get("sessionId")
    except Exception:
        # A broken plugin must not prevent reading status or stopping a turn.
        return None


def _maybe_capture_agent_session(rdir: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """Lazy extractor for agent-conversation runs.

    For any run whose meta has agentRuntime set, dispatches to the matching
    helper's extract() to scan stderr.log NDJSON and pull out the backend
    session id + summary stats. The very first time we successfully extract
    a sessionId, it's written back into meta.json so subsequent turns can
    resume the conversation without re-scanning.

    Returns the (possibly-updated) meta. Always safe to call; for non-agent
    runs it's a no-op O(1) dict check.
    """
    runtime_name = meta.get("agentRuntime")
    if not runtime_name:
        return meta
    agents = _agents_module()
    if agents is None:
        return meta
    runtime = agents.get(runtime_name)
    if runtime is None:
        return meta
    sid = meta.get("agentSessionId") or extract_session_id(runtime, rdir)
    if sid and not meta.get("agentSessionId"):
        meta = update_run(rdir, meta, agentSessionId=sid)
    # Status and list share this transient view. A model here is the CLI
    # selection (possibly an alias), not a claim about provider routing.
    summary = {"runtime": runtime_name, "turn": meta.get("agentTurnCount", 1)}
    if sid:
        summary["backendSessionId"] = meta.get("agentSessionId") or sid
    if meta.get("agentModel"):
        summary["model"] = meta["agentModel"]
    return {**meta, "_agentSummary": summary}
