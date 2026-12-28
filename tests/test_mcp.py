"""Exercise the actual stdio protocol, detached processes and on-disk run store."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(os.environ.get("RUNNER_TEST_ROOT", Path(__file__).resolve().parents[1])).resolve()


PREFIX = (ROOT / "PREFIX").read_text().strip() if (ROOT / "PREFIX").exists() else "runner"
RUN_DIR = "." + PREFIX
AGENT = "research_and_code_assistant_agent"
if PREFIX != "runner":
    AGENT = PREFIX + "_" + AGENT


class StdioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".git").mkdir()
        self.config = self.root / "config.json"
        self.env = dict(os.environ, XDG_STATE_HOME=str(self.root / "state"),
                        RUNNER_MCP_CONFIG=str(self.config))
        if os.name == "nt":
            self.env["RUNNER_SHELL"] = "cmd"
        self.jobs = set()
        self.connect()
        self.addCleanup(self.disconnect)

    def script(self, code):
        (self.root / "fixture.py").write_text(code, encoding="utf-8")
        return f'"{sys.executable}" -X utf8 fixture.py'

    def service(self):
        return self.script("import time; print('ready', flush=True); time.sleep(60)")

    def connect(self):
        self.server = subprocess.Popen(
            [sys.executable, str(ROOT / "core/server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=self.root,
            env=self.env,
        )
        self.counter = 0
        data = self.rpc(
            "initialize",
            protocolVersion="2025-06-18",
            clientInfo=dict(name="runner-test", version="1"),
            capabilities={},
        )
        self.assertEqual(data["serverInfo"]["version"], (ROOT / "VERSION").read_text().strip())
        self.send(dict(method="notifications/initialized"))

    def disconnect(self):
        for run_id in self.jobs:
            self.call("runner_kill", runId=run_id, allow_error=True)
        self.close()

    def close(self):
        self.server.stdin.close()
        self.server.wait(timeout=5)
        self.server.stdout.close()

    def send(self, msg):
        if msg.get("method") == "tools/call":
            params = msg["params"]
            if params["name"].startswith("runner_"):
                params["name"] = PREFIX + params["name"][6:]
        self.server.stdin.write(json.dumps(dict(jsonrpc="2.0", **msg)) + "\n")
        self.server.stdin.flush()

    def rpc(self, method, **params):
        self.counter += 1
        self.send(dict(id=self.counter, method=method, params=params))
        reply = json.loads(self.server.stdout.readline())
        self.assertEqual(reply["id"], self.counter)
        self.assertNotIn("error", reply)
        return reply["result"]

    def call(self, tool, allow_error=False, **values):
        result = self.rpc("tools/call", name=tool, arguments=values)
        text = result["content"][0]["text"]
        if not allow_error:
            self.assertFalse(result["isError"], text)
        return json.loads(text)

    @unittest.skipIf(os.name == "nt", "Local bash SSH fixture")
    def test_ssh_host_before_cwd(self):
        self.close()
        cfg = self.root / "hosts.json"
        self.env["RUNNER_MCP_CONFIG"] = str(cfg)
        ssh = self.root / "ssh"
        ssh.write_text("""#!/bin/bash
[[ "$1" == -T && "$3" == BatchMode=yes && "$5" == ConnectTimeout=10 ]] || exit 42
if [[ "$6" == unreachable ]]; then echo 'connection failed' >&2; exit 255; fi
exec bash -c "$7"
""")
        ssh.chmod(0o700)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        self.connect()
        path = self.root / "other project's dir"
        (path / ".git").mkdir(parents=True)
        options = dict(remoteHost="fixture", cwd=str(path))
        denied = self.call("runner_start", cmd="pwd", **options, bypassSanityFilter=True, allow_error=True)
        self.assertIn("disabled", denied["error"])
        cfg.write_text(json.dumps({"remoteHosts": {"enabled": True, "hosts": {"fixture": {"shell": "bash"}}}}))
        self.assertFalse(self.call("runner_start", cmd="pwd | head", **options, allow_error=True)["executed"])
        run = self.call("runner_start", cmd="pwd", **options)
        self.assertEqual(run["exitCode"], 0, run)
        self.assertIn(str(path), run["stdout"][0])
        self.assertFalse((path / RUN_DIR).exists())
        self.assertEqual(self.call("runner_list")[0]["remote"]["alias"], "fixture")
        bad = self.call("runner_start", remoteHost="fixture", cwd=str(path / "missing"), cmd="echo WRONG")
        self.assertNotEqual(bad["exitCode"], 0)
        self.assertNotIn("WRONG", str(bad.get("stdout")))
        failure = self.call("runner_start", remoteHost="unreachable", cmd="hostname")
        self.assertEqual(failure["exitCode"], 255)
        self.assertIn("connection failed", failure["remote"]["error"])
        run = self.call("runner_start", **options, cmd="sleep 30", blocking=False)
        rid = run["runId"]
        self.jobs.add(rid)
        cfg.write_text("{}")
        refused = self.call("runner_restart", runId=rid, allow_error=True)
        self.assertIn("disabled", refused["error"])
        self.assertEqual(self.call("runner_status", runId=rid)["state"], "running")
        cfg.write_text(json.dumps({"remoteHosts": {"enabled": True, "hosts": {"fixture": {"shell": "bash"}}}}))
        self.assertEqual(self.call("runner_restart", runId=rid)["remote"], run["remote"])
        self.assertTrue(self.call("runner_kill", runId=rid)["killed"])

    def test_catalog_and_worker(self):
        tools = {t["name"]: t["inputSchema"] for t in self.rpc("tools/list")["tools"]}
        manifest = json.loads((ROOT / "lib/agents/registry.json").read_text())
        self.assertEqual(sorted(manifest["agents"]), tools[AGENT]["properties"]["agent"]["enum"])
        self.assertIn("pytest", tools[PREFIX + "_start"]["properties"]["parser"]["enum"])
        fields = tools[PREFIX + "_start"]["properties"]
        self.assertIs(fields["bypassSanityFilter"]["default"], False)
        self.assertNotIn("noScrub", fields)
        self.assertIn("Runner", self.rpc("resources/read", uri=PREFIX + "://guide")["contents"][0]["text"])
        helpers = self.call("runner_helpers")
        self.assertEqual(helpers["guide"], str(ROOT / "docs/GUIDE.md"))
        compile(helpers["python"]["snippet"], "runner_helpers", "exec")
        self.assertEqual(
            set(tools),
            {
                AGENT,
                *(
                    PREFIX + "_" + name
                    for name in (
                        "start",
                        "restart",
                        "status",
                        "list",
                        "wait_for",
                        "grep",
                        "section",
                        "kill",
                        "purge",
                        "guide",
                        "helpers",
                    )
                ),
            },
        )
        self.assertEqual(
            self.rpc("tools/call", name="runner_guide", arguments={})["content"][0]["text"],
            self.rpc("resources/read", uri=PREFIX + "://guide")["contents"][0]["text"],
        )
        self.assertFalse(
            self.call("runner_start", cmd="echo one && echo two", allow_error=True).get("runId")
        )
        data = self.call(
            "runner_start",
            cmd=self.script("import sys; print('hello 🌵'); print('oops', file=sys.stderr); sys.exit(2)"),
            bypassSanityFilter=True,
        )
        self.assertEqual(data["exitCode"], 2)
        self.assertIn("🌵", str(data["stdout"]))
        self.assertIn("oops", str(data["stderr"]))
        self.assertIn("matches", self.call("runner_grep", runId=data["runId"], pattern="hello"))
        self.assertEqual(len(self.call("runner_purge", result="failed")["purged"]), 1)

    def test_sanity_filter_rejects_before_launch_and_honors_bypass(self):
        worker = self.root / "my worker"
        worker.mkdir()
        for cmd in (
            "false | command tail -1", "false | env FOO=1 tail -1",
            'bash -c "echo ok"', 'python -c "print(1)"', "echo ok | consumer",
            "printf start && false | tail -1", "export X=1 && printenv X",
            "cd missing && pwd", "cd worker || pwd", "false && true || echo failed",
            "echo hidden > marker", "echo first\necho second",
        ):
            with self.subTest(cmd=cmd):
                refused = self.call("runner_start", cmd=cmd, cwd=str(worker), allow_error=True)
                self.assertIs(refused["executed"], False)
                self.assertTrue(refused["violations"])
                self.assertNotIn("runId", refused)
                self.assertEqual(Path(refused["scriptsDir"]), self.root / RUN_DIR / "scripts")
                self.assertIn(PREFIX + "_helpers", refused["guidance"])
        self.assertFalse((worker / "marker").exists())
        self.assertEqual(self.call("runner_list"), [])
        cmd = "echo saved > marker"
        refused = self.call("runner_start", cmd=cmd, bypassSanityFilter=False, allow_error=True)
        self.assertFalse(refused["executed"])
        run = self.call("runner_start", cmd=cmd, cwd=str(worker), bypassSanityFilter=True)
        self.assertEqual(run["exitCode"], 0)
        self.assertEqual((worker / "marker").read_text().strip(), "saved")
        meta = self.call("runner_status", runId=run["runId"], verbose=True)["meta"]
        self.assertEqual(meta["cmd"], cmd)
        self.assertTrue(meta["bypassSanityFilter"])

    def test_configured_wait_is_per_request_and_never_a_job_timeout(self):
        for bad in (True, 0, 541, "2"):
            self.config.write_text(json.dumps({"blockingWaitSec": bad}))
            error = self.call("runner_start", cmd="echo wrong", allow_error=True)
            self.assertIn("blockingWaitSec", error["error"])
        self.assertEqual(self.call("runner_list"), [])
        self.config.write_text('{"blockingWaitSec":1}')
        run = self.call("runner_start", cmd=self.service())
        rid = run["runId"]
        self.jobs.add(rid)
        self.assertTrue(run["stillRunning"])
        self.assertEqual(run["blockingWaitSec"], 1)
        self.assertIn("1s", run["followUp"])
        ready = self.call("runner_wait_for", runId=rid, pattern="never")
        self.assertEqual((ready["waitSec"], ready["outcome"]), (1, "timeout"))
        self.config.write_text('{"blockingWaitSec":2}')
        status = self.call("runner_status", runId=rid)
        self.assertEqual(status["blockingWaitSec"], 2)
        self.config.write_text("{")
        self.assertEqual(self.call("runner_list")[0]["runId"], rid)
        self.assertEqual(self.call("runner_status", runId=rid, wait=False)["state"], "running")
        self.assertIn("error", self.call("runner_restart", runId=rid, allow_error=True))
        self.assertTrue(self.call("runner_kill", runId=rid)["killed"])

    def test_parallel_names_and_restarts(self):
        for i in range(4):
            self.send(
                dict(
                    id=f"parallel-{i}",
                    method="tools/call",
                    params=dict(name="runner_start", arguments=dict(cmd="echo hello", name="build")),
                )
            )
        runs = []
        for _ in range(4):
            result = json.loads(self.server.stdout.readline())["result"]
            self.assertFalse(result["isError"], result)
            run = json.loads(result["content"][0]["text"])
            runs.append(run)
            self.assertEqual(run["name"], "build")
        self.assertEqual(len({run["runId"] for run in runs}), 4)
        self.assertEqual(len(self.call("runner_list", name="^build$")), 4)
        auto = self.call("runner_start", cmd="echo hello")
        self.assertEqual(auto["name"], "echo-hello")
        original = runs[0]
        again = self.call("runner_restart", runId=original["runId"])
        self.assertEqual(again["name"], original["name"])
        self.call("runner_status", runId=original["runId"], wait=True)

    def test_fatal_marker_and_unknown_section_cannot_be_purged_as_success(self):
        for output in [
            '{"v":"fail","msg":"bad input"}',
            '{"v":"section_start","name":"compile"}\n::run:: {"v":"section_end","name":"compile","status":"unknown"}',
        ]:
            result = self.call("runner_start", cmd=self.script(f"print({('::run:: ' + output)!r})"))
            self.assertEqual(result["exitCode"], 0)
            self.assertEqual(result["result"], "failed")
        self.assertFalse(self.call("runner_purge", result="success")["purged"])
        self.assertEqual(len(self.call("runner_purge", result="failed")["purged"]), 2)

    @unittest.skipUnless(os.name == "posix", "Bash examples")
    def test_documented_build_scripts_propagate_failures(self):
        helpers = self.call("runner_helpers")
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        example = (
            readme.split("### 3. Instrumented scripts", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
        )
        (self.root / "go").write_text("#!/bin/sh\nexit 17\n")
        (self.root / "go").chmod(0o755)
        for cli in {"runnerlog", PREFIX + "log"}:
            (self.root / cli).symlink_to(ROOT / "lib/runnerlog")
        (self.root / "runner-mcp").symlink_to(ROOT, target_is_directory=True)
        for body in (example, helpers["cli"]["snippet"], helpers["bash"]["snippet"]):
            (self.root / "example.sh").write_text('export PATH="$PWD:$PATH" XDG_DATA_HOME="$PWD"\n' + body)
            data = self.call("runner_start", cmd="bash example.sh")
            self.assertEqual(
                (data["exitCode"], data["result"], data["sectionsFailed"]), (17, "failed", 1), data
            )

    def test_restart_keeps_relative_working_directory_across_clients(self):
        other = self.root / "other"
        for base, message in [(self.root, "original"), (other, "different")]:
            folder = base / "app"
            folder.mkdir(parents=True)
            (folder / "where.py").write_text(f"print({message!r})")
        started = self.call("runner_start", cmd=f'"{sys.executable}" where.py', cwd="app")
        self.assertIn("original", str(started["stdout"]))
        self.close()
        self.root = other
        self.connect()
        rid = started["runId"]
        restarted = self.call("runner_restart", runId=rid)
        self.assertEqual(Path(restarted["runRoot"]), other.parent / RUN_DIR / rid)
        self.assertIn("original", str(self.call("runner_status", runId=rid, wait=True)["stdout"]))

    def test_empty_list_and_purge_do_not_initialize_a_project(self):
        for root in (self.root, self.root / "other"):
            exclude = root / ".git/info/exclude"
            exclude.parent.mkdir(parents=True)
            exclude.write_text("existing\n")
            args = {} if root == self.root else {"cwd": str(root)}
            self.assertEqual(self.call("runner_list", **args), [])
            self.call("runner_purge", **args)
            self.assertFalse((root / RUN_DIR).exists())
            self.assertEqual(exclude.read_text(), "existing\n")
        self.call("runner_start", cmd=self.script("print('hello')"))
        self.assertIn(RUN_DIR, (self.root / ".git/info/exclude").read_text())

    def test_two_projects_share_one_run_and_read_independently(self):
        origin = self.root
        other = origin / "other"
        nested = other / "app"
        nested.mkdir(parents=True)
        (other / ".git").write_text("gitdir: ../worktrees/other")
        local = self.call("runner_start", cmd=self.script("print('local')"))
        self.assertNotIn("remoteSession", local)
        (nested / "build.py").write_text("""print('::run:: {"v":"section_start","name":"build"}')
