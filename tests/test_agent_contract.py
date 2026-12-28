"""Run the same integration contract against every registered agent module."""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import conversations
from core.identity import AGENT
from core.protocol import describe
from lib import agents
from lib.agents import launch
from lib.agents.common import session_matcher


class RegistryTests(unittest.TestCase):
    def test_registered_backends_expose_common_interface(self):
        self.assertIn(agents.DEFAULT_AGENT, agents.names())
        for name in agents.names():
            with self.subTest(agent=name):
                plugin = agents.get(name)
                for method in (
                    "command",
                    "turn_args",
                    "render_command",
                    "validate_model",
                    "extract",
                    "compact_view",
                    "find_session",
                    "looks_like_session_id",
                    "available_models",
                ):
                    self.assertTrue(callable(getattr(plugin, method)))
                self.assertFalse(plugin.looks_like_session_id("../invalid"))

    def test_incomplete_plugin_fails_at_registration(self):
        with (
            patch.dict(agents.AGENT_REGISTRY, incomplete="fixture"),
            patch.dict(agents.errors),
            patch.dict("sys.modules", {"lib.agents.incomplete": object()}),
        ):
            self.assertIsNone(agents.get("incomplete"))
            self.assertIn("turn_args", agents.errors["incomplete"])
            self.assertIn("incomplete", agents.names())
            self.assertNotIn("incomplete", describe(AGENT)[0]["inputSchema"]["properties"]["agent"]["enum"])

    def test_new_plugin_adopts_custom_id_without_core_changes(self):
        plugin = SimpleNamespace(
            **{k: v for k, v in vars(agents.get(agents.DEFAULT_AGENT)).items() if not k.startswith("_")}
        )
        plugin.looks_like_session_id = session_matcher(r"demo-\d+")
        plugin.find_session = lambda value, cwd: {"projectDir": cwd, "sameProject": True}

        with (
            patch.dict(agents.AGENT_REGISTRY, demo="demo"),
            patch.dict("sys.modules", {"lib.agents.demo": plugin}),
        ):
            tool, _, _ = describe(AGENT)
            self.assertIn("demo", tool["inputSchema"]["properties"]["agent"]["enum"])
            resolve = conversations._resolve_session_adoption
            self.assertEqual(resolve(agents, "demo-123", None, "/tmp")["runtime"], "demo")
            self.assertIn("error", resolve(agents, "demo-123x", "demo", "/tmp"))

    def test_progress_completion_and_interruption(self):
        for name in agents.names():
            with self.subTest(agent=name), tempfile.TemporaryDirectory() as tmp:
                module = agents.get(name)
                data = json.loads((Path(__file__).parent / "agents" / (name + ".json")).read_text())
                sid = data["session"]
                self.assertTrue(module.looks_like_session_id(sid))
                root = Path(tmp)
                path = root / "stderr.log"

                def append(stage):
                    with path.open("a", encoding="utf-8") as stream:
                        for event in data[stage]:
                            line = json.dumps(event).replace("$SID", sid).replace("$REPLY", "answer")
                            stream.write(line + "\n")

                append("progress")
                self.assertEqual(module.extract(root)["sessionId"], sid)
                view = module.compact_view(root, terminal=True)
                self.assertIsNone(view["finalReply"])
                self.assertIsNone(view["interrupted"])
                self.assertEqual(view["progress"]["toolCallCount"], 1)
                append("success")
                view = module.compact_view(root, terminal=True)
                self.assertIsNone(view["interrupted"])
                self.assertEqual(view["finalReply"]["text"], "answer")
                self.assertEqual(view["finalReply"]["totalToolCalls"], 1)
                # The next turn inherits the session but must never replay the old answer.
                meta = {"agentTurnCursors": [{"stderrByte": 0}, {"stderrByte": path.stat().st_size}]}
                (root / "meta.json").write_text(json.dumps(meta))
                append("error")
                live = module.compact_view(root, terminal=False)
                self.assertIn("fixture failure", live["interrupted"]["reason"])
                view = module.compact_view(root, terminal=True)
                self.assertIsNone(view["finalReply"])
                self.assertIn("fixture failure", view["interrupted"]["reason"])
                self.assertEqual(module.extract(root)["sessionId"], sid)

    @unittest.skipIf(os.name == "nt", "Bash launch path")
    def test_native_failure_survives_renderer(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "user's prompt"
            prompt.write_text("test")
            cmd = shlex.join([sys.executable, "-c", "import sys; sys.exit(37)"])
            for name in agents.names():
                with self.subTest(agent=name):
                    pipeline = launch.pipeline(agents.get(name), prompt, cmd)
                    result = subprocess.run(["/bin/bash", "-c", pipeline], capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 37, result.stderr)
