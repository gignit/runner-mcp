"""Stream Messages events while preserving its exit status and native stderr."""

import json
import subprocess
import sys


def error(message):
    print(json.dumps(dict(type="runner_error", message=message)), file=sys.stderr, flush=True)


def main():
    try:
        proc = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, encoding="utf-8", errors="replace")
    except OSError as exc:
        error(f"Cannot start agent: {exc}")
        return 1
    result = False
    with proc:
        for line in proc.stdout:
            print(line, end="", file=sys.stderr, flush=True)
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "result":
                result = True
            if event.get("type") == "assistant" and isinstance(event.get("message"), dict):
                content = event["message"].get("content")
                if not isinstance(content, list):
                    continue
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                        print(part.get("text", ""), flush=True)
    if not result:
        error(f"Agent exited without a result (exit {proc.returncode})")
        return proc.returncode or 1
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
