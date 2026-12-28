"""Newline-delimited MCP stdio transport. Each request has an isolated worker."""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.identity import PREFIX
from core.protocol import AGENT, CATALOG, arguments
from core.settings import VERSION

GUIDE = dict(uri=f"{PREFIX}://guide", name="Runner usage guide", mimeType="text/markdown")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
REMIND = {AGENT, *(f"{PREFIX}_{op}" for op in ("start", "status", "wait_for", "list"))}


async def execute(argv, cancel):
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
    # One line dispatches the request. Closing the pipe cancels only
    # waiting, never the transaction between publishing a run and spawning.
    worker.stdin.write(json.dumps(argv).encode() + b"\n")
    cancel.add_done_callback(lambda _: worker.stdin.close())
    out, err, _ = await asyncio.gather(worker.stdout.read(), worker.stderr.read(), worker.wait())
    worker.stdin.close()
    if cancel.cancelled():
        raise asyncio.CancelledError
    failed = worker.returncode != 0
    data = (err or out) if failed else out
    return failed, data.decode(errors="replace").strip()


async def dispatch(method, params, cancel):
    if method == "initialize":
        version = params.get("protocolVersion")
        return dict(
            protocolVersion=version if version in VERSIONS else VERSIONS[0],
            serverInfo=dict(name=PREFIX, version=VERSION),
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
        _, text = await execute(["guide"], cancel)
        return dict(contents=[dict(uri=GUIDE["uri"], mimeType=GUIDE["mimeType"], text=text)])
    if method == "tools/call":
        name = params["name"]
        if name not in CATALOG:
            raise ValueError(f"Unknown tool: {name}")
        try:
            argv = arguments(name, params.get("arguments", {}))
        except ValueError as exc:
            # Let the caller correct a known tool's inputs without a transport error.
            failed, text = True, json.dumps({"error": str(exc)})
        else:
            failed, text = await execute(argv, cancel)
        content = [dict(type="text", text=text)]
        if not failed and name in REMIND:
            content.append(
                dict(type="text", text="Surface relevant results, URLs, warnings and failures to the user.")
            )
        return dict(content=content, isError=failed)
    raise NotImplementedError(method)


def reply(request_id, **body):
    print(json.dumps(dict(jsonrpc="2.0", id=request_id, **body)), flush=True)


async def handle(msg, cancel):
    if cancel.cancelled():
        return
    key = msg["id"]
    try:
        result = await dispatch(msg["method"], msg.get("params", {}), cancel)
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
        except (ValueError, RecursionError):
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
                    tasks[target][1].cancel()
            continue
        key = msg["id"]
        if type(key) not in (str, int) or key in tasks:
            reply(None, error=dict(code=-32600, message="Invalid or duplicate request ID"))
            continue
        # A cancellation notification followed by EOF is idempotent.
        # Keep draining the worker pipes until dispatch has finished.
        cancel = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(handle(msg, cancel))
        tasks[key] = (task, cancel)
        task.add_done_callback(lambda task, k=key: tasks.pop(k, None))
    for _, cancel in tasks.values():
        cancel.cancel()
    await asyncio.gather(*(task for task, _ in tasks.values()), return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
