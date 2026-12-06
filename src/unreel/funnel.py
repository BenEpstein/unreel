"""The Funnel node: unreel's own tailnet node, the door's one entry from the internet, through Tailscale Funnel."""

import hashlib
import ipaddress
import os
import plistlib
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import door_setup, launchd
from .door_setup import Tailnet
from .settings import Settings

SOURCE = Path(__file__).with_name("funnel_go")
HOSTNAME = "unreel"
TAG = "tag:unreel"
LABEL = "unreel.funnel"
# Every Tailscale feature the node does not use stays out of its build: tailscale.com/feature/featuretags.
OMIT = (
    "advertiseexitnode",
    "advertiseroutes",
    "appconnectors",
    "c2n",
    "capture",
    "clientupdate",
    "debug",
    "drive",
    "identityfederation",
    "logtail",
    "netlog",
    "oauthkey",
    "outboundproxy",
    "portmapper",
    "posture",
    "relayserver",
    "ssh",
    "syspolicy",
    "taildrop",
    "useexitnode",
    "wakeonlan",
    "webbrowser",
    "webclient",
)
# tsnet keeps the node's keys and its TLS key under this name in its folder.
KEYS = "tailscaled.state"
SIGN_IN_LIMIT_S = 900
SIGN_OUT_LIMIT_S = 30
MEND = "`setup --tailscale --funnel` or `--no-funnel`"
POLICY_PAGE = "https://login.tailscale.com/admin/acls/file"
MACHINES_PAGE = "https://login.tailscale.com/admin/machines"


def program(settings: Settings) -> Path:
    return settings.tools / "bin" / "unreel-funnel"


def stamp(settings: Settings) -> Path:
    """The digest of the source the node was built from."""
    return program(settings).with_name("unreel-funnel.source")


def state_folder(settings: Settings) -> Path:
    return settings.tools / "funnel"


def log_file(settings: Settings) -> Path:
    return settings.tools / "funnel.log"


def files(settings: Settings) -> list[Path]:
    return [program(settings), stamp(settings), log_file(settings), state_folder(settings)]


def name(net: Tailnet) -> str:
    """The node's name: its hostname in this Mac's tailnet domain."""
    return f"{HOSTNAME}.{net.name.split('.', 1)[1]}"


def address(net: Tailnet) -> str:
    return f"https://{name(net)}/mcp"


def tags() -> str:
    return ",".join(f"ts_omit_{feature}" for feature in OMIT)


def source_digest() -> str:
    digest = hashlib.sha256(tags().encode())
    for file in sorted(file for file in SOURCE.iterdir() if not file.name.endswith("_test.go")):
        digest.update(file.name.encode() + b"\0" + file.read_bytes())
    return digest.hexdigest()


def is_built(settings: Settings) -> bool:
    built = stamp(settings)
    return program(settings).exists() and built.exists() and built.read_text() == source_digest()


def _private_folder(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)


def _node_environment() -> dict[str, str]:
    """No TS_* or TSNET_* of the caller's: TS_ALLOW_SELF_INGRESS, for one, would let another tagged node set Src."""
    return {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}


def _command(settings: Settings, mode: str) -> list[str]:
    return [str(program(settings)), mode, "-dir", str(state_folder(settings)), "-hostname", HOSTNAME, "-tag", TAG]


def policy(owner: str) -> list[str]:
    """What the tailnet policy needs for the node, merged into what it has: unreel never edits the policy. The test
    makes Tailscale refuse to save a policy that lets the node reach the owner's devices."""
    return [
        f'"tagOwners": {{"{TAG}": ["{owner}"]}}',
        f'"nodeAttrs": [{{"target": ["{TAG}"], "attr": ["funnel"]}}]',
        f'"tests": [{{"src": "{TAG}", "deny": ["{owner}:22", "{owner}:443", "{owner}:8443"]}}]',
        f'in "acls" and "grants", each "src": ["*"] made "src": ["autogroup:member"] and your own tags but {TAG}, '
        f"such as tag:server, so {TAG} reaches no device",
    ]


