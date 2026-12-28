"""Identity of this installed payload. Source and unconfigured releases use runner."""
import re
from pathlib import Path

_config = Path(__file__).resolve().parents[1] / "PREFIX"
PREFIX = _config.read_text(encoding="ascii").strip() if _config.exists() else "runner"
if not re.fullmatch(r"[a-z][a-z0-9]{0,19}", PREFIX):
    raise ValueError("Expected a lowercase alphanumeric installation prefix starting with a letter")

_AGENT = "research_and_code_assistant_agent"
AGENT = _AGENT if PREFIX == "runner" else f"{PREFIX}_{_AGENT}"


def guidance(text: str) -> str:
    """Format only Runner's own documentation and tool definitions, never job data."""
    return (text.replace("runner_", PREFIX + "_")
            .replace(_AGENT, AGENT)
            .replace(".runner/", f".{PREFIX}/")
            .replace("runner-mcp", PREFIX + "-mcp")
            .replace("runner-cli", PREFIX + "-cli")
            .replace("runnerlog.cmd", PREFIX + "log.cmd")
            .replace("runner://", PREFIX + "://"))
