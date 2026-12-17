from __future__ import annotations

import os
from pathlib import Path

IS_WINDOWS = os.name == "nt"
if IS_WINDOWS:
    from . import runner_win as _win
else:
    _win = None

_AGENTS_DIR = Path(__file__).resolve().parent.parent / "lib"


def _agents_module():
    from lib import agents

    return agents


BLOCKING_WAIT_SEC = 540

# Wire-format prefix. Must appear at column 0 of stdout. The rest of the line
# is a JSON object. See docs/GUIDE.md for the full protocol spec.
WIRE_PREFIX = "::run:: "

RUNNER_DIRNAME = ".runner"

STATE_HOME = (
    Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state").resolve() / "runner-mcp"
)
RUNNER_GLOBAL = STATE_HOME / "runs"
RUNNER_INDEX_FILE = STATE_HOME / "runs.sqlite3"

# Per-run files inside <run_root>/<runId>/
FILE_META = "meta.json"

FILE_STDOUT = "stdout.log"

FILE_STDERR = "stderr.log"

FILE_LIST_CACHE = "list_cache.json"  # cached scoreboard entry for terminal runs

FILE_TRACKER = "tracker.json"  # per-(agent,run) last_event_seen + last_stderr_line

FILE_PID = "pid"

# Stall threshold: if no event arrives for this long, status reports
# stalled_for_sec > 0 so the agent can decide to investigate.
STALL_HEARTBEAT_SEC = 0  # 0 = always report; agent decides what's "stalled"

# Agent-turn stall threshold. A sub-agent run whose process is still ALIVE
# but has produced no stdout for this long is almost certainly a dead
# opencode stream (the turn ended mid-output without a reason=stop / error
# event, leaving the process idle in its event loop). cmd_list/synthesize
# surface such runs with stalled=true + idleSec so they don't masquerade as
# healthy "running" jobs. This never auto-kills -- the operator/agent decides.
AGENT_STALL_SEC = 300

# Default poll cadence the runner suggests via pollAfterSec
DEFAULT_POLL_SEC = 15

# Default count of new stderr lines sampled on terminal-failed run
STDERR_SAMPLE_LIMIT = 3

# Default count of recent events returned in `runner_section` logTail
SECTION_LOG_TAIL = 10

SECTION_STDERR_TAIL = 10

# Normalized test-summary shaping for adapter runs (e.g. go-test).
#
# The philosophy: a test status response should be proportional to the
# FAILURES, not to the size of the suite. A green run collapses to a
# compact summary; a red run inlines each failure's assertion detail plus
# a precise pointer (logRef) into stdout.log for drill-down. The raw
# per-package/per-test event stream stays on disk (runner_section /
# runner_grep) and is suppressed from the default status response for
# adapter runs -- it just re-states, package by package, what the summary
# already carries.
#
# TEST_FAILURES_INLINE_CAP: max failing tests inlined into
#   testSummary.failures. Beyond this, failuresTruncated + nextCalls point
#   the agent at runner_section. Prevents a build-break "500 tests failed"
#   run from becoming the context bomb the summary exists to avoid.
# TEST_FAILURE_DETAIL_CAP: max assertion-detail lines inlined per failing
#   test. Beyond this the logRef covers the rest.
# TEST_SLOWEST_PACKAGES: how many slowest packages to surface on a green
#   run (the one "everything passed but here's something" signal agents
#   act on). Omitted entirely when empty.
TEST_FAILURES_INLINE_CAP = 10

TEST_FAILURE_DETAIL_CAP = 15

TEST_SLOWEST_PACKAGES = 3

# Recognized section_end status values
SECTION_STATUSES = {"ok", "failed", "unknown"}

# Recognized event verbs
EVENT_VERBS = {"section_start", "section_end", "event", "metric", "fail"}

VERSION = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
