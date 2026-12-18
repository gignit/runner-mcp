"""Mirror Copilot CLI JSONL to stderr and render complete replies on stdout."""

import json
import sys


def main() -> None:
    for line in sys.stdin:
        sys.stderr.write(line)
        sys.stderr.flush()
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (
            isinstance(event, dict)
            and event.get("type") == "assistant.message"
            and isinstance(event.get("data"), dict)
        ):
            text = event.get("data", {}).get("content")
            if isinstance(text, str) and text.strip():
                print(text.rstrip(), flush=True)


if __name__ == "__main__":
    main()
