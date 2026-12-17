"""Regression tests for process ownership, storage transactions and schema validation."""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import execution, lifecycle, maintenance, storage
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
            patch.object(lifecycle, "_process_alive", side_effect=[True, False]),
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

    def test_stale_writer_rejected(self):
        storage._atomic_write_json(self.meta, dict(self.before, generation="B"))
        with self.assertRaises(RuntimeError):
            storage.update_run(self.path, self.before, state="exited")
        self.assertEqual(json.loads(self.meta.read_text())["state"], "running")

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
        self.assertFalse(storage.owned_run(self.path, "scripts"))
        self.assertTrue(storage.owned_run(self.path, self.rid))
        storage._atomic_write_json(self.meta, dict(self.before, runId=storage.gen_run_id()))
        self.assertFalse(storage.owned_run(self.path, self.rid))
        self.args.run_id = "scripts"
        with self.assertRaises(ValueError):
            maintenance.cmd_purge(self.args)

    def test_invalid_arguments_rejected_before_dispatch(self):
        for args in ({"unrecognized": True}, {"olderThan": True}, {"result": "pending"}):
            with self.assertRaises(ValueError):
                arguments("runner_purge", args)

    def test_bad_plugin_isolated(self):
        with patch.dict(agents.AGENT_REGISTRY, broken="fixture"), patch.dict(agents.errors):
            self.assertIsNone(agents.get("broken"))
            self.assertIn("broken", agents.errors)
            self.assertIsNotNone(agents.get("copilot"))
