"""Exercise deployment settings and real Bash jobs through a local SSH stand-in."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import config
from core.identity import PREFIX
from lib import agents
from lib.agents import launch


class RemoteTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "config.json"
        env = patch.dict(os.environ, RUNNER_MCP_CONFIG=str(self.path), RUNNER_SHELL="")
        env.start()
        self.addCleanup(env.stop)

    def test_user_settings(self):
        with patch.dict(os.environ, RUNNER_MCP_CONFIG="", XDG_CONFIG_HOME=str(self.path.parent)):
            self.assertEqual(config.config_path(), self.path.parent / (PREFIX + "-mcp") / "config.json")
        self.path.write_text(json.dumps({"shell": "cmd" if os.name == "nt" else "sh"}))
        self.assertEqual(config.command_shell()[0], "cmd" if os.name == "nt" else "sh")
        os.environ["RUNNER_SHELL"] = "powershell" if os.name == "nt" else "bash"
        self.assertEqual(config.command_shell()[0], os.environ["RUNNER_SHELL"])
        self.path.write_text("{")
        with self.assertRaises(ValueError):
            config.remote_host("example", None, "hostname")

    def test_default_disabled_and_policy(self):
        for alias in ("example", "", "-Ffile", "host arg"):
            with self.assertRaises(ValueError):
                config.remote_host(alias, None, "hostname")
        options = {"enabled": True, "allowedHosts": ["example"],
                   "hosts": {"example": {"allowedCommands": ["^hostname$"]}}}
        self.path.write_text(json.dumps({"remoteHosts": options}))
        host = config.remote_host("example", None, "hostname")
        self.assertEqual(host["shell"], "cmd")
        for alias, cmd in (("other", "hostname"), ("example", "hostname extra")):
            with self.assertRaises(ValueError):
                config.remote_host(alias, None, cmd)

    def test_plugin_turn_commands(self):
        for name in agents.names():
            with self.subTest(agent=name):
                runtime = agents.get(name)
                cmd = launch.turn_command(runtime, "session-id", "provider/model", remote=True)
                self.assertIn("session-id", cmd)
                self.assertIn("provider/model", cmd)
                self.assertEqual(cmd.split(), runtime.command(remote=True) + runtime.turn_args("session-id", "provider/model"))
                for sid, model in (("a&b", None), (None, "x;bad"), (None, "--option")):
                    with self.assertRaises(ValueError):
                        launch.turn_command(runtime, sid, model, remote=True)
