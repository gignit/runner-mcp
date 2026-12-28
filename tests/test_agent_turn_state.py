"""A sub-agent turn's outcome and its backend process are separate facts.

These tests pin the contract every reader shares: once the backend has
emitted its final reply (or a terminal error) the response is terminal, no
matter whether the process has exited yet, while `state` / `exitCode` keep
describing the process.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from core import (
    conversations,
    lifecycle,
    polling,
    scoreboard,
    settings,
    storage,
    supervisor,
)


def ndjson(*events: dict[str, Any]) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


STEP_START = {"type": "step_start", "sessionID": "ses_test", "part": {"type": "step-start"}}
TOOL = {
    "type": "tool_use",
    "part": {"type": "tool", "tool": "bash", "state": {"status": "completed", "output": "ok"}},
}
ERROR = {"type": "error", "error": {"name": "APIError", "data": {"message": "Rate limited"}}}


def text(body: str) -> dict[str, Any]:
    return {"type": "text", "part": {"type": "text", "text": body}}


def finish(reason: str) -> dict[str, Any]:
    return {
        "type": "step_finish",
        "part": {"type": "step-finish", "reason": reason, "tokens": {"total": 42}},
    }


COMPLETE_TURN = ndjson(STEP_START, text("the answer"), finish("stop"))
RUNNING_TURN = ndjson(STEP_START, TOOL, finish("tool-calls"))
INTERRUPTED_TURN = ndjson(STEP_START, TOOL, ERROR)


class AgentRunCase(unittest.TestCase):
    """A fake sub-agent run dir, optionally backed by a live dummy process."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run_root = Path(self.temp.name) / ".runner"
        self.run_root.mkdir()
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self._reap)
        # Keep the wait loops instant; no test relies on real elapsed time.
        fast = mock.patch.object(polling, "_next_poll_interval", return_value=0.01)
        fast.start()
        self.addCleanup(fast.stop)

    def _reap(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()

    def live_pid(self) -> int:
        # Own session => own process group, so a kill of the run's group
        # cannot reach the test process.
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=sys.platform != "win32"
        )
        self.procs.append(proc)
        return proc.pid

    def make_run(
        self,
        stderr: str,
        *,
        pid: int | None,
        exit_code: int | None = None,
        agent: bool = True,
        turn_stderr_byte: int = 0,
    ) -> Path:
        run_id = storage.gen_run_id()
        rdir = self.run_root / run_id
        rdir.mkdir()
        (rdir / settings.FILE_STDOUT).write_text("rendered\n", encoding="utf-8")
        (rdir / settings.FILE_STDERR).write_text(stderr, encoding="utf-8")
        now = int(time.time())
        meta: dict[str, Any] = {
            "runId": run_id,
            "generation": run_id,
            "runRoot": str(rdir),
            "pidCreatedAt": lifecycle.process_stamp(pid) if pid else None,
            "name": "opencode-agent-1",
            "startedAt": now - 5,
            "endedAt": None if pid else now,
            "exitCode": exit_code,
            "state": "running" if pid else "exited",
            "pid": pid or 0,
            "parser": "none",
            "blockingMode": True,
        }
        if settings.IS_WINDOWS and pid:
            # Exercise the same Job Object termination path as a real run.
            kernel = settings._win._k32
            job = kernel.CreateJobObjectW(None, run_id)
            self.assertTrue(job)
            self.addCleanup(kernel.CloseHandle, job)
            proc = next(child for child in self.procs if child.pid == pid)
            self.assertTrue(kernel.AssignProcessToJobObject(job, int(proc._handle)))
            meta["jobName"] = run_id
        if agent:
            meta.update(
                {
                    "agentRuntime": "opencode",
                    "agentTurnCount": 1,
                    "agentTurnCursors": [
                        {
                            "turn": 1,
                            "startedAt": now - 5,
                            "stdoutByte": 0,
                            "stderrByte": turn_stderr_byte,
                            "stdoutLine": 0,
                            "stderrLine": 0,
                        }
                    ],
                }
            )
        storage._atomic_write_json(rdir / settings.FILE_META, meta)
        return rdir

    def meta(self, rdir: Path) -> dict[str, Any]:
        return json.loads((rdir / settings.FILE_META).read_text(encoding="utf-8"))

    def _call(self, fn, args: argparse.Namespace, rdir: Path | None) -> Any:
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            if rdir is not None:
                stack.enter_context(
                    mock.patch.object(sys.modules[fn.__module__], "_resolve_run_dir", return_value=rdir)
                )
            stack.enter_context(mock.patch.object(scoreboard, "scope_root", return_value=self.run_root))
            stack.enter_context(contextlib.redirect_stdout(out))
            self.assertEqual(fn(args), 0)
        return json.loads(out.getvalue())

    def status(self, rdir: Path, *, wait: bool | None) -> dict[str, Any]:
        args = argparse.Namespace(
            run_id=rdir.name,
            cwd=None,
            wait=wait,
            agent=None,
            since=None,
            verbose=False,
            pretty=False,
            grep=None,
        )
        return self._call(polling.cmd_status, args, rdir)

    def poll(self, rdir: Path) -> dict[str, Any]:
        """The dispatch tool's poll mode: runId alone, no ask."""
        args = argparse.Namespace(
            run_id=rdir.name, ask=None, agent=None, cwd=None, pretty=False, model=None, blocking=True
        )
        return self._call(conversations.cmd_agent, args, rdir)

    def list_entry(self, rdir: Path) -> dict[str, Any]:
        args = argparse.Namespace(cwd=None, state=None, name=None, limit=None, pretty=False)
        runs = self._call(scoreboard.cmd_list, args, None)
        return next(r for r in runs if r["runId"] == rdir.name)


