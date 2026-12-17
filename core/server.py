"""Newline-delimited MCP stdio transport. Each request has an isolated worker."""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.protocol import AGENT, CATALOG, arguments
from core.settings import VERSION

GUIDE = dict(uri="runner://guide", name="Runner usage guide", mimeType="text/markdown")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
REMIND = {"runner_start", "runner_status", "runner_wait_for", "runner_list", AGENT}


async def execute(argv):
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-X",
        "utf8",
        str(ROOT / "core/runner_core.py"),
        "_request",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await worker.communicate(json.dumps(argv).encode())
    except asyncio.CancelledError:
        if worker.returncode is None:
            worker.terminate()
            await worker.wait()
        raise
    failed = worker.returncode != 0
    data = (err or out) if failed else out
    return failed, data.decode(errors="replace").strip()


async def dispatch(method, params):
    if method == "initialize":
        version = params.get("protocolVersion")
        return dict(
            protocolVersion=version if version in VERSIONS else VERSIONS[0],
            serverInfo=dict(name="runner", version=VERSION),
            capabilities=dict(tools={}, resources={}),
        )
    if method == "ping":
        return {}
    if method == "tools/list":
        return dict(tools=[t for t, _, _ in CATALOG.values()])
    if method == "resources/list":
        return dict(resources=[GUIDE])
    if method == "resources/templates/list":
        return dict(resourceTemplates=[])
    if method == "resources/read":
        if params.get("uri") != GUIDE["uri"]:
            raise ValueError("Unknown resource")
        _, text = await execute(["guide"])
        return dict(contents=[dict(uri=GUIDE["uri"], mimeType=GUIDE["mimeType"], text=text)])
    if method == "tools/call":
        name = params["name"]
        failed, text = await execute(arguments(name, params.get("arguments", {})))
        content = [dict(type="text", text=text)]
        if not failed and name in REMIND:
            content.append(
                dict(type="text", text="Surface relevant results, URLs, warnings and failures to the user.")
            )
        return dict(content=content, isError=failed)
    raise NotImplementedError(method)


def reply(request_id, **body):
    print(json.dumps(dict(jsonrpc="2.0", id=request_id, **body)), flush=True)


async def handle(msg):
    key = msg["id"]
    try:
        result = await dispatch(msg["method"], msg.get("params", {}))
        reply(key, result=result)
    except NotImplementedError:
        reply(key, error=dict(code=-32601, message="Method not found"))
    except (KeyError, TypeError, ValueError) as exc:
        reply(key, error=dict(code=-32602, message=str(exc)))
    except Exception as exc:
        reply(key, error=dict(code=-32603, message=str(exc)))


async def main():
    tasks = {}
    while line := await asyncio.to_thread(sys.stdin.buffer.readline):
        try:
            msg = json.loads(line)
        except ValueError:
            reply(None, error=dict(code=-32700, message="Invalid JSON"))
            continue
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("method"), str)
        ):
            reply(None, error=dict(code=-32600, message="Invalid request"))
            continue
        if not isinstance(msg.get("params", {}), dict):
            reply(msg.get("id"), error=dict(code=-32602, message="Expected object params"))
            continue
        if "id" not in msg:
            if msg["method"] == "notifications/cancelled":
                target = msg.get("params", {}).get("requestId")
                if type(target) in (str, int) and target in tasks:
                    tasks[target].cancel()
            continue
        key = msg["id"]
        if type(key) not in (str, int) or key in tasks:
            reply(None, error=dict(code=-32600, message="Invalid or duplicate request ID"))
            continue
        tasks[key] = asyncio.create_task(handle(msg))
        tasks[key].add_done_callback(lambda task, k=key: tasks.pop(k, None))
    await asyncio.gather(*tasks.values(), return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