print('::run:: {"v":"event","msg":"ready"}')
print('::run:: {"v":"section_end","name":"build","status":"ok"}')
""")
        first = self.call("runner_start", cmd=f'"{sys.executable}" build.py', cwd="other/app")
        rid = first["runId"]
        link = origin / RUN_DIR / rid
        run = other / RUN_DIR / rid
        self.assertEqual([p.name for p in link.iterdir()], ["reference.json"])
        self.assertFalse((nested / RUN_DIR).exists())
        self.assertEqual(json.loads((run / "meta.json").read_text())["originRunnerDir"], str(link.parent))

        def check_remote(data):
            self.assertTrue(data["remoteSession"])
            self.assertEqual(Path(data["cwd"]), nested)
            self.assertEqual(Path(data["runRoot"]), run)

        check_remote(first)
        rows = {r["runId"]: r for r in self.call("runner_list")}
        self.assertEqual(set(rows), {rid, local["runId"]})
        check_remote(rows[rid])
        check_remote(self.call("runner_section", runId=rid, name="build"))
        check_remote(self.call("runner_wait_for", runId=rid, pattern="ready"))
        check_remote(self.call("runner_grep", runId=rid, pattern="ready"))
        status = self.call("runner_status", runId=rid)
        check_remote(status)
        self.assertEqual(status["delta"]["newEventCount"], 3)
        self.assertEqual(self.call("runner_status", runId=rid)["delta"]["newEventCount"], 0)
        self.close()
        self.root = nested
        self.connect()
        rows = self.call("runner_list")
        self.assertEqual([r["runId"] for r in rows], [rid])
        self.assertNotIn("remoteSession", rows[0])
        status = self.call("runner_status", runId=rid)
        self.assertNotIn("remoteSession", status)
        self.assertEqual(status["delta"]["newEventCount"], 3)
        self.assertEqual(self.call("runner_status", runId=rid)["delta"]["newEventCount"], 0)
        self.close()
        self.root = origin
        self.env["XDG_STATE_HOME"] = str(origin / "new-index")
        self.connect()
        self.assertEqual(self.call("runner_status", runId=rid)["delta"]["newEventCount"], 0)
        # By-ID recovery also repairs the shared index for another client.
        self.close()
        with tempfile.TemporaryDirectory() as third:
            self.root = Path(third).resolve()
            (self.root / ".git").mkdir()
            self.connect()
            self.assertEqual(self.call("runner_list"), [])
            check_remote(self.call("runner_status", runId=rid))
            self.close()
        self.root = origin
        self.connect()
        check_remote(self.call("runner_restart", runId=rid))
        check_remote(self.call("runner_status", runId=rid, wait=True))
        check_remote(self.call("runner_kill", runId=rid))
        self.assertTrue(self.call("runner_purge", runId=rid)["purged"])
        self.assertFalse(link.exists())
        self.assertFalse(run.exists())

    def test_invalid_scope_cannot_select_another_history(self):
        run_id = self.call("runner_start", cmd="echo keep")["runId"]
        (self.root / "file").touch()
        for cwd in ("", "missing", "file"):
            for tool in ("runner_list", "runner_purge"):
                self.assertIn("cwd", self.call(tool, cwd=cwd, allow_error=True)["error"])
        self.assertEqual([r["runId"] for r in self.call("runner_list")], [run_id])

        # Both non-Git directories must still see the same shared history.
        (self.root / ".git").rename(self.root / "hidden")
        for directory in ("a", "b"):
            (self.root / directory).mkdir()
        shared = self.call("runner_start", cmd="echo shared", cwd="a")["runId"]
        self.assertIn("cwd", self.call("runner_purge", cwd="typo", allow_error=True)["error"])
        self.assertEqual([r["runId"] for r in self.call("runner_list", cwd="b")], [shared])
        self.assertEqual(self.call("runner_purge", cwd="b")["purged"][0]["runId"], shared)

    def test_purge_respects_owner_and_missing_target(self):
        other = self.root / "workspace"
        (other / ".git").mkdir(parents=True)
        (other / "test.py").write_text("print('ready')")

        def create():
            rid = self.call("runner_start", cmd=f'"{sys.executable}" test.py', cwd=str(other))["runId"]
            return self.root / RUN_DIR / rid, other / RUN_DIR / rid

        link, run = create()
        self.assertTrue(self.call("runner_purge", result="failed")["kept"]["filtered"])
        self.assertTrue(self.call("runner_purge")["purged"][0]["referenceOnly"])
        self.assertTrue(run.is_dir())
        self.assertFalse(link.exists())
        link, target = create()
        self.assertEqual(len(self.call("runner_purge", cwd=str(other))["purged"]), 2)
        self.assertFalse(link.exists())
        self.assertFalse(target.exists())
        link, run = create()
        moved = other.with_name("offline")
        other.rename(moved)
        self.assertEqual(self.call("runner_list")[0]["state"], "unavailable")
        self.assertTrue(self.call("runner_purge")["kept"]["filtered"])
        moved.rename(other)
        self.assertTrue(self.call("runner_list")[0]["remoteSession"])
        meta = json.loads((run / "meta.json").read_text())
        del meta["originRunnerDir"]
        (run / "meta.json").write_text(json.dumps(meta))
        self.assertEqual(self.call("runner_list")[0]["state"], "unavailable")
        self.assertIn("unavailable", self.call("runner_status", runId=run.name, allow_error=True)["error"])
        self.assertTrue(self.call("runner_purge", runId=run.name)["purged"][0]["referenceOnly"])
        self.assertTrue(run.is_dir())
        self.assertFalse(link.exists())

    def test_same_name_services_recover_by_directory_and_endpoint(self):
        from urllib.request import urlopen

        services = {}
        for name in ("frontend", "backend"):
            directory = self.root / name
            directory.mkdir()
            (directory / "serve.py").write_text("""
