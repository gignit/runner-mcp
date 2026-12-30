"""Check installation boundaries and repository visibility in disposable directories."""

import json
import os
import sys
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from core.storage import find_run_root

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"), "PowerShell installer")
    def test_windows_repeat_install_finds_saved_python(self):
        # Exercise the installer's actual discovery functions without installing
        # anything or relying on which Python happens to be on the test PATH.
        probe = r"""
        $ErrorActionPreference = 'Stop'
        $ast = [scriptblock]::Create((Get-Content -Raw ./install.ps1)).Ast
        foreach ($fn in $ast.FindAll({param($n)
            $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
                $n.Name -in @('Have', 'Find-Python')
        }, $true)) { . ([scriptblock]::Create($fn.Extent.Text)) }
        $InstallDir = $env:TEST_INSTALL
        $env:PATH = ''
        $env:RUNNER_PYTHON = $null
        $record = Join-Path $InstallDir 'python.path'
        [IO.File]::WriteAllText($record, $env:TEST_PYTHON)
        if (Find-Python) { throw 'trusted an unmarked installation' }
        New-Item -ItemType File (Join-Path $InstallDir '.runner-payload') | Out-Null
        if ((Find-Python) -ne $env:TEST_PYTHON) { throw 'lost saved Python' }
        [IO.File]::WriteAllText($record, (Join-Path $InstallDir 'missing.exe'))
        if (Find-Python) { throw 'accepted missing Python' }
        $env:RUNNER_PYTHON = $env:TEST_PYTHON
        if ((Find-Python) -ne $env:TEST_PYTHON) { throw 'lost explicit override' }
        """
        with tempfile.TemporaryDirectory(prefix="runner install ") as directory:
            exe = shutil.which("powershell") or shutil.which("pwsh")
            result = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
                env=dict(os.environ, TEST_INSTALL=directory, TEST_PYTHON=sys.executable),
                cwd=ROOT, text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("git"), "Git worktrees require Git")
    def test_linked_worktree_excludes_logs(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d).resolve()
            repo = base / "repo"
            work = base / "linked tree"

            def git(*args):
                subprocess.run(
                    ["git", *args],
                    cwd=base,
                    check=True,
                    capture_output=True,
                    env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                )

            git("init", str(repo))
            git(
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            )
            git("-C", str(repo), "worktree", "add", "--detach", str(work), "HEAD")
            path = find_run_root(work)
            self.assertEqual(path, work / ".runner")
            (path / "prompt.md").write_text("private")
            git("-C", str(work), "check-ignore", "-q", ".runner/prompt.md")

    @unittest.skipUnless(os.name == "posix", "Unix installer")
    def test_installer_preserves_unrelated_files(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            bin_dir = home / ".local/bin"
            bin_dir.mkdir(parents=True)
            env = dict(HOME=d, PATH=os.environ["PATH"], RUNNER_MCP_NO_REGISTER="1", RUNNER_MCP_DIST=d)

            def refused(*args):
                result = subprocess.run(
                    ["sh", str(ROOT / "install.sh"), *args], env=env, capture_output=True, text=True
                )
                self.assertNotEqual(result.returncode, 0)
                return result.stderr

            for filename in ("runnerlog", "runner-cli"):
                path = bin_dir / filename
                path.write_text("mine")
                self.assertIn("another installation", refused())
                self.assertEqual(path.read_text(), "mine")
                path.unlink()
                path.symlink_to(home / "missing")
                self.assertIn("another installation", refused())
                self.assertTrue(path.is_symlink())
                path.unlink()
            payload = home / ".local/share/runner-mcp"
            payload.mkdir(parents=True)
            self.assertIn("unmarked", refused("--uninstall", "--yes"))
            self.assertTrue(payload.exists())

    def installer(self):
        import hashlib
        import platform
        import tarfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        home = Path(d).resolve() / "home with spaces"
        home.mkdir()
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
        artifact = Path(d) / f"runner-mcp-1.2.3-{platform.system().lower()}-{arch}.tar.gz"
        with tarfile.open(artifact, "w:gz") as bundle:
            bundle.add(ROOT / "core", "runner-mcp/core")
            bundle.add(ROOT / "lib", "runner-mcp/lib")
            bundle.add(ROOT / "VERSION", "runner-mcp/VERSION")
            bundle.add(ROOT / "VERSION", "runner-mcp/bin/runner-cli")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        (Path(d) / "SHA256SUMS").write_text(f"{digest}  {artifact.name}\n")
        env = dict(
            HOME=str(home),
            PATH=os.environ["PATH"],
            RUNNER_MCP_NO_REGISTER="1",
            RUNNER_MCP_DIST=d,
            RUNNER_MCP_VERSION="latest",
        )

        def install(*args):
            return subprocess.run(
                ["sh", str(ROOT / "install.sh"), *args], env=env, capture_output=True, text=True
            )

        return home, artifact, env, install

    @unittest.skipUnless(os.name == "posix", "Unix installer")
    def test_runnerlog_interpreter_selection(self):
        home, _, env, install = self.installer()
        result = install()
        self.assertEqual(result.returncode, 0, result.stderr)
        path = home / ".local/share/runner-mcp/python.path"
        for name in ("recorded", "override"):
            wrapper = home / name
            wrapper.write_text('#!/bin/sh\necho "$0" >&2\nexec python3 "$@"\n')
            wrapper.chmod(0o755)
            if name == "recorded":
                path.write_text(str(wrapper))
            else:
                env["RUNNER_PYTHON"] = str(wrapper)
            result = subprocess.run([home / ".local/bin/runnerlog", "event", "hello"],
                                    env=env, text=True, capture_output=True, check=True)
            self.assertIn(str(wrapper), result.stderr)
            self.assertIn("::run::", result.stdout)

    @unittest.skipUnless(os.name == "posix", "Unix installer")
    def test_client_error_reports_partial_install_and_does_not_block_removal(self):
        home, _, env, install = self.installer()
        links = home / ".local/bin"
        links.mkdir(parents=True)
        (links / "python3").symlink_to(sys.executable)
        env["PATH"] = str(links) + os.pathsep + os.defpath
        del env["RUNNER_MCP_NO_REGISTER"]
        config = home / ".cursor/mcp.json"
        config.parent.mkdir()
        config.write_text("// invalid JSON")
        result = install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("installed to", result.stdout)
        self.assertIn("RUNNER_MCP_NO_REGISTER", result.stderr)
        self.assertTrue((links / "runnerlog").exists())
        result = install("--uninstall", "--yes")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("registrations may remain", result.stderr)
        self.assertEqual(config.read_text(), "// invalid JSON")
        self.assertFalse((home / ".local/share/runner-mcp").exists())
        for name in ("runnerlog", "runner-cli"):
            self.assertFalse((links / name).is_symlink())

    @unittest.skipUnless(os.name == "posix", "Unix installer")
    def test_upgrade_from_node_then_reinstall(self):
        home, _, env, install = self.installer()
        payload = home / ".local/share/runner-mcp"
        old = payload / "mcp/dist/index.js"
        old.parent.mkdir(parents=True)
        old.touch()
        (payload / "index.jsonl").write_text("original index")
        links = home / ".local/bin"
        links.mkdir()
        for name, target in (("runner-cli", "bin/runner-cli"), ("runnerlog", "lib/runnerlog")):
            dest = payload / target
            dest.parent.mkdir()
            dest.touch()
            (links / name).symlink_to(dest)

        # Restrict discovery to a disposable OpenCode CLI and standard Unix utilities.
        opencode = links / "opencode"
        opencode.write_text("#!/bin/sh\necho 1.0.0\n")
        opencode.chmod(0o755)
        (links / "python3").symlink_to(sys.executable)
        env["PATH"] = str(links) + os.pathsep + os.defpath
        del env["RUNNER_MCP_NO_REGISTER"]
        config = home / ".config/opencode/opencode.json"
        config.parent.mkdir(parents=True)
        other = {"type": "local", "command": ["other"]}
        legacy = {"type": "local", "command": ["node", str(old)], "enabled": True, "timeout": 12345}
        config.write_text(json.dumps({"mcp": {"runner": legacy, "runner2": other}}))

        for _ in range(2):
            result = install()
            self.assertEqual(result.returncode, 0, result.stderr)
            backup, = payload.parent.glob("runner-mcp.previous.*")
            self.assertEqual((backup / "index.jsonl").read_text(), "original index")
            self.assertTrue((backup / "mcp/dist/index.js").exists())
            self.assertFalse(old.exists())
            self.assertEqual((payload / "PREFIX").read_text().strip(), "runner")
            self.assertEqual((links / "runner-cli").resolve(strict=True), payload / "bin/runner-cli")
            self.assertEqual((links / "runnerlog").resolve(strict=True), payload / "lib/runnerlog")
            command = [(payload / "python.path").read_text().strip(), str(payload / "core/server.py")]
            self.assertEqual(json.loads(config.read_text())["mcp"],
                             {"runner": dict(legacy, command=command), "runner2": other})

    @unittest.skipUnless(os.name == "posix", "Unix installer")
    def test_fresh_install_reinstall_and_checksum_failure(self):
        home, artifact, env, install = self.installer()
        cli = home / ".local/bin/runner-cli"
        for _ in range(2):
            result = install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(cli.is_symlink() and cli.exists())
        # Both payloads must resolve their own commands, state and job directories.
        env["RUNNER_MCP_PREFIX"] = "../escape"
        self.assertNotEqual(install().returncode, 0)
        env["RUNNER_MCP_PREFIX"] = "runner2"
        self.assertEqual(install().returncode, 0)
        (home / ".git").mkdir()
        env["XDG_STATE_HOME"] = str(home / "state")
        for name in ("runner", "runner2"):
            base = home / ".local/share" / (name + "-mcp")
            self.assertEqual((home / ".local/bin" / (name + "-cli")).resolve(), base / "bin/runner-cli")
            self.assertEqual((home / ".local/bin" / (name + "log")).resolve(), base / "lib/runnerlog")
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": name + "_start", "arguments": {"cmd": "echo runner_start", "blocking": False}
                }},
            ]
            replies = {}
            with subprocess.Popen(
                [sys.executable, str(base / "core/server.py")], cwd=home, env=env,
                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            ) as server:
                for request in requests:
                    server.stdin.write(json.dumps(request) + "\n")
                    server.stdin.flush()
                    response = json.loads(server.stdout.readline())
                    replies[response["id"]] = response["result"]
            self.assertIn(name + "_start", [t["name"] for t in replies[1]["tools"]])
            run = json.loads(replies[2]["content"][0]["text"])
            self.assertEqual(Path(run["runRoot"]).parent, home / ("." + name))
            self.assertTrue((home / "state" / (name + "-mcp") / "runs.sqlite3").exists())
            subprocess.run([sys.executable, str(base / "core/runner_core.py"), "status",
                            "--run-id", run["runId"], "--wait"], cwd=home, env=env,
                           check=True, capture_output=True)
        self.assertEqual(install("--uninstall", "--yes").returncode, 0)
        self.assertTrue(cli.exists())
        self.assertFalse((home / ".local/bin/runner2-cli").is_symlink())
        del env["RUNNER_MCP_PREFIX"]
        artifact.write_bytes(b"bad checksum")
        self.assertIn("checksum mismatch", install().stderr)
        self.assertTrue(cli.exists())
        self.assertEqual(install("--uninstall", "--yes").returncode, 0)
        self.assertFalse(cli.is_symlink())
