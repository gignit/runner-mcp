from __future__ import annotations

import sys
from typing import Any

from .identity import PREFIX
from .parsing import Section
from .settings import (
    TEST_FAILURE_DETAIL_CAP,
    TEST_FAILURES_INLINE_CAP,
    TEST_SLOWEST_PACKAGES,
)


def _build_test_summary(
    *,
    run_id: str,
    sections: list[Section],
    parser_used: str,
    terminal: bool,
    failed_names: list[str],
    suites: list[tuple[int, int, int]],
) -> dict[str, Any]:
    """Normalize Go and pytest results for status and section drill-down.

    Green runs collapse to counts + a few slowest packages. Red runs inline
    each failing test's assertion detail (bounded) plus a logRef pointer
    into stdout.log so the agent can drill into the full package output
    without a guess.
    """
    total_pass = total_fail = total_skip = 0
    per_test_known = False
    failures: list[dict[str, Any]] = []
    slowest: list[dict[str, Any]] = []
    occurrences: dict[str, int] = {}
    next_calls: list[dict[str, Any]] = []

    for sec in sections:
        occurrences[sec.name] = occurrences.get(sec.name, 0) + 1
        m = sec.metrics or {}
        if not suites and "testsPass" in m:
            counts = (m["testsPass"], m.get("testsFail", 0), m.get("testsSkip", 0))
            if all(isinstance(n, int) and n >= 0 for n in counts):
                per_test_known = True
                total_pass += counts[0]
                total_fail += counts[1]
                total_skip += counts[2]

        elapsed = m.get("elapsedSec")
        if isinstance(elapsed, (int, float)) and 0 < elapsed <= sys.float_info.max:
            slowest.append({"name": sec.name, "durationSec": round(float(elapsed), 3)})

        # Collect failing tests + their captured assertion-detail lines.
        # build_sections tags failing test events with testStatus=="fail"
        # and failure-detail lines with eventKind=="failure-detail", both
        # carrying the owning test name.
        # An interrupted package can already have emitted test failures.
        if sec.status in ("failed", "unknown"):
            # Group failure-detail lines by test name for inlining.
            detail_by_test: dict[str, list[str]] = {}
            failing_tests: list[str] = []
            for ev in sec.events:
                if ev.get("eventKind") == "failure-detail" and ev.get("test"):
                    detail_by_test.setdefault(ev["test"], []).append(ev.get("msg", ""))
                elif ev.get("testStatus") in ("fail", "error") and ev.get("test"):
                    failing_tests.append(ev["test"])

            log_ref = {
                "section": sec.name,
                "fromLine": sec.line_start,
                "toLine": sec.line_end if sec.line_end is not None else sec.line_start,
            }

            if failing_tests or sec.status == "failed":
                args: dict[str, Any] = {"runId": run_id, "name": sec.name}
                if occurrences[sec.name] > 1:
                    args["occurrence"] = occurrences[sec.name]
                    log_ref["occurrence"] = occurrences[sec.name]
                next_calls.append({
                    "tool": f"{PREFIX}_section",
                    "args": args,
                    "purpose": f"Full output for failed package {sec.name}.",
                })
            if failing_tests:
                for tname in failing_tests:
                    detail = detail_by_test.get(tname, [])
                    entry: dict[str, Any] = {
                        "package": sec.name,
                        "test": tname,
                        "logRef": log_ref,
                    }
                    if detail:
                        entry["detail"] = detail[:TEST_FAILURE_DETAIL_CAP]
                        if len(detail) > TEST_FAILURE_DETAIL_CAP:
                            entry["detailTruncated"] = len(detail) - TEST_FAILURE_DETAIL_CAP
                    failures.append(entry)
            elif sec.status == "failed":
                # Package failed without per-test attribution (build failure,
                # or no -v). Surface a package-level failure with its reason.
                entry = {
                    "package": sec.name,
                    "logRef": log_ref,
                }
                if sec.reason:
                    entry["reason"] = sec.reason
                failures.append(entry)

    # Slowest packages: descending by duration, small cap. Green-run signal.
    slowest.sort(key=lambda s: s["durationSec"], reverse=True)
    slowest = slowest[:TEST_SLOWEST_PACKAGES]

    # Package counts by ACTUAL section status. An `unknown` section is an
    # in-flight / incomplete unit (a package still running when polled, or a
    # crash before its summary line) -- it must NOT be counted as passed, or
    # a mid-run poll reads as "all green" while work is still happening.
    pkg_passed = sum(1 for s in sections if s.status == "ok")
    pkg_failed = sum(1 for s in sections if s.status == "failed")
    pkg_incomplete = sum(1 for s in sections if s.status not in ("ok", "failed"))
    packages: dict[str, Any] = {
        "run": len(sections),
        "passed": pkg_passed,
        "failed": pkg_failed,
    }
    if pkg_incomplete:
        packages["incomplete"] = pkg_incomplete
    summary: dict[str, Any] = {
        "framework": parser_used,
        "packages": packages,
    }

    if suites:
        total_pass, total_fail, total_skip = map(sum, zip(*suites))
        per_test_known = True
    tests_block: dict[str, Any] = {
        "perTestCountsAvailable": per_test_known,
    }
    if per_test_known:
        tests_block["passed"] = total_pass
        tests_block["failed"] = total_fail
        tests_block["skipped"] = total_skip
    else:
        tests_block["hint"] = (
            "Per-test counts unavailable (no -v). Package-level pass/fail is "
            "authoritative; see packages.run / packages.failed."
        )
    summary["tests"] = tests_block

    # Inline failures (bounded), then advertise drill-downs for the rest.
    if failures:
        inlined = failures[:TEST_FAILURES_INLINE_CAP]
        summary["failures"] = inlined
        if len(failures) > TEST_FAILURES_INLINE_CAP:
            summary["failuresTruncated"] = len(failures) - TEST_FAILURES_INLINE_CAP
        summary["nextCalls"] = next_calls

    # Status: distinguish real outcomes so an agent never misreads a clean
    # multi-package run (no -v) as "no tests ran" -- nor a mid-run poll (with
    # in-flight packages) as "all passed".
    if pkg_failed > 0 or total_fail > 0:
        # A failure is authoritative even if other packages are still running.
        summary["status"] = "failed"
    elif pkg_incomplete > 0:
        # Packages still in flight (or crashed pre-summary) and nothing has
        # failed yet: the outcome is not final. Response-level state/result/
        # terminal say whether the process is done; this says the test
        # outcome is still open.
        summary["status"] = "incomplete" if terminal else "running"
    elif suites and not (total_pass or total_fail or total_skip):
        summary["status"] = "no_tests"
    elif per_test_known and total_pass > 0:
        summary["status"] = "passed"
    elif len(sections) > 0:
        # Packages tested, all ok, no per-test breakdown (typical
        # `go test ./...` without -v). This IS a successful run.
        summary["status"] = "packages_ok"
    else:
        summary["status"] = "no_tests"

    # Slowest packages only on an otherwise-clean run and only when they
    # carry signal (omitted entirely when empty or when there are failures
    # to focus on).
    if not failed_names and slowest:
        summary["slowestPackages"] = slowest

    return summary
