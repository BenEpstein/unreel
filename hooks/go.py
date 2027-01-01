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