from http.server import HTTPServer, SimpleHTTPRequestHandler
server = HTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler)
print(f"READY http://127.0.0.1:{server.server_port}", flush=True)
server.serve_forever()
""")
            (directory / "index.html").write_text(name)
            r = self.call("runner_start", name="dev", cwd=name,
                          cmd=f'"{sys.executable}" serve.py', blocking=False)
            self.jobs.add(r["runId"])
            services[name] = r["runId"]
            self.assertEqual(r["cwd"], str(directory))

        def verify(name):
            rid = services[name]
            match = self.call("runner_wait_for", runId=rid, pattern="READY http")
            self.assertEqual(match["outcome"], "matched")
            status = self.call("runner_status", runId=rid, wait=False)
            self.assertEqual(status["state"], "running")
            self.assertEqual(status["cwd"], str(self.root / name))
            self.assertNotIn("remoteSession", status)
            with urlopen(status["endpoints"][0], timeout=3) as reply:
                self.assertEqual(reply.read().decode(), name)
            return status["pid"]

        self.close()
        self.connect()
        front = verify("frontend")
        back = verify("backend")
        rows = self.call("runner_list", state="running", name="dev")
        self.assertEqual({Path(row["cwd"]).name: row["runId"] for row in rows}, services)
        restarted = self.call("runner_restart", runId=services["frontend"])
        self.assertEqual(restarted["runId"], services["frontend"])
        self.assertNotEqual(verify("frontend"), front)
        self.assertTrue(self.call("runner_kill", runId=services["frontend"])["killed"])
        self.assertEqual(verify("backend"), back)

    def test_detach_restart_kill_and_purge(self):
        data = self.call("runner_start", cmd=self.service(), bypassSanityFilter=True, blocking=False)
        rid = data["runId"]
        self.jobs.add(rid)
        self.close()
        self.connect()
        self.assertEqual(self.call("runner_wait_for", runId=rid, pattern="ready")["outcome"], "matched")
        self.assertTrue(self.call("runner_purge", runId=rid)["kept"]["active"])
        restarted = self.call("runner_restart", runId=rid)
        self.assertTrue(restarted["killedPreviousPid"])
        self.assertNotEqual(restarted["pid"], data["pid"])
        self.assertEqual(self.call("runner_status", runId=rid)["state"], "running")
        self.assertEqual(self.call("runner_list")[0]["runId"], rid)
        self.assertTrue(self.call("runner_kill", runId=rid)["killed"])
        self.assertFalse(self.call("runner_kill", runId=rid)["killed"])
        self.jobs.remove(rid)
        self.assertEqual(self.call("runner_purge", runId=rid)["purged"][0]["runId"], rid)

    def test_cancel_wait_preserves_service(self):
        rid = self.call("runner_start", cmd=self.service(), blocking=False)["runId"]
        self.jobs.add(rid)
        self.send(
            dict(
                id="wait",
                method="tools/call",
                params=dict(name="runner_wait_for", arguments=dict(runId=rid, pattern="absent")),
            )
        )
        self.assertEqual(self.rpc("ping"), {})
        self.assertEqual(self.call("runner_status", runId=rid)["state"], "running")
        self.send(dict(method="notifications/cancelled", params=dict(requestId="wait")))
        self.close()
        self.connect()
        self.assertEqual(self.call("runner_status", runId=rid)["state"], "running")

    def test_disconnect_while_blocking_does_not_cancel_run(self):
        self.send(
            dict(
                id="launch",
                method="tools/call",
                params=dict(name="runner_start", arguments=dict(cmd=self.service())),
            )
        )
        for _ in range(50):
            jobs = self.call("runner_list")
            if jobs and jobs[0]["state"] == "running":
                break
        rid = jobs[0]["runId"]
        self.jobs.add(rid)
        self.assertEqual(jobs[0]["state"], "running")
        self.close()
        self.connect()
        self.assertEqual(self.call("runner_status", runId=rid, wait=False)["state"], "running")

    def test_lost_start_recovers_output_and_exit_without_retry(self):
        cmd = self.script("""import time
from pathlib import Path
with open("launches", "a") as f:
    f.write("once")
for _ in range(200):
    if Path("finish").exists():
        break
    time.sleep(0.05)
print("diagnostic")
raise SystemExit(7)
""")
        self.send(dict(id="lost", method="tools/call",
                       params=dict(name="runner_start", arguments=dict(cmd=cmd))))
        for _ in range(100):
            if (self.root / "launches").exists():
                break
            time.sleep(0.05)
        self.close()
        self.connect()
        row, = self.call("runner_list", limit=20)
        self.jobs.add(row["runId"])
        (self.root / "finish").touch()
        status = self.call("runner_status", runId=row["runId"], wait=True)
        self.assertEqual(status["exitCode"], 7)
        self.assertIn("diagnostic", status["stdout"][0])
        self.assertEqual((self.root / "launches").read_text(), "once")

    def test_cancel_during_dispatch_preserves_launch(self):
        # Hold the real index writer between metadata creation and spawn.
        folder = self.root / "state" / (PREFIX + "-mcp")
        folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(folder / "runs.sqlite3")
        try:
            db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, path TEXT NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            self.send(
                dict(
                    id="launch",
                    method="tools/call",
                    params=dict(name="runner_start", arguments=dict(cmd=self.script("print('launched')"))),
                )
            )
            for _ in range(200):
                paths = list((self.root / RUN_DIR).glob("*/meta.json"))
                if paths:
                    break
                time.sleep(0.02)
            self.assertEqual(len(paths), 1)
            rid = paths[0].parent.name
            self.assertEqual(json.loads(paths[0].read_text())["state"], "starting")
            self.send(dict(method="notifications/cancelled", params=dict(requestId="launch")))
            self.assertEqual(self.rpc("ping"), {})
            self.server.stdin.close()
        finally:
            db.close()
        self.close()
        self.connect()
        status = self.call("runner_status", runId=rid, wait=False)
        self.assertNotEqual(status["state"], "starting")
        self.assertIn("launched", str(self.call("runner_status", runId=rid)["stdout"]))

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_windows_default_command_shell(self):
        import shutil

        expected = next((s for s in ("pwsh", "powershell") if shutil.which(s)), None)
        if not expected:
            self.skipTest("No PowerShell installed")
        self.close()
        self.env.pop("RUNNER_SHELL", None)
        cfg = self.root / "config.json"
        self.env["RUNNER_MCP_CONFIG"] = str(cfg)
        self.connect()
        script = self.root / "Tools" / "check.ps1"
        script.parent.mkdir()
        script.write_text("Write-Output 'native-path-ok'\n")
        run = self.call("runner_start", cmd=r".\Tools\check.ps1")
        self.assertIn("native-path-ok", str(run["stdout"]))
        meta = self.call("runner_status", runId=run["runId"], verbose=True)["meta"]
        self.assertEqual(meta["shell"], expected)
        unicode_run = self.call("runner_start", cmd="Write-Output 'tést 最後'")
        self.assertIn("tést 最後", str(unicode_run["stdout"]))
        refused = self.call("runner_start", cmd="Get-Item . | Select-Object Name", allow_error=True)
        self.assertFalse(refused["executed"])
        failure = self.call("runner_start", cmd="cmd.exe /d /c exit 37", bypassSanityFilter=True)
        self.assertEqual(failure["exitCode"], 37)
        cfg.write_text('{"shell":"cmd"}')
        override = self.call("runner_start", cmd="echo %ComSpec%")
        self.assertIn("cmd.exe", str(override["stdout"]).lower())

    @unittest.skipUnless(os.name == "nt", "Windows Job Objects")
    def test_windows_job_outlives_shell(self):
        from core import runner_win

        cmd = self.script("""import subprocess, sys
proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(45)"],
                        stdout=sys.stdout, stderr=sys.stderr)
print(proc.pid)
""")
        data = self.call("runner_start", cmd=cmd, blocking=False)
        rid = data["runId"]
        self.jobs.add(rid)
        self.call("runner_wait_for", runId=rid, pattern="[0-9]+")
        child = int((self.root / RUN_DIR / rid / "stdout.log").read_text().strip())
        for _ in range(100):
            if not runner_win.process_alive(data["pid"]):
                break
            time.sleep(0.05)
        self.assertFalse(runner_win.process_alive(data["pid"]))
        self.assertTrue(runner_win.process_alive(child))
        self.assertTrue(self.call("runner_kill", runId=rid)["killed"])
        self.jobs.remove(rid)
        self.assertFalse(runner_win.process_alive(child))

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_explicit_kill_when_shell_exits_first(self):
        data = self.call("runner_start", cmd="sleep 12 & echo $!", bypassSanityFilter=True, blocking=False)
        rid = data["runId"]
        self.jobs.add(rid)
        self.call("runner_wait_for", runId=rid, pattern="[0-9]+")
        log = self.root / RUN_DIR / rid / "stdout.log"
        child = int(log.read_text().strip())
        time.sleep(0.15)
        os.kill(child, 0)
        self.assertTrue(self.call("runner_kill", runId=rid)["killed"])
        self.jobs.remove(rid)
        self.assertEqual(self.call("runner_status", runId=rid)["state"], "exited")
        for _ in range(50):
            if sys.platform.startswith("linux"):
                try:
                    stat = Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].strip()
                except FileNotFoundError:
                    return
            else:
                stat = subprocess.run(
                    ["ps", "-p", str(child), "-o", "stat="], capture_output=True, text=True
                ).stdout.strip()
            if not stat or stat.startswith("Z"):
                return
            time.sleep(0.02)
        self.fail("background child survived explicit kill")

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_steer_active_turn_and_replace_lingering_reply(self):
        self.close()
        cli = self.root / "fixture"
        sid = str(uuid.uuid4())
        cli.write_text(
            f"#!{sys.executable}\nsid={sid!r}\n"
            + r"""
import sys,json,time
def emit(event):
    print(json.dumps(event),flush=True)
ask=sys.stdin.read()
emit(dict(type='session.start',data=dict(sessionId=sid)))
if ask.endswith('initial'):
    time.sleep(12)
else:
    assert '--resume='+sid in sys.argv
    emit(dict(type='assistant.message',data=dict(content=ask)))
    emit(dict(type='result',exitCode=0,sessionId=sid))
    if ask.endswith('redirect'):
        time.sleep(12)
"""
        )
        cli.chmod(0o755)
        self.env.pop("RUNNER_MCP_COPILOT_BIN", None)
        self.env["PATH"] = "/usr/bin:/bin"
        options = dict(default="copilot", executables={"copilot": str(cli)}, stallSec=1)
        self.config.write_text(json.dumps(dict(agents=options, blockingWaitSec=1)))
        self.connect()
        rid = self.call(AGENT, ask="initial", blocking=False)["runId"]
        self.jobs.add(rid)
        self.call("runner_wait_for", runId=rid, stream="stderr", pattern=sid)
        immediate = self.call(AGENT, runId=rid, blocking=False)
        self.assertEqual(immediate["agent"]["turnState"], "running")
        self.assertNotIn("blockingWaitSec", immediate)
        poll = self.call(AGENT, runId=rid)
        self.assertEqual(poll["blockingWaitSec"], 1)
        self.assertTrue(self.call("runner_list")[0]["stalled"])
        self.config.write_text('{"agents":{"default":"invalid","executables":{"copilot":"missing-cli-fixture"}}}')
        self.assertIn("agents.default", self.call(AGENT, ask="new", allow_error=True)["error"])
        failed = self.call(AGENT, runId=rid, ask="do not interrupt", allow_error=True)
        self.assertIn("agents.executables.copilot", failed["error"])
        self.config.write_text("{}")
        failed = self.call(AGENT, runId=rid, ask="missing fallback", allow_error=True)
        self.assertIn("Cannot find copilot", failed["error"])
        self.assertEqual((self.root / RUN_DIR / rid / "prompt.md").read_text(), "initial")
        self.assertEqual(self.call("runner_status", runId=rid, wait=False)["agent"]["turnState"], "running")
        options["default"] = "codex"
        self.config.write_text(json.dumps(dict(agents=options)))
        second = self.call(AGENT, runId=rid, ask="redirect")
        self.assertTrue(second["agent"]["processAlive"])
        self.assertEqual(second["finalReply"]["text"], "redirect")
        row, = self.call("runner_list")
        self.assertTrue(row["processLingering"])
        self.assertNotIn("stalled", row)
        self.assertEqual(row["agent"]["turnState"], "complete")
        status = self.call("runner_status", runId=rid, wait=False)
        self.assertTrue(status["terminal"])
        self.assertEqual(status["finalReply"]["text"], "redirect")
        third = self.call(AGENT, runId=rid, ask="finish")
        self.assertEqual(third["agent"]["backendSessionId"], sid)
        self.assertEqual(third["agent"]["turn"], 3)
        self.assertEqual(third["finalReply"]["text"], "finish")
        prompts = self.root / RUN_DIR / rid / "prompts"
        self.assertEqual((prompts / "1.md").read_text(), "initial")
        self.assertEqual((prompts / "2.md").read_text(), "redirect")

    @unittest.skipIf(os.name == "nt", "POSIX service fixture")
    def test_disconnect_during_live_log_scan(self):
        data = self.call(
            "runner_start",
            cmd="for i in {1..200}; do seq 1 5000; sleep .02; done; sleep 6",
            bypassSanityFilter=True,
            blocking=False,
        )
        rid = data["runId"]
        self.jobs.add(rid)
        self.send(
            dict(
                id="scan",
                method="tools/call",
                params=dict(name="runner_wait_for", arguments=dict(runId=rid, pattern="absent")),
            )
        )
        time.sleep(0.2)
        self.close()
        self.connect()
        self.assertEqual(self.call("runner_status", runId=rid, wait=False)["state"], "running")

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_pre_session_redirect_is_explicitly_fresh(self):
        self.close()
        provider = self.root / "early"
        provider.write_text(
            f"#!{sys.executable}\n"
            + r"""
import sys,json,time
if sys.stdin.read().endswith("hold"):
    print("waiting for provider",file=sys.stderr,flush=True)
    time.sleep(20)
else:
    assert not any(arg.startswith("--resume=") for arg in sys.argv)
    print(json.dumps(dict(type="assistant.message",data=dict(content="redirected"))))
    print(json.dumps(dict(type="result",exitCode=0,sessionId="c3838463-652d-4605-a738-bbe9d039a82c")))
"""
        )
        provider.chmod(0o755)
        self.env["RUNNER_MCP_COPILOT_BIN"] = str(provider)
        self.connect()
        rid = self.call(AGENT, agent="copilot", ask="hold", blocking=False)["runId"]
        self.jobs.add(rid)
        self.assertEqual(
            self.call("runner_wait_for", runId=rid, pattern="waiting for provider")["outcome"], "matched"
        )
        reply = self.call(AGENT, runId=rid, ask="change direction")
        self.assertEqual(reply["runId"], rid)
        self.assertEqual(reply["finalReply"]["text"], "redirected")
        self.assertIn("contextReset", reply["agent"])
        self.assertEqual(reply["agent"]["turn"], 2)

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_agent_error_before_session_is_bounded_and_recoverable(self):
        self.close()
        provider = self.root / "early-error"
        provider.write_text(
            f"#!{sys.executable}\n"
            "import json\n"
            "print(json.dumps(dict(type='result', is_error=True, result='start'+'x'*100000+'end')))\n"
        )
        provider.chmod(0o755)
        self.env["RUNNER_MCP_CLAUDE_BIN"] = str(provider)
        self.connect()
        result = self.call(AGENT, agent="claude", ask="probe")
        self.assertEqual(result["result"], "interrupted")
        self.assertTrue(result["outputTruncated"])
        self.assertLessEqual(len(result["agent"]["interruptReason"]), 64000)
        self.assertIn("resend the full task", result["followUp"])
        self.assertLess(len(result["followUp"]), 200)
        self.assertNotIn("backendSessionId", result["agent"])
        self.assertIn("x" * 100000, (Path(result["runRoot"]) / "stderr.log").read_text())

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_catalog_unavailable_does_not_replace_a_turn(self):
        self.close()
        provider = self.root / "probe"
        provider.write_text(
            f"#!{sys.executable}\n"
            + r"""
import sys,json
from pathlib import Path
if "debug" in sys.argv:
    if not Path("offline").exists():
        print(json.dumps(dict(models=[dict(slug="selected")])))
    sys.exit(0)
