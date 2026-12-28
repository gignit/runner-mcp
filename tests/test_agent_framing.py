from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lib.agents as agents
from core import (
    conversations,
    settings,
    storage,
)


class FakeRuntime:
    """Records the prompt file each turn's command would feed the backend."""

    def __init__(self) -> None:
        self.prompt_paths: list[Path] = []

    def command(self, *, remote=False):
        return [sys.executable]

    def turn_args(self, session_id, model):
        return []

    def render_command(self, prompt_path: Path, cmd: str) -> str:
        self.prompt_paths.append(prompt_path)
        return "true"

    def extract(self, rdir: Path) -> dict:
        return {"sessionId": "ses_fake"}


class FrameFirstTurnTest(unittest.TestCase):
    def test_note_precedes_ask(self) -> None:
        framed = agents.frame_first_turn("Review lib/x.py")
        self.assertTrue(framed.startswith(agents.SUB_AGENT_NOTE))
        self.assertTrue(framed.endswith("\n\nReview lib/x.py"))

    def test_note_is_advisory_and_says_message_wins(self) -> None:
        note = agents.SUB_AGENT_NOTE
        self.assertIn("not part of the message", note)
        self.assertIn("sub-agent", note)
        self.assertIn("take precedence over this note", note)


class WriteTurnPromptsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.rdir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_first_turn_backend_reads_framed_prompt(self) -> None:
        path = conversations._write_turn_prompts(self.rdir, "do X", 1, agents)
        self.assertEqual(path.name, conversations.FILE_BACKEND_PROMPT)
        self.assertEqual((self.rdir / "prompt.md").read_text(), "do X")
        self.assertEqual(path.read_text(), agents.frame_first_turn("do X"))

    def test_later_turn_reads_raw_prompt_and_drops_stale_framed_copy(self) -> None:
        conversations._write_turn_prompts(self.rdir, "do X", 1, agents)
        path = conversations._write_turn_prompts(self.rdir, "now Y", 2, agents)
        self.assertEqual(path.name, "prompt.md")
        self.assertEqual(path.read_text(), "now Y")
        self.assertFalse((self.rdir / conversations.FILE_BACKEND_PROMPT).exists())

    def test_registry_without_framer_sends_raw_prompt(self) -> None:
        path = conversations._write_turn_prompts(self.rdir, "do X", 1, object())
        self.assertEqual(path.name, "prompt.md")


class CmdAgentFramingTest(unittest.TestCase):
    """cmd_agent end to end, with spawning and blocking stubbed out."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        self.runtime = FakeRuntime()

        class Registry:
            DEFAULT_AGENT = agents.DEFAULT_AGENT
            SUB_AGENT_NOTE = agents.SUB_AGENT_NOTE
            frame_first_turn = staticmethod(agents.frame_first_turn)

            def names(_self) -> list[str]:
                return ["opencode"]

            def get(_self, name: str):
                return self.runtime if name == "opencode" else None

        patches = [
            mock.patch.object(conversations, "_agents_module", return_value=Registry()),
            mock.patch.object(conversations, "_spawn_into", return_value=12345),
            mock.patch.object(conversations, "_block_until_terminal", return_value=0),
            mock.patch("core.storage.project_root", return_value=self.project / ".runner"),
            mock.patch.object(conversations, "find_run_root", return_value=self.project / ".runner"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _args(self, ask: str, run_id: str | None = None) -> argparse.Namespace:
        return argparse.Namespace(
            agent=None,
            ask=ask,
            run_id=run_id,
            cwd=str(self.project),
            model=None,
            blocking=True,
            pretty=False,
        )

    def test_first_turn_framed_continuation_raw(self) -> None:
        self.assertEqual(conversations.cmd_agent(self._args("first ask")), 0)
        first = self.runtime.prompt_paths[-1]
        self.assertEqual(first.name, conversations.FILE_BACKEND_PROMPT)
        self.assertEqual(first.read_text(), agents.frame_first_turn("first ask"))
        rdir = first.parent
        self.assertEqual((rdir / "prompt.md").read_text(), "first ask")

        run_id = json.loads((rdir / settings.FILE_META).read_text())["runId"]
        meta = json.loads((rdir / settings.FILE_META).read_text())
        meta.update(state="exited", agentSessionId="ses_fake")
        storage._atomic_write_json(rdir / settings.FILE_META, meta)
        self.assertEqual(conversations.cmd_agent(self._args("second ask", run_id)), 0)
        second = self.runtime.prompt_paths[-1]
        self.assertEqual(second, rdir / "prompt.md")
        self.assertEqual(second.read_text(), "second ask")
        self.assertEqual((rdir / "prompts" / "1.md").read_text(), "first ask")
        self.assertFalse((rdir / conversations.FILE_BACKEND_PROMPT).exists())


if __name__ == "__main__":
    unittest.main()
