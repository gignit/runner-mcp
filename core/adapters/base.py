from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Log line normalization (CENTRAL -- applied once, at every read)
# -----------------------------------------------------------------------------
#
# Storage stays RAW: stdout.log / stderr.log keep the exact bytes the process
# emitted (ANSI colors and all) for "hop the fence" forensics. But every
# AGENT-FACING surface -- parse_events (adapters + testSummary), runner_grep,
# runner_status stdout/stderr, runner_section tails, the warnings scan -- reads
# lines through _read_log_line() below, which strips terminal escape sequences.
#
# Doing it here, at the single point a stored line becomes in-memory text,
# means nothing downstream ever has to think about ANSI again: patterns match
# the VISIBLE text (so `foo_test.go:\d+` matches even when color codes sat
# between the filename and the line number), and responses aren't littered with
# \x1b[..m noise. Stripping is per-line and never changes line COUNT, so every
# lineNo / logRef range / grep bound stays exactly valid.
#
# The regex covers the common SGR color/style codes plus the general CSI form;
# it is deliberately conservative (only well-formed escape sequences) so it
# can never corrupt real log text.
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")


def _strip_ansi(s: str) -> str:
    """Remove terminal escape sequences from a single line of log text."""
    return _ANSI_ESCAPE_RE.sub("", s)


def _read_log_line(line: str) -> str:
    """Normalize ONE raw stored log line for agent-facing presentation:
    drop the trailing newline and strip terminal escape sequences. Every
    reader funnels through this so ANSI handling lives in exactly one place.
    """
    return _strip_ansi(line.rstrip("\r\n"))


@dataclass
class ParsedEvent:
    """A single parsed protocol event from stdout.log."""

    line_no: int
    at: int  # epoch seconds (file mtime fallback)
    kind: str  # section_start | section_end | event | metric | fail | malformed
    section: str | None  # implied or explicit
    payload: dict[str, Any] = field(default_factory=dict)
    # Some formats report full totals but identify only failing tests by name.
    suite_counts: tuple[int, int, int] | None = None  # passed, failed, skipped


class OutputAdapter:
    """Base class for output adapters. Subclasses turn raw stdout lines into
    synthetic ParsedEvent streams so the rest of the runner (sections,
    status, drill-down, grep) works without instrumentation.

    Subclasses must:
      - set `name` to a stable identifier (used by parser_hint)
      - implement `sniff(early_lines)` returning bool
      - implement `feed(line, line_no, fallback_at)` returning a list of events
      - implement `finalize(fallback_at)` to close any still-open sections
    """

    name: str = "base"

    def sniff(self, early_lines: list[str]) -> bool:
        return False

    def feed(self, line: str, line_no: int, fallback_at: int) -> list[ParsedEvent]:
        return []

    def finalize(self, fallback_at: int) -> list[ParsedEvent]:
        return []
