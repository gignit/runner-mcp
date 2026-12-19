"""Runner command line entry point and isolated MCP request worker."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.cli import main

if __name__ == "__main__":
    if sys.argv[1:] == ["_request"]:
        from core.waiting import watch_disconnect

        argv = json.loads(sys.stdin.buffer.readline())
        watch_disconnect(sys.stdin.fileno())
        sys.exit(main(argv, mcp=True))
    sys.exit(main())
