import hashlib
import hmac
import json
import os
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import launchd
from . import settings as settings_module
from .settings import Settings

PORT = 8765
SERVE_PORT = 8443
PROXY = f"http://127.0.0.1:{PORT}"
# The Mac App Store and standalone apps keep the CLI in the app and put it on PATH only when asked.
TAILSCALE_IN_APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
READ_TIMEOUT_S = 10
LABEL = "unreel.door"
LAUNCHD_SOCKETS = "Listeners"
FUNNEL_SOCKETS = "Funnel"
HTTPS_HOWTO = "turn on HTTPS Certificates at https://login.tailscale.com/admin/dns"
API_KEY = "x-api-key"
CLIENT_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
# macOS keeps a unix socket's path in sockaddr_un.sun_path, 104 bytes with its closing NUL.
LONGEST_SOCKET = 103
FREE, OURS = "free", "ours"


@dataclass(frozen=True)
class Tailnet:
    cli: str
    owner: str
    name: str

    @property
    def address(self) -> str:
        return f"https://{self.name}:{SERVE_PORT}/mcp"


def tailscale_cli() -> str | None:
    return shutil.which("tailscale") or (str(TAILSCALE_IN_APP) if TAILSCALE_IN_APP.exists() else None)


def tailnet() -> Tailnet:
    cli = tailscale_cli()
    if cli is None:
        raise SystemExit(
            f"the door needs Tailscale, and this Mac has none: no tailscale on PATH or at {TAILSCALE_IN_APP}. "
            "Install Tailscale and log in, or let the agent start unreel mcp over stdio"
        )
    status = _read(cli, "status", "--json")
    if status["BackendState"] != "Running":
        raise SystemExit(f"Tailscale is {status['BackendState']} on this Mac: log in and connect, then run it again")
    me = status["Self"]
    if me.get("Tags"):
        raise SystemExit("this Mac is a tagged device on its tailnet: no owner for the door to let in")
    if not me["DNSName"]:
        raise SystemExit(
            "this Mac has no ts.net name: turn on MagicDNS for its tailnet, so Tailscale Serve can reach it"
        )
    # The control plane grants the `https` capability once the tailnet has HTTPS on; without it Serve sets up nothing.
    if "https" not in (me.get("CapMap") or {}):
        raise SystemExit(f"this Mac's tailnet has HTTPS off, and Tailscale Serve needs it: {HTTPS_HOWTO}")
    return Tailnet(cli, status["User"][str(me["UserID"])]["LoginName"], me["DNSName"].removesuffix("."))


def tailscale_environment() -> dict[str, str]:
    """The app's binary answers as a CLI only with TERM or TAILSCALE_BE_CLI set. launchd sets neither, and without
    them it starts the GUI, says why it failed on stderr and exits 0 with nothing on stdout."""
    return {**os.environ, "TAILSCALE_BE_CLI": "1"}


def run_tailscale(cli: str, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        done = subprocess.run(
            [cli, *args],
            capture_output=True,
            text=True,
            timeout=READ_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            env=tailscale_environment(),
        )
    except subprocess.TimeoutExpired:
        raise SystemExit(f"tailscale {args[0]} did not answer in {READ_TIMEOUT_S} s") from None
    if done.returncode != 0:
        raise SystemExit(f"tailscale {args[0]} failed: {done.stderr.strip() or done.returncode}")
    return done


def _read(cli: str, *args: str) -> Any:
    done = run_tailscale(cli, *args)
    if not done.stdout.strip():
        raise SystemExit(f"tailscale {' '.join(args)} answered nothing, and said on stderr: {done.stderr.strip()!r}")
    return json.loads(done.stdout)


def route(cli: str) -> str:
    config = _read(cli, "serve", "status", "--json") or {}
    port = str(SERVE_PORT)
    web = {host: site for host, site in (config.get("Web") or {}).items() if host.endswith(f":{port}")}
    parts = {
        "TCP": (config.get("TCP") or {}).get(port),
        "Web": web,
        "Foreground": [name for name, fg in (config.get("Foreground") or {}).items() if port in fg.get("TCP", {})],
    }
    held = {part: holder for part, holder in parts.items() if holder}
    if not held:
        return FREE
    proxies = [{path: handler.get("Proxy") for path, handler in site["Handlers"].items()} for site in web.values()]
    # Only an HTTPS route has Serve set the login headers the Gate trusts; a TCP forward would pass a caller's own.
    if held.keys() == {"TCP", "Web"} and held["TCP"] == {"HTTPS": True} and proxies == [{"/": PROXY}]:
        return OURS
    return f"held by another route: {json.dumps(held)}"


def agent_file() -> Path:
    return launchd.file(LABEL)


def funnel_socket(settings: Settings) -> Path:
    """The door's socket for the Funnel node alone, a unix socket only the Mac owner's uid connects to."""
    return settings.tools / "run" / "door-funnel.sock"


def check_funnel_socket(settings: Settings) -> None:
    if len(path := str(funnel_socket(settings)).encode()) > LONGEST_SOCKET:
        raise SystemExit(
            f"the door's Funnel socket {funnel_socket(settings)} is {len(path)} bytes, and macOS takes "
            f"{LONGEST_SOCKET}: set a shorter tools folder"
        )


def log_file(settings: Settings) -> Path:
    return settings.tools / "door.log"


def agent_environment(cli: str) -> dict[str, str]:
    carried = {name: os.environ[name] for name in ["UNREEL_SETTINGS"] if name in os.environ}
    return {"PATH": f"{Path(cli).parent}:/usr/bin:/bin:/usr/sbin:/sbin", **carried}


def _agent(cli: str, settings: Settings, with_funnel: bool) -> bytes:
    """`ProgramArguments` names this install's Python itself: launchd hands its socket only to the process it starts."""
    sockets: dict[str, Any] = {
        LAUNCHD_SOCKETS: {"SockNodeName": "127.0.0.1", "SockServiceName": str(PORT), "SockFamily": "IPv4"}
    }
    if with_funnel:
        sockets[FUNNEL_SOCKETS] = {"SockPathName": str(funnel_socket(settings)), "SockPathMode": 0o600}
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [sys.executable, "-P", "-m", "unreel", "mcp", "--http", "--launchd"],
            "KeepAlive": False,
            "Sockets": sockets,
            "EnvironmentVariables": agent_environment(cli),
            "StandardErrorPath": str(log_file(settings)),
        }
    )


