from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .base import OutputAdapter, ParsedEvent, _strip_ansi

# Verbose per-test line: "path/test.py::test_name PASSED [ 20%]"
# (also FAILED / ERROR / SKIPPED / XFAIL / XPASS). The nodeid may include
# "::Class::method" and parametrization "[case]".
# Parameter IDs may contain whitespace and the summary delimiter " - ".
_NODE_ID = r"\S+\.py::[^\s\[]+(?:\[.*?\])?"
_PYTEST_VERBOSE_RE = re.compile(rf"^({_NODE_ID})\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")


# short-test-summary-info entry: "FAILED path::test - AssertionError: ..."
# The reason after " - " is the single best one-line failure detail.
_PYTEST_SUMMARY_LINE_RE = re.compile(rf"^(FAILED|ERROR)\s+({_NODE_ID})(?:\s+-\s+(.*))?$")
_COLLECTION_HEADER = re.compile(r"^_+ ERROR collecting (.+?\.py) _+$")
_PYTEST_PROGRESS = re.compile(r"^[.FsExX]+\s+\[\s*\d{1,3}%\]$")


# Final result line. Two forms:
#   banner (-v/default): "===== 1 failed, 10 passed in 145.68s ====="
#   bare (-q):           "1 passed in 1.27s"
# Match the entire summary. Prose like "Retried 1 failed migration in
# 2s" must not turn a successful command into a failing pytest suite.
_PYTEST_RESULT_RE = re.compile(
    r"^(?:=+\s+)?(\d{1,12}\s+\w+(?:,\s+\d{1,12}\s+\w+)*)"
    r"\s+in\s+(\d{1,12}(?:\.\d+)?)s(?:\s+\([^)]+\))?(?:\s+=+)?$"
)


_PYTEST_COUNT_RE = re.compile(
    r"(?<!\d)(\d{1,12})\s+(passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)\b"
)


# The FAILURES banner opens the detailed traceback section; the "E   ..."
# lines within carry assertion text.
_PYTEST_FAILURES_BANNER_RE = re.compile(r"^=+\s+FAILURES\s+=+$")


_PYTEST_ERRORS_BANNER_RE = re.compile(r"^=+\s+ERRORS\s+=+$")


_PYTEST_SUMMARY_BANNER_RE = re.compile(r"^=+\s+short test summary info\s+=+$")


_PYTEST_SESSION_START_RE = re.compile(r"^=+\s+test session starts\s+=+$")


