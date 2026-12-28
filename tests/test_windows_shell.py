import os
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == "nt", "Windows shell selection")
class WindowsShellTests(unittest.TestCase):
    def test_command_priority_and_agent_override(self):
        from core import runner_win as win

        installed = {"powershell": "powershell.exe", "pwsh": "pwsh.exe", "cmd": "cmd.exe"}
        with patch.dict(os.environ, RUNNER_SHELL=""), patch.object(
            win.shutil, "which", side_effect=installed.get
        ), patch.object(win, "find_git_bash", return_value="git/bash.exe") as bash:
            self.assertEqual(win.resolve_shell(), ("pwsh", "pwsh.exe"))
            installed.pop("pwsh")
            self.assertEqual(win.resolve_shell(), ("powershell", "powershell.exe"))
            os.environ["RUNNER_SHELL"] = "cmd"
            self.assertEqual(win.resolve_shell(), ("cmd", "cmd.exe"))
            self.assertEqual(win.resolve_shell(agent=True), ("bash", "git/bash.exe"))
            os.environ["RUNNER_SHELL"] = "bash"
            self.assertEqual(win.resolve_shell(), ("bash", "git/bash.exe"))
            os.environ["RUNNER_SHELL"] = ""
            installed.pop("powershell")
            self.assertEqual(win.resolve_shell(), ("bash", "git/bash.exe"))
            bash.return_value = None
            self.assertEqual(win.resolve_shell()[0], "cmd")
            with self.assertRaisesRegex(ValueError, "Git Bash"):
                win.resolve_shell(agent=True)
