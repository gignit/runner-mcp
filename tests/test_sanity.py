"""Exercise every shell family on every platform without invoking those shells."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import cli, sanity


class SanityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".git").mkdir()

    def check(self, shell, rejected, *commands):
        for cmd in commands:
            with self.subTest(shell=shell, cmd=cmd):
                self.assertEqual(bool(sanity.sanity_filter(cmd, shell, self.root)), rejected)

    def test_shell_basename_and_unknown_shell(self):
        for shell in ("bash", "/bin/bash", "/sbin/bash", "/usr/bin/bash", "/other folder/BASH",
                      r"C:\Program Files\Git\bin\bash.EXE", "sh", "zsh", "dash", "ksh"):
            self.check(shell, True, "a | b", "a &", "a >file", "a; b", "echo $(date)")
        for shell in ("unknown", "/bin/notbash", "/bash/other", "pwsh-wrapper.exe"):
            self.check(shell, False, "a | b && c", "bash -c whoami")

    def test_posix_quoting_and_scripts(self):
        self.check("bash", False, "ssh host 'cd project && make | tail'", "printf 'one\ntwo | tail'",
                   "printf foo \\\n bar", "bash build.sh", r"echo a\|tail", "echo ok\n",
                   "ssh host 'make |& tail -1'", "printf 'example |& tail'", "echo '$(date)'",
                   'rg "a|b" src', "python3 tool.py -c config", "node app.js --eval",
                   "git log --oneline -20", "pwsh -NoProfile -File build.ps1")
        self.check("bash", True, r"printf '%s' '\' && echo ok", "a |& sort", "a >> log", "a 2>&1",
                   "a <<EOF", "a < file", "a || b", "echo `date`", 'echo "$(date)"',
                   "nohup build", "setsid build", "disown", "env X=1 /bin/bash -lc true",
                   "sh -c true", "node -e '1'", "/opt/bin/python3.12 -c 'print(1)'")
        self.check("bash", True, "python -X utf8 -c pass", "pwsh -ExecutionPolicy Bypass -Command pwd")

    def test_windows_rules(self):
        for shell in ("pwsh", r"C:\Windows\System32\WindowsPowerShell\v1.0\PowerShell.EXE"):
            self.check(shell, False, '& "C:\\Program Files\\app.exe" test', "echo a`|b",
                       "echo 'it''s a | b'", "Write-Host '$(literal)'", "pwsh -File test.ps1")
            self.check(shell, True, "Get-Item x | Select-Object Name", "a *> x", "a; b", "a &",
                       "Start-Job x", "START-PROCESS cmd", 'Write-Host "$(Get-Date)"',
                       r'& "C:\Program Files\PowerShell\7\pwsh.exe" -Command test')
        self.check(r"C:\Windows\System32\CMD.EXE", False, "echo a^|b", 'echo "a & b"', "echo a;b")
        self.check("cmd", True, "start app", "a & b", "dir | more", "dir >nul", "cmd /C foo")

    def test_bypass_skips_helper(self):
        with patch("core.execution.sanity_filter") as helper, patch(
            "core.execution.find_run_root", side_effect=RuntimeError("reached launch")
        ), patch("builtins.print"):
            cli.main(["start", "--cmd=echo test | consumer", "--bypass-sanity-filter"])
            helper.assert_not_called()
