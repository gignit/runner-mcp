import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import (
    conversations,
)
from lib import agents
from lib.agents import copilot
from lib.agents.common import session_matcher

SESSION = "32f28ccd-2e37-489d-b108-1a666c56a927"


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

    def test_new_plugin_adopts_custom_id_without_core_changes(self):
        class Plugin:
            MODELS_NOTE = "fixture"
            command = turn_args = render_command = available_models = validate_model = extract = compact_view = lambda *args: None
            looks_like_session_id = staticmethod(session_matcher(r"demo-\d+"))

            @staticmethod
            def find_session(value, cwd):
                return {"projectDir": cwd, "sameProject": True}

        with (
            patch.dict(agents.AGENT_REGISTRY, demo="demo"),
            patch.dict("sys.modules", {"lib.agents.demo": Plugin}),
        ):
            resolve = conversations._resolve_session_adoption
            self.assertEqual(resolve(agents, "demo-123", None, "/tmp")["runtime"], "demo")
            self.assertIn("error", resolve(agents, "demo-123x", "demo", "/tmp"))


class CopilotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "stderr.log"

    def append(self, kind, **data):
        event = {"type": kind, **(data if kind == "result" else {"data": data})}
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")

    def test_progress_and_turn_boundaries(self):
        self.assertIsNone(copilot.compact_view(self.root, terminal=True)["interrupted"])
        self.append("session.start", sessionId=SESSION)
        self.append("assistant.message", content="first")
        self.append("result", sessionId=SESSION, exitCode=0)
        cursors = [{"stderrByte": 0}, {"stderrByte": self.log.stat().st_size}]
        (self.root / "meta.json").write_text(json.dumps({"agentTurnCursors": cursors}))
        self.append("session.resume")
        self.append("tool.execution_start", toolName="view", toolCallId="one")
        progress = copilot.compact_view(self.root, terminal=True)
        self.assertIsNone(progress["finalReply"])
        self.assertEqual(progress["progress"]["currentActivity"]["tool"], "view")
        self.append("tool.execution_complete", toolCallId="one", success=True)
        self.append("assistant.message", content="second")
        self.append("result", sessionId=SESSION, exitCode=0)
        reply = copilot.compact_view(self.root, terminal=True)["finalReply"]
        self.assertEqual(reply["text"], "second")
        self.assertEqual(reply["totalToolCalls"], 1)
        self.assertEqual(copilot.extract(self.root)["sessionId"], SESSION)

    def test_failed_result(self):
        self.append("session.error", message="authentication failed")
        self.append("result", exitCode=1)
        view = copilot.compact_view(self.root, terminal=True)
        self.assertEqual(view["interrupted"]["reason"], "authentication failed")
        self.assertIsNone(view["finalReply"])

    def test_adoption_verifies_uuid_and_cwd(self):
        path = self.root / "session-state" / SESSION / "events.jsonl"
        path.parent.mkdir(parents=True)
        with patch.dict(os.environ, COPILOT_HOME=str(self.root)):
            self.append("session.start", sessionId=SESSION, context={"cwd": str(self.root)})
            path.write_bytes(self.log.read_bytes())
            result = conversations._resolve_session_adoption(agents, SESSION, None, str(path.parent))
            self.assertEqual(result, {"runtime": "copilot", "projectDir": str(self.root)})
            path.write_text(path.read_text().replace(SESSION, "incorrect"))
            self.assertIsNone(copilot.find_session(SESSION))
