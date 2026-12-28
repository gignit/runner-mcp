"""Regression tests for process ownership, storage transactions and schema validation."""

import argparse
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import (
    capture,
    cli,
    execution,
    lifecycle,
    logs,
    maintenance,
    polling,
    queries,
    response,
    scoreboard,
    search,
    storage,
    supervisor,
)
from core.protocol import arguments
from lib import agents


class TransactionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.rid = storage.gen_run_id()
        self.path = self.home / ".runner" / self.rid
        self.path.mkdir(parents=True)
        self.meta = self.path / "meta.json"
        self.before = dict(
            runId=self.rid,
            runRoot=str(self.path),
            generation="A",
            state="running",
            pid=1234,
            pidCreatedAt="fixture",
            cmd="fixture",
            cwd=str(self.home),
            blockingMode=False,
        )
        storage._atomic_write_json(self.meta, self.before)
        for item, value in (("STATE_HOME", self.home), ("RUNNER_INDEX_FILE", self.home / "index.sqlite")):
            mock = patch.object(storage, item, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.args = argparse.Namespace(run_id=self.rid, cwd=str(self.home), older_than=0, result=None)
        (self.home / ".git").mkdir()

    @unittest.skipIf(os.name == "nt", "POSIX launch fixture")
    def test_launch_failure_does_not_leave_starting_metadata(self):
        for target, error in (
            ("_index_register", sqlite3.OperationalError("locked")),
            ("_launch_posix", OSError("spawn failed")),
        ):
            with self.subTest(target=target), patch.object(supervisor, target, side_effect=error):
                storage._atomic_write_json(self.meta, dict(self.before, state="starting", pid=None))
                with self.assertRaises(type(error)):
                    supervisor._spawn_into(self.path, "echo ok", str(self.home), "example", self.rid)
                record = json.loads(self.meta.read_text())
                self.assertEqual(record["state"], "exited")
                self.assertEqual(record["result"], "failed")
                self.assertEqual(record["fatalMsg"], str(error))

    def test_pipe_capture_partial_write_and_failure(self):
        class ShortWriter(io.BytesIO):
            def write(self, data):
                return super().write(data[:9])

        log = ShortWriter()
        errors = []
        capture.pump_pipe(io.BytesIO(b"hello world" * 500), log, errors)
        self.assertEqual(log.getvalue(), b"hello world" * 500)
        self.assertFalse(errors)
        with patch.object(log, "write", return_value=0) as write:
            capture.pump_pipe(io.BytesIO(b"x" * 70000), log, errors)
            self.assertEqual(write.call_count, 2)
        self.assertEqual(len(errors), 1)
        supervisor._finalize_run(
            self.meta, self.path / "stdout.log", 0, self.before, capture_error=errors[0]
        )
        record = json.loads(self.meta.read_text())
        self.assertEqual((record["result"], record["exitCode"]), ("failed", 0))
        self.assertIn("capture failed", record["fatalMsg"])

    def test_corrupt_entry_and_reader_do_not_block_healthy_history(self):
        storage._atomic_write_json(self.meta, dict(self.before, state="exited", exitCode=0, pid=0))
        bad = self.path.parent / storage.gen_run_id()
        bad.mkdir()
        storage._atomic_write_json(
            bad / "meta.json", dict(self.before, runId=bad.name, runRoot=str(bad), pid="bad")
        )
        self.assertEqual([r["runId"] for r in self.command("list")], [self.rid])
        storage._atomic_write_json(self.path / "tracker.json", {"agents": {"default": {}}})
        self.assertEqual(self.command("status", "--run-id", self.rid)["delta"]["cursor"], 0)
        self.command("purge")
        self.assertTrue(bad.is_dir())

    def test_warning_and_streaming_grep_use_absolute_lines(self):
        log = self.path / "stdout.log"
        log.write_bytes(
            b"x" * 65535 + b"\r\n" + b"rest\r" * 8 + b".\n" * 530000 + b"begin\nERROR one\nERROR two\nend"
        )
        self.assertEqual(logs._count_lines(log), 530013)
        first = response._scan_for_warnings(self.path)["sample"][0]
        results = search._run_grep(self.path, "ERROR", a=1, b=1, limit=1)
        self.assertEqual(results["totalMatches"], 2)
        self.assertTrue(results["truncated"])
        hit = results["matches"][0]
        self.assertEqual(first["lineNo"], 530011)
        self.assertEqual(hit["lineNo"], first["lineNo"])
        self.assertEqual(hit["context"], dict(before=["begin"], after=["ERROR two"]))

    def test_preview_boundary_uses_characters_and_leaves_fitting_lines_unchanged(self):
        lines = ["😀" * 63000, "x" * 1000]
        self.assertFalse(logs.fit_preview([lines], 64000))
        self.assertEqual(lines[0], "😀" * 63000)
        lines[0] += "!"
        self.assertTrue(logs.fit_preview([lines], 64000))
        self.assertEqual(len(lines[0]), 63000)
        self.assertTrue(lines[0].endswith("!"))
        self.assertEqual(lines[1], "x" * 1000)

    def test_agent_diagnostics_share_the_budget_and_leave_the_answer_intact(self):
        answer = "A" * 70000
        reply = dict(text=answer, backendErrors=[str(i) for i in range(10)], recentToolCalls=["B" * 90000])
        data = dict(finalReply=reply)
        search.finish_preview(data, self.path, argparse.Namespace(mcp=True, preview_chars=32000))
        self.assertEqual(reply["text"], answer)
        self.assertEqual(reply["backendErrors"], ["5", "6", "7", "8", "9"])
        self.assertEqual(reply["backendErrorsOmitted"], 5)
        self.assertTrue(data["outputTruncated"])
        self.assertEqual(len(reply["recentToolCalls"][0]), 31995)

    def test_grep_exact_fit_preserves_last_short_match(self):
        (self.path / "stdout.log").write_text("a" * 63998 + "\nab\n")
        result = search._run_grep(self.path, "a")
        self.assertFalse(result["truncated"])
        self.assertEqual(result["matches"][-1]["line"], "ab")

    def test_grep_counts_all_matches_after_context_exhausts_budget(self):
        log = self.path / "stdout.log"
        log.write_text("x" * 70000 + "\nhit\n" + "hit-" * 20000 + "\nhit\n")
        result = search._run_grep(self.path, "hit", b=1)
        self.assertEqual(result["totalMatches"], 3)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["matches"][0]["line"], "hit")
        self.assertNotIn("context", result["matches"][0])
        self.assertLessEqual(sum(len(hit["line"]) for hit in result["matches"]), 64000)

    def test_grep_interrupted_line_stays_in_its_own_turn(self):
        log = self.path / "stdout.log"
        prefix = b"previous\nunfinished"
        log.write_bytes(prefix + b"new\n")
        hit = search._run_grep(
            self.path, ".", line_bounds={"stdout": (1, 2)}, byte_starts={"stdout": len(prefix)}
        )
        self.assertEqual(hit["matches"], [dict(stream="stdout", lineNo=2, line="new")])

    def test_shell_exit_does_not_hide_live_windows_job(self):
        meta = dict(self.before, supervisorPid=5678, supervisorCreatedAt=9012)
        with (
            patch.object(lifecycle, "IS_WINDOWS", True),
            patch.object(lifecycle, "_process_alive", side_effect=[False, True, False, False]) as alive,
            patch.object(lifecycle, "_kill_process_tree", return_value=True) as kill,
        ):
            self.assertTrue(lifecycle.stop_process(meta))
            alive.assert_any_call(5678, 9012)
            kill.assert_called_once_with(meta)

    def test_fast_exit_before_parent_poll(self):
        def finish():
            storage._atomic_write_json(self.meta, dict(self.before, state="exited", exitCode=0))
            return 0

        storage._atomic_write_json(self.meta, dict(self.before, state="starting", pid=None))
        with (
            patch.object(supervisor, "IS_WINDOWS", False),
            patch.object(supervisor, "_launch_posix") as launch,
        ):
            launch.return_value.poll.side_effect = finish
            pid = supervisor._spawn_into(self.path, "echo ok", str(self.home), "example", self.rid)
        self.assertEqual(pid, self.before["pid"])

    def test_exit_during_status_parse(self):
        log = self.path / "stdout.log"
        log.write_text('::run:: {"v":"section_start","name":"build"}\n')
        parse = polling.parse_events

        def finish(*args, **kwargs):
            events = parse(*args, **kwargs)
            if len(events) == 1:
                with log.open("a") as output:
                    output.write('::run:: {"v":"section_end","name":"build","status":"ok"}\n')
                storage._atomic_write_json(self.meta, dict(self.before, state="exited", exitCode=0))
            return events

        with (
            patch.object(lifecycle, "run_alive", side_effect=[True, False]),
            patch.object(polling, "parse_events", side_effect=finish),
        ):
            status = self.command("status", "--run-id", self.rid)
        self.assertEqual(status["sectionsDone"], 1)
        self.assertEqual(status["exitCode"], 0)
        self.assertEqual(status["result"], "success")

    def test_failed_agent_with_successful_renderer_survives_success_purge(self):
        storage._atomic_write_json(
            self.meta,
            dict(self.before, agentRuntime="codex", state="exited", pid=0, result="success", exitCode=0),
        )
        with patch.object(
            maintenance, "_agent_turn_state", return_value={"view": None, "turnState": "failed"}
        ):
            self.assertFalse(self.command("purge", "--result", "failed")["purged"])
        self.assertFalse(self.command("purge", "--result", "success")["purged"])
        self.assertTrue(self.meta.exists())
        self.assertTrue(self.command("purge", "--result", "failed")["purged"])

    def test_failed_signal_does_not_replace_process_or_logs(self):
        log = self.path / "stdout.log"
        log.write_text("preserve")
        with (
            patch.object(lifecycle, "_process_alive", return_value=True),
            patch.object(lifecycle, "_kill_process_tree", return_value=False),
            patch.object(execution, "_spawn_into") as spawn,
        ):
            with self.assertRaises(RuntimeError):
                execution.cmd_restart(self.args)
            with self.assertRaises(RuntimeError):
                lifecycle.cmd_kill(self.args)
            spawn.assert_not_called()
        self.assertEqual(json.loads(self.meta.read_text()), self.before)
        self.assertEqual(log.read_text(), "preserve")

    def test_only_one_kill_claims_the_same_generation(self):
        with (
            patch.object(lifecycle, "_process_alive", side_effect=[True, False, False]),
            patch.object(lifecycle, "_kill_process_tree", return_value=True) as signal,
        ):
            first, second = [lifecycle._kill_run_pgroup(self.path, self.before) for _ in range(2)]
            self.assertEqual(first[0], second[0])
            self.assertTrue(first[1])
            self.assertFalse(second[1])
            signal.assert_called_once()

    def test_concurrent_workers_merge_fields(self):
        code = """from core.storage import update_run
from pathlib import Path
import sys
update_run(Path(sys.argv[1]), {"generation":"A"}, **{sys.argv[2]:True})
"""
        env = dict(os.environ, XDG_STATE_HOME=str(self.home))
        jobs = [
            subprocess.Popen([sys.executable, "-c", code, str(self.path), f"field{i}"], env=env)
            for i in range(10)
        ]
        for job in jobs:
            self.assertEqual(job.wait(timeout=10), 0)
        latest = json.loads(self.meta.read_text())
        self.assertTrue(all(latest[f"field{i}"] for i in range(10)))

    def command(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([*args, "--cwd", str(self.home)]), 0)
        return json.loads(out.getvalue())

    def test_wait_cannot_match_restarted_output(self):
        def replace_run(_):
            storage._atomic_write_json(self.meta, dict(self.before, generation="B"))
            (self.path / "stdout.log").write_text("READY\n")

        with (
            patch.object(lifecycle, "run_alive", return_value=True),
            patch.object(queries, "wait_interval", side_effect=replace_run),
            self.assertRaisesRegex(RuntimeError, self.rid),
        ):
            queries.cmd_wait_for(
                argparse.Namespace(**vars(self.args), stream="stdout", pattern="READY", ignore_case=False)
            )

    def test_steering_during_wait_points_to_current_run(self):
        def replace_run(_):
            storage._atomic_write_json(self.meta, dict(self.before, generation="B"))

        with (
            patch.object(lifecycle, "run_alive", return_value=True),
            patch.object(polling, "wait_interval", side_effect=replace_run),
            self.assertRaisesRegex(RuntimeError, "runner_status.*" + self.rid),
        ):
            polling.snapshot(self.path, True)

    def test_reversed_poll_order_and_independent_readers(self):
        storage._atomic_write_json(self.meta, dict(self.before, state="exited", exitCode=0, pid=0))
        log = self.path / "stdout.log"
        line = '::run:: {"v":"event","msg":"step"}\n'
        log.write_text(line)
        old = polling.snapshot(self.path, False)
        log.write_text(line * 2)

        def read(agent, *args):
            return self.command("status", "--run-id", self.rid, "--agent", agent, *args)["delta"]

        self.assertEqual(read("A")["newEventCount"], 2)
        with patch.object(polling, "snapshot", return_value=old):
            self.assertEqual(read("A")["cursor"], 2)
        self.assertEqual(read("A")["newEventCount"], 0)
        self.assertEqual(read("B")["newEventCount"], 2)
        self.assertEqual(read("A", "--since", "0")["newEventCount"], 2)

    def test_late_cache_write_cannot_hide_restart(self):
        storage._atomic_write_json(self.meta, dict(self.before, state="exited", exitCode=0, pid=0))
        save = scoreboard._save_list_entry_cache

        def replace_before_save(*args):
            storage._atomic_write_json(
                self.meta, dict(self.before, generation="B", state="starting", pid=0)
            )
            save(*args)

        with patch.object(scoreboard, "_save_list_entry_cache", side_effect=replace_before_save):
            self.assertEqual(self.command("list")[0]["state"], "exited")
        self.assertEqual(self.command("list")[0]["state"], "starting")

    def test_list_reloads_a_replaced_run_without_losing_the_other_rows(self):
        other = self.path.with_name(storage.gen_run_id())
        other.mkdir()
        storage._atomic_write_json(other / "meta.json", dict(
            self.before, runId=other.name, runRoot=str(other), state="exited", exitCode=0, pid=0,
        ))
        def replace(_):
            storage._atomic_write_json(self.meta, dict(self.before, generation="B", state="starting", pid=0))
            return False

        with patch.object(scoreboard, "run_alive", side_effect=replace):
            rows = {r["runId"]: r["state"] for r in self.command("list")}
        self.assertEqual(rows, {self.rid: "starting", other.name: "exited"})

    def test_stale_writer_rejected(self):
        storage._atomic_write_json(self.meta, dict(self.before, generation="B"))
        with self.assertRaises(RuntimeError):
            storage.update_run(self.path, self.before, state="exited")
        self.assertEqual(json.loads(self.meta.read_text())["state"], "running")

    def test_purge_checks_for_dead_command_and_supervisor_before_filtering(self):
        storage._atomic_write_json(self.meta, dict(self.before, supervisorPid=1235))
        with patch.object(lifecycle, "_process_alive", side_effect=[False, True]):
            self.assertEqual(len(self.command("purge")["kept"]["active"]), 1)
        with patch.object(lifecycle, "_process_alive", return_value=False):
            self.assertEqual(self.command("purge", "--result", "failed")["purged"][0]["runId"], self.rid)

    def test_transient_windows_file_lock_on_restart(self):
        with (
            patch.object(execution, "IS_WINDOWS", True),
            patch.object(Path, "unlink", side_effect=[PermissionError(), None]) as delete,
        ):
            execution._remove_for_restart(self.path / "stdout.log")
        self.assertEqual(delete.call_count, 2)

    def test_partial_purge_reports_removed_directory_and_index_error(self):
        storage._atomic_write_json(self.meta, dict(self.before, state="exited", pid=0))
        self.args.run_id = None
        out = io.StringIO()
        with (
            patch.object(maintenance, "index", side_effect=sqlite3.OperationalError("locked")),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(maintenance.cmd_purge(self.args), 1)
        report = json.loads(out.getvalue())
        self.assertEqual(report["purged"][0]["runId"], self.rid)
        self.assertIn("index cleanup", report["errors"][0]["error"])

    def test_purge_reports_deletion_failure(self):
        storage._atomic_write_json(self.meta, dict(self.before, state="exited", pid=0))
        output = io.StringIO()
        with (
            patch.object(maintenance.shutil, "rmtree", side_effect=PermissionError("locked")),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(maintenance.cmd_purge(self.args), 1)
        report = json.loads(output.getvalue())
        self.assertTrue(report["errors"])
        self.assertFalse(report["purged"])
        self.assertEqual(report["freedBytesTotal"], 0)

    def test_only_managed_run_directories_are_eligible(self):
        self.assertFalse(storage.owned_metadata(self.path, "scripts"))
        self.assertTrue(storage.owned_metadata(self.path, self.rid))
        storage._atomic_write_json(self.meta, dict(self.before, runId=storage.gen_run_id()))
        self.assertFalse(storage.owned_metadata(self.path, self.rid))
        self.args.run_id = "scripts"
        with self.assertRaises(ValueError):
            maintenance.cmd_purge(self.args)

    def test_invalid_arguments_rejected_before_dispatch(self):
        with self.assertRaises(ValueError):
            arguments("runner_start", {"cmd": ""})
        for args in ({"unrecognized": True}, {"olderThan": True}, {"result": "pending"}):
            with self.assertRaises(ValueError):
                arguments("runner_purge", args)

    def test_bad_plugin_isolated(self):
        with patch.dict(agents.AGENT_REGISTRY, broken="fixture"), patch.dict(agents.errors):
            self.assertIsNone(agents.get("broken"))
            self.assertIn("broken", agents.errors)
            self.assertIsNotNone(agents.get("copilot"))
