"""Runner command line entry point and isolated MCP request worker."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.cli import main

if __name__ == "__main__":
    if sys.argv[1:] == ["_request"]:
        sys.exit(main(json.loads(sys.stdin.buffer.read())))
    sys.exit(main())
