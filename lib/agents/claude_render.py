"""Stream Claude events while preserving its exit status and native stderr."""

import json
import subprocess
import sys


def error(message):
    print(json.dumps(dict(type="runner_error", message=message)), file=sys.stderr, flush=True)


def main():
    try:
        proc = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, encoding="utf-8", errors="replace")
    except OSError as exc:
        error(f"Cannot start Claude Code: {exc}")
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
                for part in event["message"].get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "text":
                        print(part.get("text", ""), flush=True)
    if not result:
        error(f"Claude Code exited without a result (exit {proc.returncode})")
        return proc.returncode or 1
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