assert sys.argv[sys.argv.index("--model")+1] == "selected"
print(json.dumps(dict(type="thread.started",thread_id="019fa2b2-15f4-7a40-8d16-e3977765d17e")))
print(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text="ok"))))
print(json.dumps(dict(type="turn.completed")))
"""
        )
        provider.chmod(0o755)
        self.env["RUNNER_MCP_CODEX_BIN"] = str(provider)
        self.connect()
        rid = self.call(AGENT, agent="codex", ask="start", model="selected")["runId"]
        (self.root / "offline").touch()
        failed = self.call(AGENT, runId=rid, ask="change", model="new", allow_error=True)
        self.assertIn("Could not verify", failed["error"])
        self.assertNotIn("invalidModel", failed)
        reply = self.call(AGENT, runId=rid, ask="keep", model="selected")
        self.assertEqual(reply["agent"]["turn"], 2)
        self.assertEqual(reply["finalReply"]["text"], "ok")

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_claude_catalog_and_nonzero_exit(self):
        self.close()
        provider = self.root / "custom claude"
        provider.write_text(
            f"#!{sys.executable}\n"
            + r"""
import json,sys
if "--input-format" in sys.argv:
    msg=json.loads(sys.stdin.readline())
    assert msg["request"]["subtype"]=="initialize"
    print(json.dumps(dict(type="control_response",response=dict(request_id=msg["request_id"],response=dict(models=[dict(value="fixture-model",displayName="Fixture")])))))
else:
    sys.exit(19)
"""
        )
        provider.chmod(0o755)
        self.env["RUNNER_MCP_CLAUDE_BIN"] = str(provider)
        self.connect()
        catalog = self.call(AGENT, agent="claude", listModels=True)
        self.assertEqual(catalog["agents"]["claude"]["models"][0]["model"], "fixture-model")
        data = self.call(AGENT, agent="claude", ask="will fail")
        rid = data["runId"]
        for _ in range(30):
            status = self.call("runner_status", runId=rid, wait=False)
            if status["state"] == "exited":
                break
            time.sleep(0.03)
        self.assertNotEqual(status["exitCode"], 0)
        self.assertEqual(status["result"], "interrupted")
        self.assertTrue(self.call("runner_grep", runId=rid, pattern="runner_error")["matches"])
        self.assertEqual(self.call("runner_purge", runId=rid, result="failed")["summary"]["purgedCount"], 1)

    @unittest.skipIf(os.name == "nt", "POSIX printf fixture")
    def test_wait_for_matches_grep_across_carriage_returns(self):
        rid = self.call("runner_start", cmd=r"printf 'progress\rREADY\n'")["runId"]
        match = self.call("runner_wait_for", runId=rid, pattern="^READY$")
        self.assertEqual(match["outcome"], "matched")
        hit = self.call("runner_grep", runId=rid, pattern="^READY$")["matches"][0]
        self.assertEqual(match["match"]["lineNo"], hit["lineNo"])

    def test_partial_suites_never_pass_and_retain_failures(self):
        for output, failed in (
            ("ok   one  0.11s\n=== RUN   TestNotDone", False),
            ("test_a.py::test_one PASSED [ 50%]", False),
            ("test_a.py::test_one FAILED [ 50%]\ntrace here", True),
            ("=== RUN   TestA\n    m_test.go:7: assertion failed\n--- FAIL: TestA (0.01s)", True),
        ):
            with self.subTest(output=output):
                data = self.call("runner_start", cmd=self.script(f"print({output!r})"))
                self.assertTrue(data["terminal"])
                self.assertEqual(data["result"], "failed")
                summary = data["testSummary"]
                self.assertEqual(summary["packages"]["incomplete"], 1)
                self.assertEqual(summary["status"], "failed" if failed else "incomplete")
                if failed:
                    follow = summary["nextCalls"][0]
                    section = self.call(follow["tool"], **follow["args"])
                    self.assertIn(output.splitlines()[-1], section["logTail"][-1])
                    self.assertEqual(summary["failures"][0]["logRef"]["toLine"], len(output.splitlines()))
        self.assertTrue(all(row["result"] == "failed" for row in self.call("runner_list")))

    def test_failure_first_go_and_pytest_summaries(self):
        cases = {
            "pytest": """============================= test session starts ==============================
collected 2 items

test_x.py::test_a PASSED [ 50%]
test_x.py::test_b FAILED [100%]

=================================== FAILURES ===================================
____________________________________ test_b ____________________________________
>       assert 2 == 1
E       assert 2 == 1

test_x.py:5: AssertionError
=========================== short test summary info ============================
FAILED test_x.py::test_b - assert 2 == 1
========================= 1 failed, 1 passed in 0.02s ==========================
""",
            "go-test": "=== RUN   TestOops\n    code_test.go:8: missing value\n--- FAIL: TestOops (0.01s)\nFAIL\nFAIL\texample/pkg\t0.012s\nFAIL\n",
        }
        for parser, output in cases.items():
            with self.subTest(parser=parser):
                data = self.call("runner_start", cmd=self.script(f"print({output!r})"))
                self.assertEqual(data["parserUsed"], parser)
                summary = data["testSummary"]
                self.assertEqual(summary["status"], "failed")
                self.assertEqual(summary["tests"]["failed"], 1)
                self.assertEqual(len(summary["failures"]), 1)
                self.assertTrue(summary["failures"][0]["detail"])
                self.assertNotIn("warnings", data)
                section = summary["nextCalls"][0]
                self.assertEqual(section["tool"], PREFIX + "_section")
                detail = self.call(section["tool"], **section["args"])
                failure = summary["failures"][0]
                ref = failure["logRef"]
                lines = output.splitlines()[ref["fromLine"] - 1 : ref["toLine"]]
                self.assertIn(failure["detail"][0], "\n".join(lines))
                self.assertIn(failure["detail"][0], "\n".join(detail["logTail"]))

    @unittest.skipIf(os.name == "nt", "POSIX PTY capture")
    def test_pty_preserves_child_newlines_and_line_numbers(self):
        data = b"row\n" * 50001 + b"last\r\n"
        cmd = self.script(
            "import sys\nfor f in (sys.stdout, sys.stderr):\n"
            "    assert f.isatty()\n    f.buffer.write(b'row\\n' * 50001 + b'last\\r\\n')"
        )
        result = self.call("runner_start", cmd=cmd)
        rid = result["runId"]
        for stream in ("stdout", "stderr"):
            path = self.root / RUN_DIR / rid / (stream + ".log")
            self.assertEqual(path.read_bytes(), data, stream)
        self.assertEqual(result["stdoutTotalLines"], 50002)
        hits = self.call("runner_grep", runId=rid, pattern="last")["matches"]
        self.assertEqual([hit["lineNo"] for hit in hits], [50002, 50002])

    def test_terminal_output_includes_the_actual_last_line(self):
        cmd = self.script(
            "import sys\nfor stream in (sys.stdout, sys.stderr): print('line\\n'*50001+'end', file=stream)"
        )
        data = self.call("runner_start", cmd=cmd)
        self.assertEqual(data["stdoutTotalLines"], 50002)
        for stream in ("stdout", "stderr"):
            self.assertEqual(data[stream][-1], "50002: end")
            self.assertEqual(data[stream + "OmittedRange"], dict(fromLine=81, toLine=49922))

    def test_failed_readiness_limits_error_and_endpoint_previews(self):
        first = self.call("runner_start", cmd=self.script(
            'import sys\nprint("http://localhost:8080/report?data=" + "q"*81000)\n'
            'print("ERROR " + "x"*41000 + "INSIDE" + "x"*41000 + " LAST", file=sys.stderr)\n'
            'sys.exit(17)'
        ))
        rid = first["runId"]
        failed = self.call("runner_wait_for", runId=rid, pattern="STARTED_OK")
        self.assertEqual((failed["outcome"], failed["exitCode"]), ("exited", 17))
        self.assertTrue(failed["outputTruncated"])
        tail, = failed["stderrTail"]
        self.assertLessEqual(len(tail), 64000)
        self.assertTrue(tail.startswith("ERROR ") and tail.endswith(" LAST"))
        hit = self.call("runner_grep", runId=rid, pattern="INSIDE")
        self.assertIn("INSIDE", hit["matches"][0]["line"])
        matched = self.call("runner_wait_for", runId=rid, pattern="localhost")
        self.assertEqual(matched["outcome"], "matched")
        for result in (first, matched, self.call("runner_status", runId=rid),
                       self.call("runner_list")[0], self.call("runner_list")[0]):
            self.assertEqual(result["endpoints"], ["http://localhost:8080"])
            self.assertTrue(result["endpointsTruncated"])

    def test_long_section_failure_reason_shares_preview(self):
        cmd = self.script("""import json