class PytestAdapter(OutputAdapter):
    """Adapter for `pytest` output.

    pytest is fundamentally different from go test: it's one session (not
    per-package sections) and its most reliable signals vary by verbosity.
    Across ALL modes two things are dependable:
      - the final result line ("N passed, M failed in Xs"), and
      - the "short test summary info" block on failure
        ("FAILED path::test - <reason>"), which gives a one-line reason.
    In -v mode we additionally get per-test "path::test PASSED/FAILED [NN%]"
    lines. -q mode gives only progress dots, so we lean on the summary block.

    We model each TEST FILE as a section (mirroring go's per-package model,
    so failedSections + drill-down work), attribute each test to its file,
    and attach the summary-info reason as that test's failure detail.
    """

    name = "pytest"

    def __init__(self) -> None:
        self._reset(1)

    def _reset(self, first_line: int) -> None:
        self._session_start = first_line
        # nodeid -> status ("pass"/"fail"/"error"/"skip")
        self._tests: dict[str, str] = {}
        # nodeid -> one-line reason from short-test-summary-info
        self._reasons: dict[str, tuple[int, str]] = {}
        # Ordered nodeids as first seen (stable output order)
        self._order: list[str] = []
        self._first_line: dict[str, int] = {}
        # Final counts + duration parsed from the result line
        self._counts: dict[str, int] = {}
        self._duration: float = 0.0
        # State: which detail section we're inside
        self._in_summary_block = False
        self._collecting: str | None = None
        self._collection_end: dict[str, int] = {}
        self._last_line = 0

    def sniff(self, early_lines: list[str]) -> bool:
        progress = False
        for l in early_lines:
            s = _strip_ansi(l).rstrip()
            if _PYTEST_PROGRESS.match(s):
                progress = True
            if _COLLECTION_HEADER.match(s) or _PYTEST_SUMMARY_BANNER_RE.match(s):
                return True
            if progress and (_PYTEST_FAILURES_BANNER_RE.match(s) or _PYTEST_ERRORS_BANNER_RE.match(s)):
                return True
            if _PYTEST_SESSION_START_RE.match(s):
                return True
            if s.startswith("platform ") and "pytest" in s:
                return True
            if _PYTEST_VERBOSE_RE.match(s):
                return True
            # -q mode has no banner -- just progress dots + the result line.
            # The result line ("N passed[, M failed] in Xs") is distinctive
            # enough to identify pytest on its own; it appears within the
            # sniff window for short runs.
            m = _PYTEST_RESULT_RE.match(s)
            if m and _PYTEST_COUNT_RE.search(m.group(1)):
                return True
        return False

    def _note(self, nodeid: str, status: str, line_no: int) -> None:
        if nodeid not in self._tests:
            self._order.append(nodeid)
            self._first_line[nodeid] = line_no
        # fail/error win over any earlier pass (rerunfailures can re-report)
        prev = self._tests.get(nodeid)
        if prev in ("fail", "error") and status not in ("fail", "error"):
            return
        self._tests[nodeid] = status

    def feed(self, line: str, line_no: int, fallback_at: int) -> list[ParsedEvent]:
        self._last_line = line_no
        s = _strip_ansi(line).rstrip()

        # A collection error has no test node. Its short summary often names
        # only the file, so retain the exception from its own traceback.
        if self._collecting and s.startswith(("___", "===")):
            self._collection_end[self._collecting] = line_no - 1
            self._collecting = None
        header = _COLLECTION_HEADER.match(s)
        if header:
            self._collecting = header[1]
            self._note(self._collecting, "error", line_no)
            return []
        if self._collecting and s.startswith("E "):
            self._reasons.setdefault(self._collecting, (line_no, s[1:].strip()))
            return []

        # Verbose per-test result line.
        m = _PYTEST_VERBOSE_RE.match(s)
        if m:
            nodeid, word = m.group(1), m.group(2)
            status = {
                "PASSED": "pass",
                "FAILED": "fail",
                "ERROR": "error",
                "SKIPPED": "skip",
                "XFAIL": "skip",
                "XPASS": "pass",
            }[word]
            self._note(nodeid, status, line_no)
            return []

        # short-test-summary-info block: "FAILED path::test - reason"
        if _PYTEST_SUMMARY_BANNER_RE.match(s):
            self._in_summary_block = True
            return []
        if self._in_summary_block:
            ms = _PYTEST_SUMMARY_LINE_RE.match(s)
            if ms:
                word, nodeid, reason = ms.group(1), ms.group(2), ms.group(3)
                status = "fail" if word == "FAILED" else "error"
                self._note(nodeid, status, line_no)
                if reason:
                    self._reasons[nodeid] = (line_no, reason.strip())
                return []

        # Final result line closes the session. Guard against matching random
        # "... in Ns" log lines: require at least one pytest count word
        # (passed/failed/error/skipped/...) in the same line.
        m = _PYTEST_RESULT_RE.match(s)
        if m:
            body = m.group(1)
            counts = list(_PYTEST_COUNT_RE.finditer(body))
            real_counts = [c for c in counts if c.group(2) not in ("warning", "warnings")]
            if real_counts:
                for cm in counts:
                    n, word = int(cm.group(1)), cm.group(2)
                    key = {"errors": "error", "warnings": "warning"}.get(word, word)
                    self._counts[key] = n
                self._duration = float(m.group(2))
                events = self._emit(line_no, fallback_at)
                self._reset(line_no + 1)
                return events

        return []

    def finalize(self, fallback_at: int) -> list[ParsedEvent]:
        if not self._order:
            return []
        return self._emit(self._last_line, fallback_at, incomplete=True)

    def _file_of(self, nodeid: str) -> str:
        # "tests/x/test_foo.py::test_bar[case]" -> "tests/x/test_foo.py"
        return nodeid.split("::", 1)[0]

    def _emit(self, line_no: int, fallback_at: int, *, incomplete: bool = False) -> list[ParsedEvent]:
        out: list[ParsedEvent] = []

        # Group tests by file -> one section per file (mirrors go packages).
        files: dict[str, list[str]] = {}
        for nodeid in self._order:
            files.setdefault(self._file_of(nodeid), []).append(nodeid)

        # If -q gave us no per-test nodeids but we have counts, emit a single
        # synthetic session section so testSummary still carries the totals.
        if not files and self._counts:
            files = {"pytest session": []}

        # Synthetic single-session case (-q with no per-test nodeids): the
        # only truth is the final counts. Failure is derived from those.
        synthetic_session = list(files.keys()) == ["pytest session"] and not self._order
        counts_failed = self._counts.get("failed", 0) + self._counts.get("error", 0)

        # Quiet and default output name only failures. Keep session totals
        # separate so a passing test is never assigned to the wrong file.
        counts = (
            self._counts.get("passed", 0) + self._counts.get("xpassed", 0),
            counts_failed,
            self._counts.get("skipped", 0) + self._counts.get("xfailed", 0),
        )
        if incomplete:
            # Only the named results are known until the final summary.
            known = Counter(self._tests.values())
            counts = (known["pass"], known["fail"] + known["error"], known["skip"])
        for fname, nodeids in files.items():
            f_first = min((self._first_line[n] for n in nodeids), default=max(self._session_start, line_no - 1))
            if synthetic_session:
                has_fail = counts_failed > 0
            else:
                has_fail = any(self._tests.get(n) in ("fail", "error") for n in nodeids)
            status = "failed" if has_fail else "ok"

            out.append(
                ParsedEvent(
                    line_no=f_first,
                    at=fallback_at,
                    kind="section_start",
                    section=fname,
                    payload={"v": "section_start", "name": fname, "synth": "pytest"},
                    # Report totals once per invocation, even for many files.
                    suite_counts=counts if not out else None,
                )
            )

            fpass = ffail = fskip = 0
            for nodeid in nodeids:
                st = self._tests.get(nodeid, "pass")
                if st == "pass":
                    fpass += 1
                elif st in ("fail", "error"):
                    ffail += 1
                elif st == "skip":
                    fskip += 1
                short = nodeid.split("::", 1)[1] if "::" in nodeid else "collection"
                out.append(
                    ParsedEvent(
                        line_no=self._first_line.get(nodeid, f_first),
                        at=fallback_at,
                        kind="event",
                        section=fname,
                        payload={"v": "event", "msg": f"{st.upper()} {short}", "test": short, "status": st},
                    )
                )
                # Failure reason as failure-detail (the one-liner from the
                # summary block is the highest-signal, cleanest detail).
                if st in ("fail", "error") and nodeid in self._reasons:
                    out.append(
                        ParsedEvent(
                            line_no=self._reasons[nodeid][0],
                            at=fallback_at,
                            kind="event",
                            section=fname,
                            payload={
                                "v": "event",
                                "msg": self._reasons[nodeid][1],
                                "kind": "failure-detail",
                                "test": short,
                            },
                        )
                    )

            metric_payload: dict[str, Any] = {"v": "metric", "section": fname}
            if self._duration and (synthetic_session or len(files) == 1):
                metric_payload["elapsedSec"] = self._duration
            # Per-file per-test counts when we saw nodeids; else fall back to
            # the session-level final counts (the -q case).
            if nodeids:
                metric_payload["testsPass"] = fpass
                metric_payload["testsFail"] = ffail
                metric_payload["testsSkip"] = fskip
            elif synthetic_session:
                metric_payload["testsPass"], metric_payload["testsFail"], metric_payload["testsSkip"] = (
                    counts
                )
            out.append(
                ParsedEvent(
                    line_no=line_no or f_first,
                    at=fallback_at,
                    kind="metric",
                    section=fname,
                    payload=metric_payload,
                )
            )

            end_payload: dict[str, Any] = {"v": "section_end", "name": fname, "status": status}
            if incomplete:
                end_payload["status"] = "unknown"
                end_payload["reason"] = "no result line (run incomplete)"
            elif has_fail:
                end_payload["reason"] = "test failures"
            out.append(
                ParsedEvent(
                    line_no=self._collection_end.get(fname, line_no or f_first),
                    at=fallback_at,
                    kind="section_end",
                    section=fname,
                    payload=end_payload,
                )
            )

        return out
