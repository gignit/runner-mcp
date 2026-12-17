"""Keep the raw stream on stderr, with only conversational text on stdout."""

import json
import sys

for line in sys.stdin:
    print(line, end="", file=sys.stderr, flush=True)
    try:
        event = json.loads(line)
    except ValueError:
        continue
    if event.get("type") == "assistant":
        for part in event["message"].get("content", []):
            if part.get("type") == "text":
                print(part["text"], flush=True)