def _taken(held: str) -> SystemExit:
    return SystemExit(
        f"port {SERVE_PORT} of Tailscale Serve is {held}. unreel leaves it alone: free that port, then run it again"
    )


def ready() -> Tailnet:
    net = tailnet()
    if (held := route(net.cli)) not in (FREE, OURS):
        raise _taken(held)
    return net


def put_door_agent(cli: str, settings: Settings, with_funnel: bool) -> None:
    if with_funnel:
        funnel_socket(settings).parent.mkdir(parents=True, exist_ok=True)
        funnel_socket(settings).parent.chmod(0o700)
    launchd.put(LABEL, _agent(cli, settings, with_funnel))


def drop_funnel_socket(settings: Settings) -> None:
    """The door, while it is on, without its Funnel socket."""
    if not agent_file().exists():
        return
    cli = tailscale_cli()
    if cli is None:
        raise SystemExit("the door is on and this Mac has no Tailscale: `setup --no-tailscale` turns the door off")
    put_door_agent(cli, settings, with_funnel=False)


def open_door(net: Tailnet, settings: Settings, *, with_funnel: bool) -> None:
    put_door_agent(net.cli, settings, with_funnel)
    held = route(net.cli)
    if held not in (FREE, OURS):
        raise _taken(held)
    if held == FREE:
        run_tailscale(net.cli, "serve", "--bg", f"--https={SERVE_PORT}", PROXY)
    print(f"door: on at {net.address}")


def shut_door() -> None:
    launchd.remove(LABEL)
    cli = tailscale_cli()
    if cli is None:
        print("door: no Tailscale on this Mac, so no route to take off")
    elif (held := route(cli)) == OURS:
        run_tailscale(cli, "serve", f"--https={SERVE_PORT}", "--set-path=/", "off")
    elif held != FREE:
        print(f"door: port {SERVE_PORT} of Tailscale Serve is {held}, left as it is")
    print("door: off")


def state() -> str | dict[str, Any]:
    agent = launchd.state(LABEL, "`setup --tailscale` or `--no-tailscale`")
    if agent is None:
        return "off"
    file = agent_file()
    plist = plistlib.loads(file.read_bytes()) if file.exists() else None
    program = plist["ProgramArguments"][0] if plist else None
    try:
        net = tailnet()
        address, held = net.address, route(net.cli)
    except SystemExit as unread:
        address, held = None, f"unknown: {unread}"
    return {
        "address": address,
        "route": held,
        "funnel_socket": plist is not None and FUNNEL_SOCKETS in plist.get("Sockets", {}),
        "launch_agent": agent,
        "program": program,
        "program_found": program is not None and Path(program).exists(),
    }


def tokens_file() -> Path:
    return settings_module.file().with_name("door-tokens.json")


def _hashes() -> dict[str, str]:
    file = tokens_file()
    hashes: dict[str, str] = json.loads(file.read_text()) if file.exists() else {}
    return hashes


def clients() -> list[str]:
    return sorted(_hashes())


def _keep(hashes: dict[str, str]) -> None:
    file = tokens_file()
    if not hashes:
        file.unlink()
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_name(f"{file.name}.part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        json.dump(hashes, out, indent=1)
    part.replace(file)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def make_token(name: str) -> str:
    if not CLIENT_NAME.fullmatch(name):
        raise SystemExit(f"refused {name!r}: a client's name is 1 to 32 lowercase letters, digits and -")
    hashes = _hashes()
    if name in hashes:
        raise SystemExit(f"{name} has a token already: `unreel token {name} --cancel` first, then make a new one")
    token = secrets.token_urlsafe(32)
    _keep(hashes | {name: _digest(token)})
    return token


def cancel_token(name: str) -> None:
    hashes = _hashes()
    if name not in hashes:
        raise SystemExit(f"no token for {name}: `unreel status` lists the `cloud_clients` that have one")
    del hashes[name]
    _keep(hashes)


def client_of(token: str) -> str | None:
    digest = _digest(token)
    return next((name for name, kept in _hashes().items() if hmac.compare_digest(kept, digest)), None)
