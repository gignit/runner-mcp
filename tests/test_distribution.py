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

    @unittest.skipUnless(os.name == "posix", "Unix installer")
    def test_fresh_install_reinstall_and_checksum_failure(self):
        import hashlib
        import platform
        import tarfile

        with tempfile.TemporaryDirectory() as d:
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
