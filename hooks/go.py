"""The check's own Go, for the Funnel node's tests: `fetch` gets the pinned Go and the node's modules, `test` runs the
node's tests offline with them, as the check's `go` step does. It lives in the check's cache, not the tools folder,
since setup deletes its own Go after each build."""

import sys
from pathlib import Path

from unreel import setup

FOLDER = Path("~/.cache/unreel/go").expanduser()
match sys.argv[1:]:
    case ["fetch"]:
        setup.fetch_go(FOLDER)
    case ["test"]:
        setup.test_node(FOLDER)
    case _:
        raise SystemExit("uv run --locked python hooks/go.py fetch|test")
