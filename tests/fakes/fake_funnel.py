import json
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from program import program

from unreel import funnel
from unreel.settings import Settings

FUNNEL_NAME = "unreel.example-tailnet.ts.net"

NODE = """import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
args = sys.argv[1:]
with (here / "node-calls.jsonl").open("a") as calls:
    calls.write(json.dumps({"args": args, "env": sorted(os.environ)}) + "\\n")
state = pathlib.Path(args[args.index("-dir") + 1])
match args[0]:
    case "login" if (here / "node-refuses").exists():
        sys.exit("login: the control server did not answer")
    case "login" if (here / "node-hangs").exists():
        import time
        time.sleep(60)
    case "login":
        (state / "tailscaled.state").write_text("{}")
        print((here / "node-name").read_text())
    case "logout" if (here / "node-refuses").exists():
        sys.exit("logout: the control server did not answer")
    case "logout" if (here / "node-hangs").exists():
        import time
        time.sleep(60)
    case "logout":
        pass
    case _:
        sys.exit(f"the fake node runs only login and logout, not {args}")
"""

GO = """import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
with (here.parents[2] / "go-calls.jsonl").open("a") as calls:
    calls.write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ)}) + "\\n")
match sys.argv[1:]:
    case ["version"]:
        print((here / "version").read_text() if (here / "version").exists() else "go version go1.27.4 darwin/arm64")
    case ["build", *_, "-o", out, "."]:
        pathlib.Path(out).write_text("built")
"""


@contextmanager
def short_tools() -> Iterator[Settings]:
    """A tools folder whose door socket path macOS can hold: a test's own tmp_path is too long for it."""
    folder = Path(tempfile.mkdtemp(prefix="unreel-", dir="/tmp"))
    try:
        yield Settings(tools=folder / "tools", library=folder / "library")
    finally:
        shutil.rmtree(folder)


def node(settings: Settings, name: str = FUNNEL_NAME) -> None:
    """A Funnel node built from this source, that signs in as `name`."""
    built = funnel.program(settings)
    built.parent.mkdir(parents=True, exist_ok=True)
    program(built, NODE)
    (built.parent / "node-name").write_text(name)
    funnel.stamp(settings).write_text(funnel.source_digest())


def node_calls(settings: Settings) -> list[dict[str, Any]]:
    file = funnel.program(settings).parent / "node-calls.jsonl"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def go(folder: Path) -> Path:
    """A fake Go in `folder`, which keeps its calls beside `folder`: setup deletes `folder` after a build."""
    binary = folder / "go" / "bin" / "go"
    binary.parent.mkdir(parents=True)
    program(binary, GO)
    return binary


def go_calls(folder: Path) -> list[dict[str, Any]]:
    file = folder.parent / "go-calls.jsonl"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []
