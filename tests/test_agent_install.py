"""Check the shared registration code without touching real profiles."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "core/register.py"


@unittest.skipUnless(os.name == "posix", "POSIX CLI fixtures")
class InstallerTests(unittest.TestCase):
    def test_path_detection_and_custom_configuration(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            config = home / ".config/opencode/opencode.json"
            config.parent.mkdir(parents=True)
            config.write_text("{}")
            env = dict(HOME=td, PATH=td)

            def register():
                subprocess.run([sys.executable, str(SCRIPT)], env=env, check=True, capture_output=True)

            register()
            self.assertEqual(config.read_text(), "{}")
            config.unlink()
            config.parent.rmdir()
            for name in ("opencode", "claude", "codex", "copilot"):
                cli = home / name
                cli.write_text('#!/bin/sh\necho "$0 $*" >> "$HOME/log"\n[ "$2" != get ]\n')
                cli.chmod(0o755)
            register()
            entry = json.loads(config.read_text())["mcp"]["runner"]
            self.assertEqual(entry["command"], [sys.executable, str(SCRIPT.with_name("server.py"))])
            for name in ("claude", "codex", "copilot"):
                self.assertIn(name + " mcp add runner", (home / "log").read_text())
            custom = '{"mcp":{"runner":{"command":["custom"]}}}'
            config.write_text(custom)
            register()
            self.assertEqual(config.read_text(), custom)
