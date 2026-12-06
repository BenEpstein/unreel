import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from program import SHARED, program

from unreel import door_setup

OWNER = "owner@example.com"
NAME = "mac.example-tailnet.ts.net"
ME = {"UserID": 7, "DNSName": f"{NAME}.", "CapMap": {"https": None}}
STATUS = {"BackendState": "Running", "Self": ME, "User": {"7": {"LoginName": OWNER}}}

TAILSCALE = """import json, os, pathlib, sys
if "TERM" not in os.environ and "TAILSCALE_BE_CLI" not in os.environ:
    print("The Tailscale GUI failed to start: (Tailscale.CLIError error 3.)", file=sys.stderr)
    sys.exit(0)
here = pathlib.Path(__file__).parent
net = json.loads((here / "tailnet.json").read_text())
with (here / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(["tailscale", *sys.argv[1:]]) + "\\n")
serve = net["serve"] or {}
def keep():
    net["serve"] = {part: held for part, held in serve.items() if held} or None
    (here / "tailnet.json").write_text(json.dumps(net))
if not net["status"]:
    sys.exit("failed to connect to local Tailscale service")
match sys.argv[1:]:
    case ["status", "--json"]:
        print(json.dumps(net["status"]))
    case ["whois", "--json", address] if address in net["whois"]:
        print(json.dumps(net["whois"][address]))
    case ["serve", "status", "--json"]:
        print(json.dumps(net["serve"]))
    case ["serve", "--bg", "--https=8443", proxy]:
        serve.setdefault("TCP", {})["8443"] = {"HTTPS": True}
        host = net["status"]["Self"]["DNSName"].removesuffix(".") + ":8443"
        serve.setdefault("Web", {})[host] = {"Handlers": {"/": {"Proxy": proxy}}}
        keep()
    case ["serve", "--https=8443", "--set-path=/", "off"]:
        [host] = [host for host in serve.get("Web", {}) if host.endswith(":8443")] or sys.exit("handler does not exist")
        del serve["Web"][host]["Handlers"]["/"]
        if not serve["Web"][host]["Handlers"]:
            del serve["Web"][host], serve["TCP"]["8443"]
        keep()
    case _:
        sys.exit("peer not found")
"""

LAUNCHCTL = """import json, pathlib, plistlib, sys
here = pathlib.Path(__file__).parent
loaded = json.loads((here / "launchd.json").read_text())
running = json.loads((here / "running.json").read_text())
stopping = json.loads((here / "stopping.json").read_text())
with (here / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(["launchctl", *sys.argv[1:]]) + "\\n")
if sys.argv[1] in json.loads((here / "refused.json").read_text()):
    sys.exit(f"{sys.argv[1]} refused by the test")


def unload(target):
    global running
    del loaded[target]
    running = [name for name in running if name != target]


failed = None
match sys.argv[1:]:
    case ["print", target] if stopping["left"].get(target) == 0:
        del stopping["left"][target]
        unload(target)
        failed = 113
    case ["print", target] if target in loaded:
        if target in stopping["left"]:
            stopping["left"][target] -= 1
        state = "running" if target in running else "not running"
        print(f"{target} = {{\\n\\tpath = {loaded[target]}\\n\\ttype = LaunchAgent\\n\\tstate = {state}\\n}}")
    case ["print", target]:
        failed = 113
    case ["bootstrap", domain, file]:
        plist = plistlib.loads(pathlib.Path(file).read_bytes())
        target = f"{domain}/{plist['Label']}"
        if target in loaded:
            failed = "Bootstrap failed: 5: Input/output error"
        else:
            loaded[target] = file
            if plist.get("RunAtLoad"):
                running = sorted({*running, target})
    case ["bootout", target] if target in stopping["after_bootout"]:
        stopping["left"][target] = stopping["after_bootout"].pop(target)
    case ["bootout", target] if target in loaded:
        unload(target)
    case ["kickstart", target] if target in loaded:
        running = sorted({*running, target})
    case _:
        failed = "Boot-out failed: 3: No such process"
(here / "launchd.json").write_text(json.dumps(loaded))
(here / "running.json").write_text(json.dumps(running))
(here / "stopping.json").write_text(json.dumps(stopping))
sys.exit(failed)
"""


def real_tools_in_reach() -> list[str]:
    """A fake program is a link into SHARED, so anything else these names reach is the Mac's own."""
    found = {"launchctl": shutil.which("launchctl"), "tailscale": door_setup.tailscale_cli()}
    return [
        f"{name} at {path}" for name, path in found.items() if path and Path(path).resolve().parent != SHARED.resolve()
    ]


WRITES = (["serve", "--bg"], ["serve", "--https=8443"], ["funnel"], ["bootstrap"], ["bootout"])


class Fakes:
    def __init__(self, folder: Path, status: Mapping[str, Any] | None = None, tailscale: bool = True) -> None:
        self.folder = folder
        folder.mkdir()
        tools = {"launchctl": LAUNCHCTL, **({"tailscale": TAILSCALE} if tailscale else {})}
        for name, script in tools.items():
            program(folder / name, script)
        self.net(STATUS if status is None else status)
        (folder / "launchd.json").write_text("{}")
        (folder / "running.json").write_text("[]")
        self.stays_after_bootout({})
        self.refuse()

    def loaded_by_hand(self, loaded: dict[str, str]) -> None:
        (self.folder / "launchd.json").write_text(json.dumps(loaded))

    def stays_after_bootout(self, prints: dict[str, int]) -> None:
        """Each target stays loaded, stopping, for that many `launchctl print`s after its bootout."""
        (self.folder / "stopping.json").write_text(json.dumps({"after_bootout": prints, "left": {}}))

    def refuse(self, *launchctl: str) -> None:
        (self.folder / "refused.json").write_text(json.dumps(launchctl))

    def net(
        self, status: Mapping[str, Any], serve: Mapping[str, Any] | None = None, whois: Mapping[str, Any] | None = None
    ) -> None:
        (self.folder / "tailnet.json").write_text(json.dumps({"status": status, "serve": serve, "whois": whois or {}}))

    @property
    def cli(self) -> str:
        return str(self.folder / "tailscale")

    def serve(self) -> dict[str, Any] | None:
        serve: dict[str, Any] | None = json.loads((self.folder / "tailnet.json").read_text())["serve"]
        return serve

    def set_serve(self, serve: dict[str, Any] | None) -> None:
        net = json.loads((self.folder / "tailnet.json").read_text())
        (self.folder / "tailnet.json").write_text(json.dumps(net | {"serve": serve}))

    def stopped_by_itself(self, target: str) -> None:
        (self.folder / "running.json").write_text(json.dumps([t for t in self.running() if t != target]))

    def running(self) -> list[str]:
        running: list[str] = json.loads((self.folder / "running.json").read_text())
        return running

    def loaded(self) -> dict[str, str]:
        loaded: dict[str, str] = json.loads((self.folder / "launchd.json").read_text())
        return loaded

    def calls(self) -> list[list[str]]:
        file = self.folder / "calls.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def writes(self) -> list[list[str]]:
        return [call for call in self.calls() if any(call[1 : 1 + len(w)] == w for w in WRITES)]

    @staticmethod
    def domain() -> str:
        return f"gui/{os.getuid()}"