def sign_in(settings: Settings, net: Tailnet) -> None:
    """In the foreground, with the node's agent stopped: one node at a time on its keys. Tailscale prints its sign-in
    link when the node has none, or the tailnet signed it out."""
    if launchd.running(LABEL):
        print(f"funnel: the node runs, signed in as {name(net)}")
        return
    stop()
    _private_folder(state_folder(settings))
    print(f"funnel: the tailnet policy, at {POLICY_PAGE}, needs these merged into what it has:")
    for line in policy(net.owner):
        print(f"  {line}")
    print(
        f"funnel: save the policy with these lines first, then open the link the node {HOSTNAME} prints, "
        f"as {net.owner}: Tailscale refuses {TAG} until the policy has it"
    )
    try:
        done = subprocess.run(
            _command(settings, "login"),
            stdout=subprocess.PIPE,
            text=True,
            env=_node_environment(),
            stdin=subprocess.DEVNULL,
            timeout=SIGN_IN_LIMIT_S,
        )
    except subprocess.TimeoutExpired:
        raise SystemExit(f"funnel: no one opened the sign-in link in {SIGN_IN_LIMIT_S} s: run it again") from None
    if done.returncode != 0:
        raise SystemExit(
            f"funnel: the node did not sign in, or the tailnet does not let it serve, exit {done.returncode}: its "
            "words are above. The policy lines above go into the tailnet policy first"
        )
    if (said := done.stdout.strip()) != name(net):
        raise SystemExit(f"funnel: the node signed in as {said!r}, not {name(net)}")


def _agent(settings: Settings) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [
                *_command(settings, "serve"),
                "-door",
                str(door_setup.funnel_socket(settings)),
                "-tokens",
                str(door_setup.tokens_file()),
                "-from",
                settings.funnel_from,
            ],
            "RunAtLoad": True,
            # The node exits 0 when only a person can mend it (signed out, name taken, Funnel not allowed).
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": 60,
            # A new build changes the plist, so putting it again starts the new build.
            "EnvironmentVariables": _node_environment() | {"UNREEL_FUNNEL_SOURCE": source_digest()},
            "StandardOutPath": str(log_file(settings)),
            "StandardErrorPath": str(log_file(settings)),
        }
    )


def turn_on(settings: Settings) -> None:
    """Starts the node also when launchd has it loaded and stopped, as after a person mended what stopped it."""
    if not is_built(settings):
        raise SystemExit(f"{program(settings)} is not built from this unreel: run setup --tailscale --funnel")
    log = log_file(settings)
    os.close(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    log.chmod(0o600)
    launchd.put(LABEL, _agent(settings))
    launchd.start(LABEL)
    print(f"funnel: on, letting in {settings.funnel_from or 'no one'}")


def runs_here(settings: Settings) -> bool:
    agent = launchd.file(LABEL)
    return agent.exists() and plistlib.loads(agent.read_bytes())["ProgramArguments"][0] == str(program(settings))


def stop() -> None:
    launchd.remove(LABEL)


def sign_out(settings: Settings) -> None:
    """Signed out before its keys are deleted. The tailnet keeps the signed out device, and its name, until a person
    removes it: a node signed in while it is there is named unreel-1."""
    state = state_folder(settings)
    signed_in = (state / KEYS).exists()
    if signed_in:
        if not program(settings).exists():
            raise SystemExit(
                f"funnel: {state} holds a signed in node and {program(settings)} is gone, so it cannot sign out: "
                "run setup --tailscale --funnel, then --no-funnel"
            )
        why = f"funnel: the node did not sign out, so its keys stay in {state}"
        try:
            done = subprocess.run(
                _command(settings, "logout"),
                capture_output=True,
                text=True,
                env=_node_environment(),
                stdin=subprocess.DEVNULL,
                timeout=SIGN_OUT_LIMIT_S,
            )
        except subprocess.TimeoutExpired:
            raise SystemExit(f"{why}: Tailscale did not answer in {SIGN_OUT_LIMIT_S} s") from None
        if done.returncode != 0:
            raise SystemExit(f"{why}: {done.stderr.strip()}")
    if state.exists():
        shutil.rmtree(state)
    print("funnel: off")
    if signed_in:
        print(
            f"funnel: Tailscale keeps a signed out device, and its name: if {MACHINES_PAGE} lists {HOSTNAME} "
            f"or {HOSTNAME}-<n>, remove it"
        )


def turn_off(settings: Settings, *, with_door: bool) -> None:
    """Signing out needs Tailscale's servers, so it comes last: the node and the door are off, or without the Funnel
    socket, before."""
    stop()
    if with_door:
        door_setup.shut_door()
    else:
        door_setup.drop_funnel_socket(settings)
    sign_out(settings)


def _open_to_all(networks: str) -> bool:
    return any(ipaddress.ip_network(network).prefixlen == 0 for network in networks.split())


def state(settings: Settings) -> str | dict[str, Any]:
    agent = launchd.state(LABEL, MEND)
    if agent is None:
        return "off"
    file = launchd.file(LABEL)
    arguments = plistlib.loads(file.read_bytes())["ProgramArguments"] if file.exists() else None
    from_ = arguments[arguments.index("-from") + 1] if arguments else None
    try:
        at = address(door_setup.tailnet())
    except SystemExit as unread:
        at = f"unknown: {unread}"
    return {
        "address": at,
        "launch_agent": agent,
        "running": launchd.running(LABEL),
        "from": from_,
        "open_to_all": from_ is not None and _open_to_all(from_),
        "built": is_built(settings),
    }