print('::run:: {"v":"section_start","name":"build"}')
print('::run:: ' + json.dumps(dict(v="section_end", name="build", status="failed", reason="x"*81000)))
""")
        first = self.call("runner_start", cmd=cmd)
        rid = first["runId"]
        status = self.call("runner_status", runId=rid, verbose=True)
        section = self.call("runner_section", runId=rid, name="build")
        for reply in (first, status, section):
            self.assertTrue(reply["outputTruncated"])
            self.assertLessEqual(json.dumps(reply).count("x"), 64000)
        self.assertEqual(first["result"], "failed")

    def test_mcp_preview_keeps_edges_and_searches_the_full_line(self):
        cmd = self.script(
            'import sys\nprint("START" + "a"*1250000 + "NEEDLE" + "b"*1250000 + "END")\n'
            'print("diagnostic", file=sys.stderr)'
        )
        first = self.call("runner_start", cmd=cmd)
        rid = first["runId"]
        full = "START" + "a" * 1250000 + "NEEDLE" + "b" * 1250000 + "END"
        self.assertEqual((Path(first["runRoot"]) / "stdout.log").read_text().rstrip(), full)
        status = self.call("runner_status", runId=rid, grep="NEEDLE", verbose=True)
        for reply in (first, status):
            self.assertTrue(reply["outputTruncated"])
            self.assertEqual(reply["stderr"], ["   1: diagnostic"])
            line = reply["stdout"][0]
            self.assertTrue(line.startswith("   1: START"))
            self.assertTrue(line.endswith("END"))
            self.assertIn("[omitted]", line)
            shown = len(line) + len(reply["stderr"][0])
            if "grep" in reply:
                hit = reply["grep"]["matches"][0]
                self.assertIn("NEEDLE", hit["line"])
                shown += len(hit["line"])
            self.assertLessEqual(shown, 64000)

        result = self.call("runner_grep", runId=rid, pattern="NEEDLE")
        self.assertEqual(result["totalMatches"], 1)
        self.assertTrue(result["truncated"])
        wait = self.call("runner_wait_for", runId=rid, pattern="NEEDLE")
        self.assertTrue(wait["match"]["truncated"])
        for hit in (result["matches"][0], wait["match"]):
            self.assertIn("NEEDLE", hit["line"])
            self.assertLessEqual(len(hit["line"]), 64000)
            self.assertEqual(hit["lineNo"], 1)

        # The TUI invokes the local CLI directly.
        cli = subprocess.check_output(
            [
                sys.executable,
                str(ROOT / "core/runner_core.py"),
                "grep",
                "--run-id",
                rid,
                "--pattern",
                "NEEDLE",
            ],
            cwd=self.root,
            env=self.env,
        )
        self.assertEqual(json.loads(cli)["matches"][0]["line"], full)

    def test_event_text_shares_preview_without_consuming_other_readers(self):
        cmd = self.script("""import json
print('::run:: {"v":"section_start","name":"work"}')
print("::run:: " + json.dumps(dict(v="event", msg="x"*50000+"middle"+"y"*50000)))
print('::run:: {"v":"section_end","name":"work","status":"ok"}')
""")
        result = self.call("runner_start", cmd=cmd)
        rid = result["runId"]
        for reader in (PREFIX + "-cli", "review"):
            status = self.call("runner_status", runId=rid, agent=reader, verbose=True)
            self.assertEqual(status["delta"]["newEventCount"], 3)
            self.assertEqual(self.call("runner_status", runId=rid, agent=reader)["delta"]["newEventCount"], 0)
            self.assertLess(len(json.dumps(status, ensure_ascii=False)), 70000)
        section = self.call("runner_section", runId=rid, name="work", grep="middle")
        for response in (result, section, status):
            self.assertTrue(response["outputTruncated"])
            self.assertIn("omitted", str(response))
            self.assertLess(len(json.dumps(response, ensure_ascii=False)), 70000)
        self.assertIn("middle", section["grep"]["matches"][0]["line"])
        raw = (Path(result["runRoot"]) / "stdout.log").read_text().splitlines()[1]
        self.assertEqual(len(json.loads(raw.removeprefix("::run:: "))["msg"]), 100006)

    def test_both_streams_share_the_preview_budget(self):
        cmd = self.script(
            "import sys\nfor stream in (sys.stdout, sys.stderr):\n"
            '    for i in range(400): print("first" + "x"*100 + "last", file=stream)'
        )
        data = self.call("runner_start", cmd=cmd)
        self.assertTrue(data["outputTruncated"])
        self.assertLessEqual(sum(map(len, data["stdout"] + data["stderr"])), 64000)
        for stream in ("stdout", "stderr"):
            self.assertEqual(len(data[stream]), 400)
            self.assertTrue(data[stream][0].startswith("   1: first"))
            self.assertTrue(data[stream][-1].endswith("last"))

        # A reporting error in one field must not relax other valid limits.
        self.config.write_text('{"blockingWaitSec":false,"mcp":{"previewChars":32000,"grepLimit":1}}')
        rid = data["runId"]
        reply = self.call("runner_status", runId=rid, grep="first", grepA=200)
        lines = reply["stdout"] + reply["stderr"]
        hits = reply["grep"]["matches"]
        self.assertEqual(len(hits), 1)
        self.assertTrue(all(": " in line and line.endswith("last") for line in lines))
        self.assertLessEqual(sum(map(len, lines + [hits[0]["line"]])), 32000)
        self.assertEqual(len(self.call("runner_grep", runId=rid, pattern="first")["matches"]), 1)
        self.assertEqual(len(self.call("runner_grep", runId=rid, pattern="first", limit=3)["matches"]), 3)
        self.assertIn("x" * 100, (self.root / RUN_DIR / rid / "stdout.log").read_text())
        self.config.write_text('{"mcp":{"previewChars":64001}}')
        self.assertIn("previewChars", self.call("runner_start", cmd=cmd, allow_error=True)["error"])

    def test_section_shares_space_with_embedded_grep(self):
        cmd = self.script(
            """import sys
print('::run:: {"v":"section_start","name":"build"}')
print("x"*90000 + "FOUND")
print("y"*70000, file=sys.stderr)
print('::run:: {"v":"section_end","name":"build","status":"ok"}')
"""
        )
        rid = self.call("runner_start", cmd=cmd)["runId"]
        reply = self.call("runner_section", runId=rid, name="build", grep="FOUND", grepB=1)
        self.assertTrue(reply["outputTruncated"])
        hit = reply["grep"]["matches"][0]
        self.assertTrue(hit["line"].endswith("FOUND"))
        shown = reply["logTail"] + reply["stderrTail"] + [hit["line"]]
        self.assertLessEqual(sum(map(len, shown + hit.get("context", {}).get("before", []))), 64000)

    def test_pytest_parameter_ids_and_long_quiet_traceback(self):
        name = "test_login[password - with suffix]"
        for progress in (
            f"tests/test_auth.py::{name} FAILED [100%]",
            ".F    [100%]",
        ):
            with self.subTest(progress=progress):
                output = (
                    f"{progress}\n===== FAILURES =====\n" + "trace\n" * 65
                    + "===== short test summary info =====\n"
                    + f"FAILED tests/test_auth.py::{name} - assert 422 == 420\n"
                    + "1 failed, 1 passed in 0.4s"
                )
                data = self.call("runner_start", cmd=self.script(f"print({output!r}); raise SystemExit(1)"))
                summary = data["testSummary"]
                self.assertEqual(summary["tests"]["passed"], 1)
                self.assertEqual(summary["packages"]["failed"], 1)
                failure, = summary["failures"]
                self.assertEqual(failure["test"], name)
                self.assertEqual(failure["detail"], ["assert 422 == 420"])
                self.assertEqual(failure["logRef"]["fromLine"], 1 if "::" in progress else 69)

    def test_pytest_collection_errors_link_to_each_files_traceback(self):
        output = """===== test session starts =====
===== ERRORS =====
____ ERROR collecting tests/test_a.py ____
Traceback:
E   ModuleNotFoundError: No module named 'missing'
____ ERROR collecting tests/test_b.py ____
E   ValueError: bad config
===== short test summary info =====
ERROR tests/test_a.py
ERROR tests/test_b.py
===== 2 errors in 0.1s ====="""
        data = self.call("runner_start", cmd=self.script(f"print({output!r}); raise SystemExit(2)"))
        summary = data["testSummary"]
        self.assertEqual(summary["tests"]["failed"], 2)
        self.assertEqual(summary["packages"]["failed"], 2)
        self.assertEqual(len(summary["nextCalls"]), 2)
        for i, reason in enumerate(("ModuleNotFoundError: No module named 'missing'", "ValueError: bad config")):
            failure = summary["failures"][i]
            self.assertEqual(failure["detail"], [reason])
            call = summary["nextCalls"][i]
            section = self.call(call["tool"], **call["args"])
            self.assertEqual(section["logTail"][-1], "E   " + reason)
            self.assertEqual(section["section"]["name"], failure["package"])

    def test_plain_go_failures_keep_detail_without_inventing_pass_totals(self):
        output = """--- FAIL: TestParent (0.00s)
    --- FAIL: TestParent/child (0.00s)
        red_test.go:12: child mismatch
--- FAIL: TestCost (0.00s)
    red_test.go:5: wrong cost
