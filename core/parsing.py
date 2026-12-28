from __future__ import annotations

import itertools
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.runnerlog import WIRE_PREFIX, validate_event

from .adapters.base import OutputAdapter, ParsedEvent, _read_log_line
from .adapters.gotest import GoTestAdapter
from .adapters.pytest import PytestAdapter


def _decode_marker(raw: str, fallback: int) -> tuple[dict[str, Any], int]:
    """Reject unusable markers before they reach status, section and list readers."""
    payload = json.loads(raw)
    validate_event(payload)
    # Only an adapter can mark a section as synthesized from a test suite.
    if payload["v"] == "section_start":
        payload.pop("synth", None)
    at = int(payload.get("ts") or fallback)
    if "ts" in payload:
        time.localtime(at)  # Must also be representable when rendering a section.
    # Python accepts non-finite numbers and unpaired surrogates on input.
    # Neither can be forwarded reliably over the UTF-8 JSON transport.
    json.dumps(payload, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return payload, at


def parse_events(stdout_path: Path, parser_hint: str = "auto") -> list[ParsedEvent]:
    """Stream-parse stdout.log line by line, return all protocol events.

    Two parse modes coexist:
      1. Marker mode: lines starting with `::run:: ` are
         parsed as the script's own protocol events. Manual instrumentation
         disables automatic detection when found in the sniff window.
      2. Adapter mode: when no markers appear in early output and an
         OutputAdapter recognizes the format (e.g. `go test`), synthetic
         events are generated from raw output. Section attribution and
         everything downstream (status, drill-down, grep) work unchanged.

    `parser_hint` controls adapter selection:
      - "auto" (default): if no markers appear in the first ADAPTER_SNIFF_LINES
        lines and an adapter sniffs successfully, that adapter is used.
      - "none": disable adapters; only marker mode.
      - "<adapter-name>" (e.g. "go-test"): force that adapter regardless of
        sniff result. Useful when output is interleaved with other text.
    """
    events: list[ParsedEvent] = []
    if not stdout_path.exists():
        return events

    current_section: str | None = None
    file_mtime = int(stdout_path.stat().st_mtime)

    # Stream the file: buffer only the first ADAPTER_SNIFF_LINES lines to
    # decide marker-vs-adapter mode, then walk the rest line by line. The
    # full log is never materialized in memory at once (list runs over
    # large histories would otherwise load every run's whole stdout.log).
    with stdout_path.open("r", encoding="utf-8", errors="replace") as f:
        head: list[str] = []
        for line in f:
            head.append(line)
            if len(head) >= ADAPTER_SNIFF_LINES:
                break

        # Decide whether to engage an adapter
        has_markers = any(_read_log_line(line).startswith(WIRE_PREFIX) for line in head)
        adapter: OutputAdapter | None = None
        if parser_hint != "none":
            if parser_hint == "auto":
                if not has_markers:
                    adapter = _select_adapter([_read_log_line(l) for l in head])
            elif parser_hint:
                adapter = _ADAPTERS_BY_NAME.get(parser_hint)
                if adapter is not None:
                    adapter = adapter.__class__()  # fresh instance for stateful parsing

        # Walk lines (sniffed head first, then the rest of the stream),
        # dispatch to marker parser or adapter. Every line is normalized once
        # here (ANSI stripped, newline trimmed) so adapters + everything
        # derived from them -- testSummary, failure detail, msgs -- are clean
        # without each call site stripping. `::run::` markers are plain ASCII,
        # so normalization never affects marker detection or payloads.
        for line_no, raw_line in enumerate(itertools.chain(head, f), start=1):
            line = _read_log_line(raw_line)
            if line.startswith(WIRE_PREFIX):
                payload_str = line[len(WIRE_PREFIX) :]
                try:
                    payload, at = _decode_marker(payload_str, file_mtime)
                except (ValueError, TypeError, OverflowError, OSError, RecursionError):
                    events.append(
                        ParsedEvent(
                            line_no=line_no,
                            at=file_mtime,
                            kind="malformed",
                            section=current_section,
                            payload={"raw": payload_str},
                        )
                    )
                    continue

                verb = payload["v"]
                section = payload.get("section") or current_section
                if verb == "section_start":
                    section = payload.get("name") or section
                    current_section = section
                elif verb == "section_end":
                    section = payload.get("name") or section
                    if current_section == section:
                        current_section = None

                events.append(
                    ParsedEvent(
                        line_no=line_no,
                        at=at,
                        kind=verb,
                        section=section,
                        payload=payload,
                    )
                )
            elif adapter is not None:
                for ev in adapter.feed(line, line_no, file_mtime):
                    # Track section attribution for adapter-synthesized events too
                    if ev.kind == "section_start":
                        current_section = ev.section
                    elif ev.kind == "section_end":
                        if current_section == ev.section:
                            current_section = None
                    events.append(ev)

    if adapter is not None:
        for ev in adapter.finalize(file_mtime):
            if ev.kind == "section_start":
                current_section = ev.section
            elif ev.kind == "section_end":
                if current_section == ev.section:
                    current_section = None
            events.append(ev)

    return events


# Lines of stdout to scan when deciding whether to engage an adapter
ADAPTER_SNIFF_LINES = 60


_ADAPTERS: list[type[OutputAdapter]] = [GoTestAdapter, PytestAdapter]


_ADAPTERS_BY_NAME: dict[str, OutputAdapter] = {a().name: a() for a in _ADAPTERS}


def _select_adapter(early_lines: list[str]) -> OutputAdapter | None:
    """Run sniff() on each registered adapter; first match wins."""
    for cls in _ADAPTERS:
        inst = cls()
        if inst.sniff(early_lines):
            return inst
    return None


@dataclass
class Section:
    name: str
    started_at: int
    ended_at: int | None = None
    status: str = "running"  # running | ok | failed | unknown
    exit_code: int | None = None
    reason: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    last_event_msg: str | None = None
    line_start: int = 0  # stdout.log line where section_start was emitted
    line_end: int | None = None  # stdout.log line where section_end was emitted

    @property
    def duration_sec(self) -> float:
        # Prefer the metrics-reported elapsedSec when available -- adapter
        # sections (e.g. go-test) report sub-second precision there, while
        # started_at/ended_at are integer wall-clock seconds. Without this,
        # any section that ran in <1s would report durationSec: 0.
        elapsed = self.metrics.get("elapsedSec") if isinstance(self.metrics, dict) else None
        if isinstance(elapsed, (int, float)) and 0 <= elapsed <= sys.float_info.max:
            return float(elapsed)
        end = self.ended_at if self.ended_at is not None else int(time.time())
        return float(max(0, end - self.started_at))


def build_sections(events: list[ParsedEvent]) -> list[Section]:
    """Walk parsed events and build the ordered list of sections.

    Sections appear in the order they were started. A section without a
    matching section_end gets status="running" (if active) or "unknown"
    (if the run terminated).
    """
    sections: list[Section] = []
    by_name: dict[str, Section] = {}

    for ev in events:
        if ev.kind == "section_start":
            name = ev.payload.get("name") or ev.section
            if not name:
                continue
            sec = Section(
                name=name,
                started_at=ev.at,
                line_start=ev.line_no,
            )
            sections.append(sec)
            by_name[name] = sec

        elif ev.kind == "section_end":
            name = ev.payload.get("name") or ev.section
            if not name or name not in by_name:
                # Closing a section we never saw open: skip gracefully
                continue
            sec = by_name[name]
            sec.ended_at = ev.at
            status = ev.payload.get("status", "ok")
            sec.status = status
            if "exit" in ev.payload:
                try:
                    sec.exit_code = int(ev.payload["exit"])
                except (TypeError, ValueError):
                    pass
            if "reason" in ev.payload:
                sec.reason = str(ev.payload["reason"])
            sec.line_end = ev.line_no

        elif ev.kind == "metric":
            name = ev.payload.get("section") or ev.section
            if name and name in by_name:
                # Merge all metric kv pairs (everything except v/section/ts)
                kvs = {k: v for k, v in ev.payload.items() if k not in ("v", "section", "ts")}
                by_name[name].metrics.update(kvs)

        elif ev.kind == "event":
            name = ev.payload.get("section") or ev.section
            if name and name in by_name:
                msg = ev.payload.get("msg", "")
                ts_str = time.strftime("%H:%M:%S", time.localtime(ev.at))
                entry: dict[str, Any] = {
                    "at": ev.at,
                    "ts": ts_str,
                    "msg": msg,
                    "lineNo": ev.line_no,
                }
                # Preserve adapter-tagged test status / failure-detail kind so
                # downstream consumers (cmd_section) can filter passing tests.
                test_name = ev.payload.get("test")
                if isinstance(test_name, str) and test_name:
                    entry["test"] = test_name
                test_status = ev.payload.get("status")
                if test_status:
                    entry["testStatus"] = test_status
                event_kind = ev.payload.get("kind")
                if event_kind:
                    entry["eventKind"] = event_kind
                by_name[name].events.append(entry)
                by_name[name].last_event_msg = msg

    return sections
