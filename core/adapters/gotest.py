from __future__ import annotations

import re
from typing import Any

from .base import OutputAdapter, ParsedEvent

# go test output regexes
_GO_TEST_RUN_RE = re.compile(r"^=== RUN\s+(\S+)")


# `=== NAME`, `=== CONT`, `=== PAUSE` all re-announce which test owns the
# output that follows. With parallel tests (t.Parallel) go batches each
# test's buffered output under a `=== NAME  TestX` marker emitted right
# before that test's assertion lines -- long after its `=== RUN`. Tracking
# these is what lets us attribute a failure-detail block to the correct
# test instead of whatever ran last.
_GO_TEST_NAME_RE = re.compile(r"^=== (?:NAME|CONT|PAUSE)\s+(\S+)")


_GO_TEST_RESULT_RE = re.compile(r"^\s*--- (PASS|FAIL|SKIP):\s+(\S+)\s+\((\d{1,12}(?:\.\d+)?)s\)")


_GO_TEST_PKG_OK_RE = re.compile(r"^ok\s+(\S+)\s+(?:\(cached\)|(\d{1,12}(?:\.\d+)?)s)")


_GO_TEST_PKG_FAIL_RE = re.compile(r"^FAIL\s+(\S+)\s+(?:\[[^\]]+\]|(\d{1,12}(?:\.\d+)?)s)")


_GO_TEST_PKG_NOTEST_RE = re.compile(r"^\?\s+(\S+)\s+\[no test files\]")


_GO_TEST_PKG_BUILD_FAIL_RE = re.compile(r"^FAIL\s+(\S+)\s+\[build failed\]")


# Header line that opens an assertion block: "    foo_test.go:42: message".
_GO_TEST_FAIL_LINE_RE = re.compile(r"^\s*\S+\.go:\d+:")


# Indented continuation lines of a testify-style assertion block, e.g.
#   "        \tError Trace:\t/path/foo_test.go:216"
#   "        \tError:      \tAn error is expected but got nil."
#   "        \tTest:       \tTestX"
#   "        \tMessages:   \t..."
# These carry the actual assertion MESSAGE (the part an agent needs to fix
# the bug), and go emits them indented under the header line. We treat any
# line indented past the header's column as part of the current block.
_GO_TEST_DETAIL_CONT_RE = re.compile(r"^\s+\S")


# A panic dump opens with "panic:" (or "--- FAIL" then "panic:"); the
# goroutine trace that follows is captured as detail on the owning test.
_GO_TEST_PANIC_RE = re.compile(r"^\s*(panic:|fatal error:|goroutine\s+\d+)")


def _clean_go_detail_line(text: str) -> str:
    """Normalize a captured go-test failure-detail line into compact,
    agent-readable text.

    go/testify indents assertion blocks and uses tab columns:
        "        \\tError Trace:\\t/path/foo_test.go:216"
        "        \\tError:      \\tAn error is expected but got nil."
        "        \\tTest:       \\tTestX"
    We collapse the leading indentation + internal tab runs into single
    spaces and squeeze the "Label:   value" columns to "Label: value" so a
    failure like "Error: An error is expected but got nil." reads cleanly in
    testSummary.failures[].detail without the raw whitespace noise.
    """
    # Replace tabs with spaces, strip outer whitespace, collapse runs.
    s = text.replace("\t", " ").strip()
    s = re.sub(r"\s{2,}", " ", s)
    return s


