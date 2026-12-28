"""Operator preferences, including bad edits while jobs are running."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import config
from lib import agents
from lib.agents import launch


class RuntimeConfigTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "settings.json"
        env = patch.dict(os.environ, RUNNER_MCP_CONFIG=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        for name in agents.names():
            os.environ.pop(f"RUNNER_MCP_{name.upper()}_BIN", None)

    def diagnostics(self):
        cli = Path(__file__).resolve().parents[1] / "core" / "runner_core.py"
        return json.loads(subprocess.check_output([sys.executable, str(cli), "diagnostics"]))

    def test_staged_payload_check_survives_bad_user_settings(self):
        self.path.write_text("{")
        self.assertIn("Cannot read", self.diagnostics()["configErrors"][0])
        self.path.write_text(json.dumps({
            "agents": {"executables": {"codex": "missing-cli-fixture"}, "stallSec": False},
            "mcp": {"grepLimit": 0},
        }))
        data = self.diagnostics()
        self.assertIn("agents.executables.codex", data["agents"]["codex"]["error"])
        self.assertTrue(data["agents"]["codex"]["loaded"])
        self.assertIn("agents.stallSec", str(data["configErrors"]))
        self.assertIn("mcp.grepLimit", str(data["configErrors"]))

    def test_overrides_are_local_and_scoped_to_one_request(self):
        args = argparse.Namespace(operation="models", mcp=True)
        cli = os.path.abspath(sys.executable)
        for name in agents.names():
            with self.subTest(name=name):
                runtime = agents.get(name)
                self.path.write_text(json.dumps({"agents": {"executables": {name: cli}}}))
                with config.request_settings(args):
                    self.assertEqual(runtime.command()[0], cli)
                    self.path.write_text(json.dumps({"agents": {"executables": {name: "missing-cli-fixture"}}}))
                    self.assertEqual(runtime.command()[0], cli)
                with config.request_settings(args):
                    with self.assertRaisesRegex(ValueError, "missing-cli-fixture"):
                        runtime.command()
                    self.assertNotIn(cli, launch.turn_command(runtime, None, None, remote=True))
                with patch.dict(os.environ, {f"RUNNER_MCP_{name.upper()}_BIN": cli}):
                    self.assertEqual(runtime.command()[0], cli)

    def test_claude_accepts_bedrock_and_advertised_gateway_ids(self):
        backend = agents.get("claude")
        arn = "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/team"
        with patch.object(backend, "available_models", return_value=[{"model": "gateway/team"}]) as probe:
            self.assertTrue(backend.validate_model(arn)[0])
            probe.assert_not_called()
            self.assertTrue(backend.validate_model("gateway/team")[0])
            self.assertFalse(backend.validate_model("other/provider")[0])

    def test_opencode_uses_same_binary_for_both_catalog_calls(self):
        backend = agents.get("opencode")
        self.path.write_text(json.dumps({"agents": {"executables": {"opencode": sys.executable}}}))
        with patch.object(backend.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout="vendor/model\n")
            self.assertEqual(backend.list_models("vendor"), ["vendor/model"])
            self.assertTrue(backend.available_models())
            self.assertEqual([c.args[0] for c in run.call_args_list],
                             [[sys.executable, "models", "vendor"], [sys.executable, "models"]])
