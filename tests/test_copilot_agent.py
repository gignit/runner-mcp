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

SESSION = "32f28ccd-2e37-489d-b108-1a666c56a927"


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