class GoTestAdapter(OutputAdapter):
    """Adapter for `go test` output.

    Synthesizes:
      - One section per package (named after the package import path).
      - Inside each section: per-test events (pass/fail/skip) + aggregated
        metrics (testsPass/testsFail/testsSkip/elapsedSec).
      - Failure detail: lines that look like `<file>.go:<lineno>:` between
        `--- FAIL: TestX` and the next package boundary are captured as
        events on the section so runner_section returns the assertion text.

    The "current package" is inferred lazily: go test interleaves output but
    each test result is followed by its package summary on its own line, so
    we buffer per-test results until we see the package line and then emit
    the section_start + section_end together.
    """

    name = "go-test"

    def __init__(self) -> None:
        self._start_line = 1
        self._last_line = 0
        # Buffered per-test results until a package line closes them
        self._tests: list[dict[str, Any]] = []
        self._verbose = False
        # The test that owns the output currently being emitted. Set by
        # `=== RUN` and re-set by `=== NAME`/`=== CONT` (parallel tests batch
        # their buffered output under a NAME marker long after RUN).
        self._current_test: str | None = None
        # Failure-detail lines accumulated PER TEST, keyed by test name, as we
        # see them -- go emits the assertion block (header + indented
        # continuation lines) under the owning test's NAME marker, which for
        # parallel tests precedes the batched `--- FAIL` lines. Attaching by
        # current-test name (not a single rolling buffer) is what keeps each
        # failing test's detail correct when several fail in one package.
        self._fail_details: dict[str, list[tuple[int, str]]] = {}
        # True while we're inside an assertion/panic block for _current_test,
        # so indented continuation lines get appended to that test's detail.
        self._in_detail_block = False

    def sniff(self, early_lines: list[str]) -> bool:
        for l in early_lines:
            if _GO_TEST_RUN_RE.match(l) or _GO_TEST_RESULT_RE.match(l):
                return True
            if _GO_TEST_PKG_OK_RE.match(l) or _GO_TEST_PKG_FAIL_RE.match(l):
                return True
            if _GO_TEST_PKG_NOTEST_RE.match(l):
                return True
        return False

    def feed(self, line: str, line_no: int, fallback_at: int) -> list[ParsedEvent]:
        events: list[ParsedEvent] = []

        self._last_line = line_no
        m = _GO_TEST_RUN_RE.match(line)
        if m:
            self._verbose = True
            self._current_test = m.group(1)
            self._in_detail_block = False
            return events

        # `=== NAME`/`=== CONT`/`=== PAUSE`: re-point current-test to the
        # owner of the output that follows. Critical for parallel tests,
        # whose assertion blocks are batched under NAME markers well after
        # their RUN line and before the grouped `--- FAIL` results.
        m = _GO_TEST_NAME_RE.match(line)
        if m:
            self._current_test = m.group(1)
            self._in_detail_block = False
            return events

        m = _GO_TEST_RESULT_RE.match(line)
        if m:
            status_word, test_name, elapsed = m.group(1), m.group(2), float(m.group(3))
            status = {"PASS": "pass", "FAIL": "fail", "SKIP": "skip"}[status_word]
            # Without -v, Go prints only failed tests, with their output
            # AFTER each FAIL header. A nested header selects the subtest.
            if not self._verbose:
                self._current_test = test_name
            self._tests.append(
                {
                    "name": test_name,
                    "status": status,
                    "elapsedSec": elapsed,
                    "lineNo": line_no,
                    "at": fallback_at,
                }
            )
            self._in_detail_block = False
            return events

        # Verbose output announces the owner before the assertion via
        # RUN, CONT or NAME. Plain output uses the FAIL header above.
        #
        # A block opens on a `file.go:NN:` header line and continues through
        # the indented continuation lines that follow (testify's
        # "Error Trace: / Error: / Test: / Messages:" block, or any indented
        # message). A non-indented line ends the block.
        if self._current_test:
            if _GO_TEST_FAIL_LINE_RE.match(line):
                self._fail_details.setdefault(self._current_test, []).append((line_no, line.rstrip()))
                self._in_detail_block = True
                return events
            if self._in_detail_block and _GO_TEST_DETAIL_CONT_RE.match(line):
                # Indented continuation of the current assertion block.
                self._fail_details.setdefault(self._current_test, []).append((line_no, line.rstrip()))
                return events
            if _GO_TEST_PANIC_RE.match(line):
                # Panic / fatal dump: capture the opening line and the
                # goroutine trace that follows (handled as continuation).
                self._fail_details.setdefault(self._current_test, []).append((line_no, line.rstrip()))
                self._in_detail_block = True
                return events
            # Any other non-indented line ends an open detail block.
            if self._in_detail_block and not _GO_TEST_DETAIL_CONT_RE.match(line):
                self._in_detail_block = False

        # Build-failure form must be checked BEFORE the generic FAIL form
        # because both start with "FAIL <pkg>".
        m = _GO_TEST_PKG_BUILD_FAIL_RE.match(line)
        if m:
            pkg = m.group(1)
            events.extend(
                self._emit_package(pkg, "failed", 0.0, line_no, fallback_at, reason="build failed")
            )
            return events

        # Package summary lines close the current section
        m = _GO_TEST_PKG_OK_RE.match(line)
        if m:
            pkg = m.group(1)
            elapsed = float(m.group(2)) if m.group(2) else 0.0
            events.extend(self._emit_package(pkg, "ok", elapsed, line_no, fallback_at))
            return events

        m = _GO_TEST_PKG_FAIL_RE.match(line)
        if m:
            pkg = m.group(1)
            elapsed = float(m.group(2)) if m.group(2) else 0.0
            events.extend(
                self._emit_package(pkg, "failed", elapsed, line_no, fallback_at, reason="test failures")
            )
            return events

        m = _GO_TEST_PKG_NOTEST_RE.match(line)
        if m:
            pkg = m.group(1)
            events.extend(self._emit_package(pkg, "ok", 0.0, line_no, fallback_at, reason="no test files"))
            return events

        return events

    def finalize(self, fallback_at: int) -> list[ParsedEvent]:
        # A package can hang or crash after RUN but before its first result.
        if not self._tests and self._current_test is None:
            return []
        return self._emit_package(
            "(incomplete)", "unknown", 0.0, self._last_line, fallback_at, reason="no package summary"
        )

    def _emit_package(
        self,
        pkg: str,
        status: str,
        elapsed: float,
        line_no: int,
        fallback_at: int,
        reason: str | None = None,
    ) -> list[ParsedEvent]:
        out: list[ParsedEvent] = []
        # Assertion lines can precede or follow FAIL. Keep the full range since
        # the last package summary so logRef and section tails include them.
        start_line = self._start_line
        self._start_line = line_no + 1
        start_at = self._tests[0]["at"] if self._tests else fallback_at

        out.append(
            ParsedEvent(
                line_no=start_line,
                at=start_at,
                kind="section_start",
                section=pkg,
                payload={"v": "section_start", "name": pkg, "synth": "go-test"},
            )
        )

        # Per-test events + tallies. For failing tests, attach captured
        # failure-detail lines so runner_section returns the assertion text.
        passed = failed = skipped = 0
        for t in self._tests:
            if t["status"] == "pass":
                passed += 1
            elif t["status"] == "fail":
                failed += 1
            elif t["status"] == "skip":
                skipped += 1
            msg = f"{t['status'].upper()} {t['name']} ({t['elapsedSec']}s)"
            out.append(
                ParsedEvent(
                    line_no=t["lineNo"],
                    at=t["at"],
                    kind="event",
                    section=pkg,
                    payload={
                        "v": "event",
                        "msg": msg,
                        "test": t["name"],
                        "status": t["status"],
                        "elapsedSec": t["elapsedSec"],
                    },
                )
            )
            if t["status"] == "fail":
                for cap_line_no, text in self._fail_details.get(t["name"], []):
                    cleaned = _clean_go_detail_line(text)
                    if not cleaned:
                        continue
                    out.append(
                        ParsedEvent(
                            line_no=cap_line_no,
                            at=fallback_at,
                            kind="event",
                            section=pkg,
                            payload={
                                "v": "event",
                                "msg": cleaned,
                                "kind": "failure-detail",
                                "test": t["name"],
                            },
                        )
                    )

        # Aggregate metrics. Only include per-test counts when we actually
        # saw any per-test events; otherwise (typical without `go test -v`)
        # only the package elapsed time is known. The "no per-test data"
        # case is surfaced at the response level via testSummary, not here
        # in the metrics dict (which should stay numeric).
        metric_payload: dict[str, Any] = {
            "v": "metric",
            "section": pkg,
            "elapsedSec": elapsed,
        }
        if self._verbose and self._tests:
            metric_payload["testsPass"] = passed
            metric_payload["testsFail"] = failed
            metric_payload["testsSkip"] = skipped
        out.append(
            ParsedEvent(
                line_no=line_no or start_line,
                at=fallback_at,
                kind="metric",
                section=pkg,
                payload=metric_payload,
            )
        )

        end_payload: dict[str, Any] = {"v": "section_end", "name": pkg, "status": status}
        if reason:
            end_payload["reason"] = reason
        out.append(
            ParsedEvent(
                line_no=line_no or start_line,
                at=fallback_at,
                kind="section_end",
                section=pkg,
                payload=end_payload,
            )
        )

        # Reset state for next package
        self._tests = []
        self._verbose = False
        self._current_test = None
        self._in_detail_block = False
        self._fail_details = {}
        return out