FAIL
FAIL example/red 0.12s
ok example/green 0.04s
FAIL"""
        result = self.call("runner_start", cmd=self.script(f"print({output!r}); raise SystemExit(1)"))
        summary = result["testSummary"]
        self.assertFalse(summary["tests"]["perTestCountsAvailable"])
        self.assertEqual(summary["packages"], dict(run=2, passed=1, failed=1))
        failures = {f["test"]: f.get("detail") for f in summary["failures"]}
        self.assertIsNone(failures["TestParent"])
        self.assertEqual(failures["TestParent/child"], ["red_test.go:12: child mismatch"])
        self.assertEqual(failures["TestCost"], ["red_test.go:5: wrong cost"])

    def test_adapter_text_shares_the_preview_budget(self):
        for framework, code in (
            ("go-test", "print('--- FAIL: TestData (0.01s)'); print('    data_test.go:7:', data); "
                        "print('FAIL example/data 0.01s')"),
            ("pytest", "print(f'test_x.py::test_data[{data}] FAILED [100%]'); "
                       "print('===== short test summary info ====='); "
                       "print(f'FAILED test_x.py::test_data[{data}] - wrong data'); "
                       "print('1 failed in 0.01s')"),
        ):
            with self.subTest(framework=framework):
                cmd = self.script("data = 'a'*45000 + 'NEEDLE' + 'b'*45000\n" + code)
                start = self.call("runner_start", cmd=cmd)
                self.assertEqual(start["parserUsed"], framework)
                self.assertEqual(start["result"], "failed")
                rid = start["runId"]
                follow = start["testSummary"]["nextCalls"][0]
                section = self.call(follow["tool"], **follow["args"])
                verbose = self.call("runner_status", runId=rid, verbose=True, since=0)
                search = self.call("runner_status", runId=rid, grep="NEEDLE", grepLimit=1)
                for response in (start, section, verbose, search):
                    self.assertTrue(response["outputTruncated"])
                    # Leave room for the small fixture's keys and metadata.
                    self.assertLess(len(json.dumps(response, ensure_ascii=False)), 72000)
                self.assertIn("NEEDLE", search["grep"]["matches"][0]["line"])
                self.assertEqual(search["testSummary"]["nextCalls"], [follow])

    def test_pytest_summary_does_not_consume_ordinary_logs(self):
        line = "Retried 1 failed migration in 2s"
        data = self.call("runner_start", cmd=self.script(f"print({line!r})"))
        self.assertEqual(data["result"], "success")
        self.assertNotIn("testSummary", data)
        self.assertIn(line, data["stdout"][0])
        output = "===== test session starts =====\n" + line + "\n===== 2 passed, 1 warning in 61.2s (0:01:01) ====="
        data = self.call("runner_start", cmd=self.script(f"print({output!r})"))
        self.assertEqual(data["result"], "success")
        self.assertEqual(data["testSummary"]["tests"]["passed"], 2)

    def test_pytest_multiple_invocations_keep_separate_results(self):
        for output in (
            "1 passed in 0.1s\n2 failed in 0.2s",
            "a.py::test_a PASSED\n1 passed in 0.1s\n"
            "a.py::test_a FAILED\nb.py::test_b FAILED\n2 failed in 0.2s",
        ):
            data = self.call("runner_start", cmd=self.script(f"print({output!r})"))
            summary = data["testSummary"]
            self.assertEqual(summary["tests"], dict(perTestCountsAvailable=True, passed=1, failed=2, skipped=0))
            args = summary["nextCalls"][0]["args"]
            self.assertEqual(args["occurrence"], 2)
            self.assertEqual(self.call("runner_section", **args)["section"]["status"], "failed")
        output = "a.py::test_a PASSED\n1 passed in 0.1s\nb.py::test_b FAILED"
        data = self.call("runner_start", cmd=self.script(f"print({output!r})"))
        self.assertEqual(data["testSummary"]["tests"]["failed"], 1)
        self.assertEqual(data["testSummary"]["packages"]["incomplete"], 1)

    def test_quiet_pytest_keeps_totals_and_failure_location(self):
        output = """..Fs
=========================== short test summary info ============================
FAILED test_a.py::test_bad - assert 1 == 2
1 failed, 2 passed, 1 skipped in 0.02s"""
        data = self.call("runner_start", cmd=self.script(f"print({output!r}); raise SystemExit(1)"))
        summary = data["testSummary"]
        self.assertEqual(summary["tests"], dict(perTestCountsAvailable=True, passed=2, failed=1, skipped=1))
        self.assertEqual(summary["failures"][0]["test"], "test_bad")
        self.assertEqual(summary["nextCalls"][0]["args"]["name"], "test_a.py")
        data = self.call(
            "runner_start", cmd=self.script("print('4 deselected in 0.02s'); raise SystemExit(5)")
        )
        self.assertEqual(data["testSummary"]["status"], "no_tests")
        self.assertEqual(data["result"], "failed")

    def test_invalid_launch_does_not_allocate_or_replace_history(self):
        for args, reason in (
            ({"cwd": "missing"}, "cwd"),
            ({"cmd": "echo a\x00b"}, "NUL"),
            ({"cmd": "echo \ud800"}, "Unicode"),
        ):
            data = self.call("runner_start", allow_error=True, **({"cmd": "echo hi"} | args))
            self.assertIn(reason, data["error"])
        self.assertEqual(self.call("runner_list"), [])
        folder = self.root / "app"
        folder.mkdir()
        rid = self.call("runner_start", cmd="echo original", cwd="app")["runId"]
        folder.rmdir()
        error = self.call("runner_restart", runId=rid, allow_error=True)
        self.assertIn("cwd", error["error"])
        self.assertIn("original", str(self.call("runner_status", runId=rid)["stdout"]))

    def test_malformed_stdout_does_not_break_project_listing(self):
        first = self.call("runner_start", cmd="echo null")
        bad = [
            "not-json",
            "null",
            "[]",
            '{"v":[]}',
            '{"v":"event","ts":"oops"}',
            '{"v":"section_end","name":["build"]}',
            '{"v":"metric","n":NaN}',
        ]
        lines = [
            '{"v":"section_start","name":"build"}',
            *bad,
            '{"v":"event","msg":"after"}',
            '{"v":"section_end","name":"build","status":"ok"}',
        ]
        cmd = self.script(f"for line in {lines!r}: print('::run:: ' + line)")
        result = self.call("runner_start", cmd=cmd)
        rid = result["runId"]
        self.assertEqual(result["result"], "success")
        events = self.call("runner_status", runId=rid, since=0)["delta"]["newEvents"]
        self.assertEqual(
            [e["kind"] for e in events],
            ["section_start", *(["malformed"] * len(bad)), "event", "section_end"],
        )
        self.assertEqual(events[-2]["msg"], "after")
        self.assertEqual({r["runId"] for r in self.call("runner_list")}, {rid, first["runId"]})
        self.call("runner_section", runId=rid, name="build")

    def test_runnerlog_literal_fields(self):
        cli = [sys.executable, str(ROOT / "lib/runnerlog")]
        for verb, key, text in (
            ("section_start", "name", "target=mac"),
            ("event", "msg", "count=2"),
            ("fail", "msg", "step=2 failed"),
        ):
            result = subprocess.run([*cli, verb, text, "attempt=3"], capture_output=True, text=True)
            self.assertEqual(result.returncode, int(verb == "fail"), result.stderr)
            event = json.loads(result.stdout.removeprefix("::run:: "))
            self.assertEqual((event[key], event["attempt"]), (text, 3))
        for args in (["section_start"], ["section_end", "build", "typo"]):
            result = subprocess.run([*cli, *args], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(args[0], result.stderr)
            self.assertEqual(result.stdout, "")

    def test_tool_input_errors_are_correctable(self):
        for args in ({}, {"runId": "example", "since": "1"}, {"runId": "example", "since": 1.5}):
            result = self.rpc("tools/call", name="runner_status", arguments=args)
            self.assertTrue(result["isError"])
            self.assertIn("error", json.loads(result["content"][0]["text"]))
        self.send(dict(id="unknown", method="tools/call", params=dict(name="unknown", arguments={})))
        self.assertEqual(json.loads(self.server.stdout.readline())["error"]["code"], -32602)

    def test_page_explicitly_without_rewinding_other_readers(self):
        cmd = self.script("""import json
for n in range(401):
    print('::run:: ' + json.dumps(dict(v='event', msg=str(n))))
""")
        first = self.call("runner_start", cmd=cmd)
        rid = first["runId"]
        page = first["delta"]
        messages = []
        for cursor in (200, 400, 401):
            self.assertEqual(page["cursor"], cursor)
            messages.extend(item["msg"] for item in page["newEvents"])
            page = self.call("runner_status", runId=rid, since=cursor)["delta"]
        self.assertEqual(messages, list(map(str, range(401))))
        self.assertFalse(self.call("runner_status", runId=rid)["delta"]["newEvents"])
        self.assertEqual(self.call("runner_status", runId=rid, agent="other")["delta"]["cursor"], 200)

    @unittest.skipUnless(sys.platform == "darwin", "macOS ps timestamps")
    def test_different_client_timezone_keeps_service_live(self):
        self.close()
        self.env["TZ"] = "UTC"
        self.connect()
        rid = self.call("runner_start", cmd=self.service(), blocking=False)["runId"]
        self.jobs.add(rid)
        self.close()
        self.env["TZ"] = "America/Phoenix"
        self.connect()
        self.assertEqual(self.call("runner_status", runId=rid, wait=False)["state"], "running")
        self.assertTrue(self.call("runner_kill", runId=rid)["killed"])
        self.jobs.remove(rid)

    def test_status_accepts_its_own_cursor(self):
        cmd = self.script("""print('::run:: {"v":"event","msg":"ready"}')""")
        start = self.call("runner_start", cmd=cmd)
        rid = start["runId"]
        status = self.call("runner_status", runId=rid, since=start["delta"]["cursor"])
        self.assertEqual(status["delta"]["newEventCount"], 0)
        replay = self.call("runner_status", runId=rid, since=start["delta"]["since"])
        self.assertEqual(replay["delta"]["newEventCount"], 1)
        self.assertEqual(self.call("runner_status", runId=rid, since=1.0)["delta"]["newEventCount"], 0)

    def test_marker_sections_and_test_parser(self):
        command = self.script("""print('::run:: {"v":"section_start","name":"build"}')
