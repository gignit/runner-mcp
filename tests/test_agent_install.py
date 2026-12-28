"""Check the shared registration code without touching real profiles."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "core/register.py"


class EditorTests(unittest.TestCase):
    def test_cursor_global_config_and_legacy_cleanup(self):
        from unittest.mock import patch
        from core import register

        with tempfile.TemporaryDirectory() as td, patch.object(register, "HOME", Path(td)):
            profiles = Path(td) / "profiles"
            path = Path(td) / ".cursor/mcp.json"
            legacy = profiles / "Cursor/User/mcp.json"
            register.register_cursor(profiles, False)
            self.assertFalse(path.exists())
            register.edit_config(legacy, "servers", False)
            expected = dict(command=register.PYTHON, args=[register.ENTRY])
            for _ in range(2):
                register.register_cursor(profiles, False)
                self.assertEqual(json.loads(path.read_bytes()), {"mcpServers": {register.PREFIX: expected}})
                self.assertEqual(json.loads(legacy.read_bytes()), {"servers": {}})
            register.register_cursor(profiles, True)
            self.assertEqual(json.loads(path.read_bytes()), {"mcpServers": {}})
            custom = {"mcpServers": {register.PREFIX: {"command": "my-runner"}}}
            path.write_text(json.dumps(custom))
            old = {"servers": {register.PREFIX: dict(expected, type="stdio", env={"TEST": "1"})}}
            legacy.write_text(json.dumps(old))
            for remove in (False, True):
                register.register_cursor(profiles, remove)
                self.assertEqual(json.loads(path.read_bytes()), custom)
                self.assertEqual(json.loads(legacy.read_bytes()), old)


class OpenCodeTests(unittest.TestCase):
    def test_v2_install_upgrade_and_remove(self):
        from unittest.mock import patch
        from core import register

        with patch.object(register.subprocess, "run") as run:
            for version, nested in (("opencode v2.3.2", True), ("2.0.1", True), ("1.9.1", False)):
                run.return_value.stdout = version
                self.assertEqual(register.opencode_v2("opencode"), nested)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "opencode.json"
            with patch.object(register, "PREFIX", "runner2"):
                register.edit_config(path, "mcp", False, opencode=True, nested=True)
                expected = dict(type="local", command=[register.PYTHON, register.ENTRY], codemode=False)
                self.assertEqual(json.loads(path.read_bytes())["mcp"], {"servers": {"runner2": expected}})
                original = {"type": "local", "command": ["node", "original.js"]}
                old = dict(type="local", command=expected["command"], enabled=True, timeout=600000)
                path.write_text(json.dumps({"mcp": {"servers": {"runner": original}, "runner2": old}}))
                for _ in range(2):
                    register.edit_config(path, "mcp", False, opencode=True)
                    self.assertEqual(json.loads(path.read_bytes())["mcp"],
                                     {"servers": {"runner": original, "runner2": expected}})
                register.edit_config(path, "mcp", True, opencode=True)
                self.assertEqual(json.loads(path.read_bytes())["mcp"], {"servers": {"runner": original}})

    def test_opencode_preserves_custom_entries(self):
        from core import register

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "opencode.json"
            custom = {register.PREFIX: {"command": ["custom"]}}
            for group in (custom, {"servers": custom}):
                before = json.dumps({"mcp": group})
                path.write_text(before)
                for remove in (False, True):
                    register.edit_config(path, "mcp", remove, opencode=True)
                    self.assertEqual(path.read_text(), before)


@unittest.skipUnless(os.name == "posix", "POSIX CLI fixtures")
class InstallerTests(unittest.TestCase):
    def test_missing_script_repair_and_duplicate_scope(self):
        from core import register

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            config = home / "editor.json"
            missing = str(home / "old install" / "index.js")
            config.write_text(
                json.dumps(
                    {"servers": {"runner": {"command": "node", "args": [missing], "env": {"KEEP": "1"}}}}
                )
            )
            register.edit_config(config, "servers", False)
            entry = json.loads(config.read_text())["servers"]["runner"]
            self.assertEqual(entry["args"], [register.ENTRY])
            self.assertEqual(entry["env"], {"KEEP": "1"})
            self.assertFalse(register.missing_script("relative/server.py"))
            self.assertFalse(register.missing_script(register.ENTRY))
            self.assertEqual(register.registered_script("args: " + missing), missing)
            self.assertEqual(register.registered_script("Command: node /gone/index.js"), "/gone/index.js")
            self.assertEqual(register.registered_script("Command: https://host/index.js"), "")
            self.assertEqual(register.registered_script(f'Command: node "{missing}"'), missing)
            self.assertEqual(register.registered_script("Command: node app.js --config /other.py"), "")
            actions = []

            def run(*args, cwd):
                actions.append((args, cwd))

            def local(entry):
                return {"mcpServers": {"runner": entry}}

            tree = {
                "projects": {
                    str(home): local(dict(command="python", args=[register.ENTRY])),
                    str(home.parent): local(entry),
                }
            }
            register.clean_claude_projects(tree, run, False)
            self.assertEqual(actions, [(("remove", "runner", "-s", "local"), str(home))])

    def test_reinstall_replaces_missing_managed_interpreter(self):
        from unittest.mock import patch

        from core import register

        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "deleted venv" / "python3")
            status = f"command: {missing}\nargs: {register.ENTRY}"
            with patch.object(register.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, stdout=status)
                register.register_cli("codex", "codex", False)
                self.assertEqual([call.args[0][2] for call in run.call_args_list], ["get", "remove", "add"])
                self.assertEqual(run.call_args.args[0][-2:], [sys.executable, register.ENTRY])
            self.assertFalse(register.missing_interpreter("command: python3", None))
            self.assertFalse(
                register.missing_interpreter(
                    "", dict(command=missing, args=[register.ENTRY], env={"KEEP": "1"})
                )
            )

    def test_diagnostics_use_backend_launchers_on_sparse_path(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / ".local/bin"
            folder.mkdir(parents=True)
            env = dict(HOME=td, PATH="/empty")
            for name in ("claude", "codex", "copilot"):
                path = folder / name
                path.touch(mode=0o755)
                if name != "claude":
                    env[f"RUNNER_MCP_{name.upper()}_BIN"] = str(path)
            out = subprocess.check_output(
                [sys.executable, str(SCRIPT.with_name("runner_core.py")), "diagnostics"], env=env
            )
            details = json.loads(out)["agents"]
            for name in ("claude", "codex", "copilot"):
                self.assertEqual(details[name]["executable"], str(folder / name))
            self.assertIsNone(details["opencode"]["executable"])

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