class CompleteTurnWithLiveProcessTests(AgentRunCase):
    def assert_final(self, response: dict[str, Any]) -> None:
        self.assertIs(response["terminal"], True)
        self.assertEqual(response["result"], "success")
        self.assertEqual(response["finalReply"]["text"], "the answer")
        # Truthful about the process...
        self.assertEqual(response["state"], "running")
        self.assertIsNone(response["exitCode"])
        self.assertEqual(response["agent"]["turnState"], "complete")
        self.assertIs(response["agent"]["processAlive"], True)
        self.assertIn("processNote", response["agent"])
        # ...and unambiguous that there is nothing left to wait for.
        for key in ("pollAfterSec", "stalledForSec", "stillRunning", "followUp"):
            self.assertNotIn(key, response)

    def test_status_without_wait(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        self.assert_final(self.status(rdir, wait=False))

    def test_status_wait_returns_without_waiting_for_exit(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        started = time.time()
        self.assert_final(self.status(rdir, wait=True))
        self.assert_final(self.status(rdir, wait=None))  # blockingMode default
        self.assertLess(time.time() - started, 5)

    def test_poll_mode(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        self.assert_final(self.poll(rdir))

    def test_entry_points_agree(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        decision = ("state", "terminal", "result", "exitCode", "finalReply", "agent")
        polled = self.poll(rdir)
        for wait in (False, True):
            status = self.status(rdir, wait=wait)
            self.assertEqual({k: status.get(k) for k in decision}, {k: polled.get(k) for k in decision})

    def test_finished_turn_age_does_not_grow_with_later_polls(self) -> None:
        for pid in (self.live_pid(), None):
            with self.subTest(lingering=bool(pid)):
                rdir = self.make_run(COMPLETE_TURN, pid=pid, exit_code=None if pid else 0)
                started = self.meta(rdir)["startedAt"]
                os.utime(rdir / settings.FILE_STDERR, (started + 3, started + 3))
                with mock.patch("time.time", return_value=started + 3600):
                    response = self.status(rdir, wait=False)
                self.assertEqual(response["agent"]["turnDurationSec"], 3)
                self.assertEqual(response["durationSec"], 3600 if pid else 5)
                self.assertTrue(response["terminal"])

    def test_process_is_left_alone(self) -> None:
        pid = self.live_pid()
        rdir = self.make_run(COMPLETE_TURN, pid=pid)
        self.status(rdir, wait=True)
        self.poll(rdir)
        self.assertIsNone(self.procs[0].poll())
        self.assertIsNone(self.meta(rdir).get("killedAt"))

    def test_after_process_exit_reply_is_unchanged(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=None, exit_code=0)
        for response in (self.status(rdir, wait=True), self.poll(rdir)):
            self.assertIs(response["terminal"], True)
            self.assertEqual(response["state"], "exited")
            self.assertEqual(response["result"], "success")
            self.assertEqual(response["exitCode"], 0)
            self.assertEqual(response["finalReply"]["text"], "the answer")
            self.assertEqual(response["agent"]["turnState"], "complete")
            self.assertNotIn("processAlive", response["agent"])


class RunningTurnTests(AgentRunCase):
    def test_recoverable_diagnostics_do_not_kill_a_live_provider(self):
        warning = "warning: failed to refresh the model cache\n"
        reconnect = ndjson({"type": "error", "message": "Reconnecting... 1/5"})
        for name, diagnostic in (
            ("codex", warning + reconnect),
            ("claude", "API Error: 529 overloaded_error\n"),
            ("grok", "HTTP 429 rate limit\n"),
        ):
            with self.subTest(agent=name):
                rdir = self.make_run(diagnostic, pid=self.live_pid())
                storage._atomic_write_json(rdir / settings.FILE_META, dict(self.meta(rdir), agentRuntime=name))
                view = self.status(rdir, wait=False)
                self.assertEqual(view["agent"]["turnState"], "running")
                self.assertTrue(view["agent"]["backendErrors"])
                self.assertIsNone(self.procs[-1].poll())
                events = json.loads((Path(__file__).parent / "agents" / f"{name}.json").read_text())
                with (rdir / settings.FILE_STDERR).open("a") as stream:
                    stream.write(ndjson(*events["success"]).replace("$REPLY", "recovered"))
                self.assertEqual(self.status(rdir, wait=False)["finalReply"]["text"], "recovered")

    def test_incomplete_tool_output_cannot_interrupt_a_live_turn(self):
        partial = '{"type":"item.completed","item":{"aggregated_output":"api error: rate limit'
        for name in settings._agents_module().names():
            with self.subTest(name=name):
                rdir = self.make_run("null\n[]\n" + partial, pid=self.live_pid())
                storage._atomic_write_json(
                    rdir / settings.FILE_META, dict(self.meta(rdir), agentRuntime=name)
                )
                response = self.status(rdir, wait=False)
                self.assertFalse(response["terminal"])
                self.assertIsNone(self.procs[-1].poll())

    def test_in_flight_turn_is_not_terminal(self) -> None:
        rdir = self.make_run(RUNNING_TURN, pid=self.live_pid())
        response = self.status(rdir, wait=False)
        self.assertIs(response["terminal"], False)
        self.assertIsNone(response["result"])
        self.assertEqual(response["agent"]["turnState"], "running")
        self.assertNotIn("processAlive", response["agent"])
        self.assertIn("pollAfterSec", response)
        self.assertNotIn("finalReply", response)

    def test_elapsed_wait_attaches_still_running(self) -> None:
        rdir = self.make_run(RUNNING_TURN, pid=self.live_pid())
        with mock.patch.object(polling, "BLOCKING_WAIT_SEC", 0):
            for response in (self.status(rdir, wait=True), self.poll(rdir)):
                self.assertIs(response["terminal"], False)
                self.assertIs(response["stillRunning"], True)
                self.assertIn("followUp", response)
        self.assertIsNone(self.procs[0].poll())

    def test_new_turn_cursor_hides_prior_final_reply(self) -> None:
        # Turn 1's reply is in the append-only log; turn 2 starts after it.
        rdir = self.make_run(
            COMPLETE_TURN, pid=self.live_pid(), turn_stderr_byte=len(COMPLETE_TURN.encode())
        )
        response = self.status(rdir, wait=False)
        self.assertIs(response["terminal"], False)
        self.assertEqual(response["agent"]["turnState"], "running")
        self.assertNotIn("finalReply", response)


class InterruptedTurnTests(AgentRunCase):
    def assert_interrupted(self, response: dict[str, Any], rdir: Path) -> None:
        self.assertIs(response["terminal"], True)
        self.assertEqual(response["result"], "interrupted")
        self.assertEqual(response["agent"]["turnState"], "interrupted")
        self.assertIs(response["agent"]["interrupted"], True)
        self.assertIn("ask='continue'", response["followUp"])
        self.assertNotIn("stillRunning", response)
        self.assertNotIn("pollAfterSec", response)
        # The wedged backend was reaped, and the response says so.
        self.assertEqual(response["state"], "exited")
        self.assertNotIn("processAlive", response["agent"])
        self.assertIsNotNone(self.meta(rdir).get("killedAt"))
        self.assertIsNotNone(self.procs[-1].wait(timeout=5))

    def test_status_without_wait(self) -> None:
        rdir = self.make_run(INTERRUPTED_TURN, pid=self.live_pid())
        self.assert_interrupted(self.status(rdir, wait=False), rdir)

    def test_status_wait(self) -> None:
        rdir = self.make_run(INTERRUPTED_TURN, pid=self.live_pid())
        self.assert_interrupted(self.status(rdir, wait=True), rdir)

    def test_poll_mode(self) -> None:
        rdir = self.make_run(INTERRUPTED_TURN, pid=self.live_pid())
        self.assert_interrupted(self.poll(rdir), rdir)


class ExitedWithoutReplyTests(AgentRunCase):
    def test_clean_exit_without_reply_is_failed(self) -> None:
        # exitCode 0 alone must not read as success: there is no reply.
        rdir = self.make_run(RUNNING_TURN, pid=None, exit_code=0)
        for response in (self.status(rdir, wait=True), self.poll(rdir)):
            self.assertIs(response["terminal"], True)
            self.assertEqual(response["state"], "exited")
            self.assertEqual(response["result"], "failed")
            self.assertEqual(response["agent"]["turnState"], "failed")
            self.assertNotIn("finalReply", response)


class RegularRunTests(AgentRunCase):
    def test_non_agent_runs_follow_the_process(self) -> None:
        running = self.make_run("", pid=self.live_pid(), agent=False)
        response = self.status(running, wait=False)
        self.assertIs(response["terminal"], False)
        self.assertNotIn("agent", response)
        self.assertIn("pollAfterSec", response)

        exited = self.make_run("", pid=None, exit_code=0, agent=False)
        response = self.status(exited, wait=True)
        self.assertIs(response["terminal"], True)
        self.assertEqual(response["result"], "success")
        self.assertNotIn("agent", response)


class ListTests(AgentRunCase):
    def age_streams(self, rdir: Path) -> None:
        old = time.time() - settings.AGENT_STALL_SEC - 60
        for name in (settings.FILE_STDOUT, settings.FILE_STDERR):
            os.utime(rdir / name, (old, old))

    def test_complete_turn_with_live_process_lingers_not_stalls(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        self.age_streams(rdir)
        entry = self.list_entry(rdir)
        self.assertEqual(entry["state"], "running")
        self.assertEqual(entry["result"], "success")
        self.assertEqual(entry["agent"]["turnState"], "complete")
        self.assertIs(entry["processLingering"], True)
        self.assertIs(entry["agent"]["processLingering"], True)
        self.assertGreaterEqual(entry["idleSec"], settings.AGENT_STALL_SEC)
        self.assertNotIn("stalled", entry)
        self.assertNotIn("stalled", entry["agent"])
        # Not cached while the process is alive, and never killed by a list.
        self.assertFalse((rdir / settings.FILE_LIST_CACHE).exists())
        self.assertIsNone(self.procs[0].poll())

    def test_silent_in_flight_turn_is_still_stalled(self) -> None:
        rdir = self.make_run(RUNNING_TURN, pid=self.live_pid())
        self.age_streams(rdir)
        entry = self.list_entry(rdir)
        self.assertEqual(entry["agent"]["turnState"], "running")
        self.assertIsNone(entry["result"])
        self.assertIs(entry["stalled"], True)
        self.assertNotIn("processLingering", entry)

    def test_active_provider_stream_counts_as_progress_in_status_and_list(self) -> None:
        rdir = self.make_run(RUNNING_TURN, pid=self.live_pid())
        now = int(time.time())
        storage._atomic_write_json(rdir / settings.FILE_META, dict(self.meta(rdir), startedAt=now - 600))
        for stream in (settings.FILE_STDOUT, settings.FILE_STDERR):
            with self.subTest(stream=stream):
                self.age_streams(rdir)
                os.utime(rdir / stream, (now, now))
                status = self.status(rdir, wait=False)
                self.assertEqual(status["lastEventAt"], now)
                self.assertLess(status.get("stalledForSec", 0), 60)
                self.assertNotIn("stalled", self.list_entry(rdir))
        self.age_streams(rdir)
        self.assertGreaterEqual(self.status(rdir, wait=False)["stalledForSec"], settings.AGENT_STALL_SEC)

    def test_interrupted_turn_is_listed_without_killing(self) -> None:
        rdir = self.make_run(INTERRUPTED_TURN, pid=self.live_pid())
        entry = self.list_entry(rdir)
        self.assertEqual(entry["agent"]["turnState"], "interrupted")
        self.assertEqual(entry["result"], "interrupted")
        self.assertIs(entry["processLingering"], True)
        self.assertIsNone(self.procs[0].poll())

    def test_exited_run_is_cached_with_turn_state(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=None, exit_code=0)
        first = self.list_entry(rdir)
        self.assertEqual(first["state"], "exited")
        self.assertEqual(first["agent"]["turnState"], "complete")
        self.assertNotIn("processLingering", first)
        self.assertTrue((rdir / settings.FILE_LIST_CACHE).exists())
        self.assertEqual(self.list_entry(rdir)["agent"]["turnState"], "complete")


class FinalizeRunTests(AgentRunCase):
    def finalize(self, rdir: Path, pid: int | None) -> None:
        stale = dict(self.meta(rdir), pid=4242)  # what the old wrapper holds
        supervisor._finalize_run(rdir / settings.FILE_META, rdir / settings.FILE_STDOUT, 0, stale, pid=pid)

    def test_stale_finalizer_leaves_new_turn_meta_untouched(self) -> None:
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        before = self.meta(rdir)
        self.finalize(rdir, pid=4242)  # meta.pid is the new turn's
        self.assertEqual(self.meta(rdir), before)

    def test_stale_finalizer_skips_meta_awaiting_its_new_pid(self) -> None:
        # cmd_agent has written the next turn's meta; its process has not
        # recorded a pid yet.
        rdir = self.make_run(COMPLETE_TURN, pid=self.live_pid())
        fresh = {k: v for k, v in self.meta(rdir).items() if k != "pid"}
        fresh["state"] = "starting"
        storage._atomic_write_json(rdir / settings.FILE_META, fresh)
        self.finalize(rdir, pid=4242)
        self.assertEqual(self.meta(rdir), fresh)

    def test_own_finalizer_records_exit(self) -> None:
        pid = self.live_pid()
        rdir = self.make_run(COMPLETE_TURN, pid=pid)
        self.finalize(rdir, pid=pid)
        meta = self.meta(rdir)
        self.assertEqual(meta["state"], "exited")
        self.assertEqual(meta["exitCode"], 0)
        self.assertEqual(meta["result"], "success")
        self.assertEqual(meta["pid"], pid)

    def test_killed_run_keeps_its_kill_record(self) -> None:
        pid = self.live_pid()
        rdir = self.make_run(COMPLETE_TURN, pid=pid)
        killed = dict(self.meta(rdir), killedAt=123, state="exited", exitCode=-9)
        storage._atomic_write_json(rdir / settings.FILE_META, killed)
        self.finalize(rdir, pid=pid)
        self.assertEqual(self.meta(rdir), killed)


if __name__ == "__main__":
    unittest.main()