print('::run:: {"v":"section_end","name":"build","status":"ok"}')
""")
        data = self.call("runner_start", cmd=command)
        self.assertEqual(data["sectionsDone"], 1, data)
        self.call("runner_section", runId=data["runId"], name="build")
        data = self.call(
            "runner_start", cmd=self.script("print('ok   example/test  0.005s')"), parser="go-test"
        )
        self.assertEqual(data.get("parserUsed"), "go-test", data)
        self.assertEqual(data["testSummary"]["status"], "packages_ok")
        self.assertNotIn("stdout", data)
        self.assertEqual(data["delta"]["newEvents"], [])

    @unittest.skipIf(os.name == "nt", "POSIX executable fixtures")
    def test_every_backend_through_mcp(self):
        """Fake only the external CLI, exercising command, renderer, store and resume."""
        self.close()
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        names = json.loads((ROOT / "lib/agents/registry.json").read_text())["agents"]
        for name in names:
            self.env.pop(f"RUNNER_MCP_{name.upper()}_BIN", None)
        self.env["HOME"] = str(self.root)
        ssh = self.root / "ssh"
        ssh.write_text('#!/bin/bash\n[[ "$6" == fixture ]] || exit 42\nexec bash -c "$7"\n')
        ssh.chmod(0o700)
        self.connect()
        workspace = self.root / "workspace"
        (workspace / ".git").mkdir(parents=True)
        for name in names:
            with self.subTest(agent=name):
                fixture = json.loads((Path(__file__).parent / "agents" / (name + ".json")).read_text())
                sid = fixture["session"]
                initial_model, switched_model = fixture["models"]
                cli = self.root / ("provider's fixture " + name)
                self.config.write_text(json.dumps({"agents": {"executables": {name: str(cli)}}}))
                cli.write_text(
                    f"#!{sys.executable}\n"
                    + f"sid = {sid!r}\nfixture = {fixture!r}\n"
                    + r"""
import sys, json, os
from pathlib import Path
args = sys.argv[1:]
if args == fixture.get("probeArgs"):
    print(fixture["probeOutput"])
    sys.exit(0)
assert all("fixture first" not in a and "fixture again" not in a for a in args)
prompt = sys.stdin.read()
assert "fixture" in prompt
switched = prompt.endswith(("fixture hold", "fixture redirected"))
model = fixture["models"][1 if switched else 0]
flags = [arg.replace("$MODEL", model) for arg in fixture["modelArgs"]]
assert any(args[i:i+len(flags)] == flags for i in range(len(args))), (args, flags)
expected = Path(sys.argv[0]).parent
if "ssh fixture" in prompt:
    assert prompt.endswith(os.environ["EXPECTED_PROMPT"]), repr(prompt)
if "again" not in prompt or "ssh fixture" in prompt:
    expected /= "workspace"
assert Path.cwd() == expected, Path.cwd()
assert all(flag in args for flag in fixture["flags"]), args
print("null")
print("[]")
reply = "continued" if any(sid in arg for arg in args) else "fresh"
for event in fixture["progress"]:
    print(json.dumps(event).replace("$SID", sid), flush=True)
if prompt.endswith("fixture hold"):
    import time
    print("fixture waiting", file=sys.stderr, flush=True)
    time.sleep(45)
for event in fixture["success"]:
    print(json.dumps(event).replace("$SID", sid).replace("$REPLY", reply))
"""
                )
                cli.chmod(0o755)
                first = self.call(
                    AGENT, agent=name, model=initial_model, ask="fixture first", cwd="workspace", blocking=False
                )
                self.assertEqual(first["agent"]["model"], initial_model)
                rid = first["runId"]
                self.assertEqual(first["name"], f"{name}-agent")
                self.assertEqual(Path(first["runRoot"]), workspace / RUN_DIR / rid)
                self.assertTrue(first["remoteSession"])
                self.assertIn(rid, [run["runId"] for run in self.call("runner_list")])
                local = next(
                    row for row in self.call("runner_list", cwd=str(workspace)) if row["runId"] == rid
                )
                self.assertNotIn("remoteSession", local)
                self.assertEqual(local["agent"]["model"], initial_model)
                reply = self.call(AGENT, runId=rid)
                self.assertEqual(reply["agent"]["model"], initial_model)
                self.assertEqual(reply.get("finalReply", {}).get("text"), "fresh", reply)
                self.assertEqual(reply["agent"]["backendSessionId"], sid)
                # A new client without the global index can find the run locally.
                self.close()
                self.env["XDG_STATE_HOME"] = str(self.root / ("state-" + name))
                self.connect()
                self.assertEqual(self.call("runner_status", runId=rid)["runId"], rid)
                again = self.call(AGENT, runId=rid, ask="fixture again", cwd=str(self.root))
                self.assertEqual(again.get("finalReply", {}).get("text"), "continued", again)
                self.assertEqual(again["agent"]["turn"], 2)
                self.assertEqual(again["agent"]["model"], initial_model)
                self.assertEqual(again["agent"]["backendSessionId"], sid)
                self.assertEqual(
                    (workspace / RUN_DIR / rid / "prompts/1.md").read_text(), "fixture first"
                )

                # Steering replaces an active turn immediately, including after reconnect.
                self.call(
                    AGENT, runId=rid, model=switched_model, ask="fixture hold", blocking=False, cwd=str(workspace)
                )
                self.jobs.add(rid)
                ready = self.call("runner_wait_for", runId=rid, pattern="fixture waiting", stream="stderr")
                self.assertEqual(ready["outcome"], "matched")
                rejected = self.call(AGENT, runId=rid, model="/bad model", ask="invalid", allow_error=True)
                self.assertEqual(rejected["invalidModel"], "/bad model")
                self.assertEqual(self.call("runner_status", runId=rid, wait=False)["agent"]["turnState"], "running")
                redirected = self.call(AGENT, runId=rid, ask="fixture redirected", cwd=str(workspace))
                self.assertEqual(redirected["agent"]["turn"], 4)
                self.assertEqual(redirected["agent"]["model"], switched_model)
                self.assertEqual(redirected["finalReply"]["text"], "continued")
                self.jobs.remove(rid)
                self.assertEqual(self.call("runner_grep", runId=rid, pattern="fresh")["matches"], [])
                self.assertTrue(self.call("runner_grep", runId=rid, pattern="fresh", allTurns=True)["matches"])
                history = self.call("runner_status", runId=rid, grep="fresh", grepStream="stdout")["grep"]
                self.assertEqual(history["scope"], "all-turns")
                self.assertEqual(history["totalTurns"], 4)
                self.assertEqual([m["turn"] for m in history["matches"]], [1])
                self.assertEqual(self.call("runner_list", cwd=str(workspace))[0]["agent"]["turnState"], "complete")

                # The same module must work without a usable local executable.
                (self.root / name).symlink_to(cli)
                self.config.write_text(json.dumps({
                    "remoteHosts": {"enabled": True, "hosts": {"fixture": {"shell": "bash"}}},
                    "agents": {"executables": {name: "missing-local-agent"}},
                }))
                self.close()
                ask = "ssh fixture again 🌵\n' $HOME $(exit 1) | & > \""
                self.env["EXPECTED_PROMPT"] = ask
                self.connect()
                ssh_one = self.call(
                    AGENT, agent=name, remoteHost="fixture", cwd=str(workspace), ask=ask, model=initial_model
                )
                self.assertEqual(ssh_one.get("finalReply", {}).get("text"), "fresh", ssh_one)
                remote_id = ssh_one["runId"]
                self.assertTrue((self.root / RUN_DIR / remote_id).is_dir())
                self.assertFalse((workspace / RUN_DIR / remote_id).exists())
                self.close()
                self.connect()
                ssh_two = self.call(AGENT, runId=remote_id, ask=ask, cwd=str(self.root))
                self.assertEqual(ssh_two.get("finalReply", {}).get("text"), "continued", ssh_two)
                self.assertEqual(ssh_two["remote"]["alias"], "fixture")
                self.assertEqual(ssh_two["remote"]["cwd"], str(workspace))
                self.assertEqual(ssh_two["agent"]["backendSessionId"], sid)
                self.assertEqual(ssh_two["agent"]["model"], initial_model)

    @unittest.skipUnless(os.getenv("RUNNER_LIVE_AGENTS"), "opt in to authenticated agent turns")
    def test_live_agents(self):
        """Exercise selected real CLIs without changing their normal provider/model selection."""
        names = [n.strip() for n in os.environ["RUNNER_LIVE_AGENTS"].split(",")]
        manifest = json.loads((ROOT / "lib/agents/registry.json").read_text())
        self.assertTrue(set(names) <= manifest["agents"].keys(), names)
        self.close()
        # Some providers keep their selected model under XDG_STATE_HOME.
        self.env.pop("XDG_STATE_HOME", None)
        if "XDG_STATE_HOME" in os.environ:
            self.env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"]
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.connect()
        for name in names:
            with self.subTest(agent=name):
                token = str(uuid.uuid4())
                one = self.call(
                    AGENT, agent=name,
                    ask=f"Remember the UUID {token} for the next turn. For this turn only, reply READY. No tools.",
                )
                self.assertEqual(one.get("finalReply", {}).get("text"), "READY", one)
                rid = one["runId"]
                self.assertIn("error", self.call("runner_restart", runId=rid, allow_error=True))
                self.close()
                self.connect()
                two = self.call(
                    AGENT, runId=rid, ask="Reply only with the UUID from my previous message. No tools."
                )
                self.assertEqual(two.get("finalReply", {}).get("text"), token, two)
                self.assertEqual(two["agent"]["turn"], 2)
                self.assertEqual(two["agent"]["backendSessionId"], one["agent"]["backendSessionId"])
                self.assertEqual(two["runId"], rid)
                print(name, "recalled random UUID across server restart", rid)


if __name__ == "__main__":
    unittest.main()
