"""Grok CLI discovery and Messages integration. No account or network required."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from core import conversations
from lib import agents
from lib.agents import grok


class GrokTests(unittest.TestCase):
    def test_catalog_and_turn_arguments(self):
        with patch.object(grok.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=(
                "Default model: grok-demo\n\nAvailable models:\n  * grok-demo (default)\n  - other\n"
            ))
            self.assertEqual(grok.validate_model("other"), (True, ["grok-demo", "other"]))
            self.assertFalse(grok.validate_model("unknown")[0])
            self.assertEqual(run.call_args.args[0][-1], "models")
            self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        args = grok.turn_args("session", "other")
        self.assertEqual(args[-4:], ["--resume", "session", "--model", "other"])
        self.assertNotIn("--resume", grok.turn_args(None, None))

    def test_session_owner_and_id_verification(self):
        sid = "019fa2b2-15f4-7a40-8d16-e3977765d17e"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GROK_HOME=tmp):
            path = Path(tmp) / "sessions" / "encoded-project" / sid / "summary.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"info": {"id": sid, "cwd": tmp}}))
            found = conversations._resolve_session_adoption(agents, sid, "grok", str(path.parent))
            self.assertEqual(found, {"runtime": "grok", "projectDir": tmp})
            self.assertTrue(grok.find_session(sid.upper(), tmp)["sameProject"])
            path.write_text(json.dumps({"info": {"id": "wrong", "cwd": tmp}}))
            self.assertIsNone(grok.find_session(sid, tmp))

    def test_retry_and_inline_tool_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            event = {"type": "assistant", "message": {"content": [
                {"type": "server_tool_use", "id": "x", "name": "web_search"},
                {"type": "web_search_tool_result", "tool_use_id": "x", "content": []},
            ]}}
            log = root / "stderr.log"
            log.write_text("429 rate limit, retrying\nrequest 4011\n" + json.dumps(event) + "\n")
            view = grok.compact_view(root, terminal=True)
            self.assertIsNone(view["interrupted"])
            self.assertEqual(view["progress"]["currentActivity"]["status"], "completed")
            with log.open("a") as stream:
                stream.write('{"type":"result","subtype":"error_during_execution","errors":["sign in"]}\n')
            view = grok.compact_view(root, terminal=True)
            self.assertEqual(view["interrupted"]["reason"], "sign in")
            self.assertIsNone(view["finalReply"])
