import asyncio
import contextlib
import ctypes
import errno
import ipaddress
import json
import socket
import subprocess
import time
from collections import Counter
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

import anyio
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.routing import Mount
from starlette.types import ASGIApp, Receive, Scope, Send

from . import door_setup, funnel
from . import settings as settings_module
from .audit import Action, Caller, Outcome
from .door_setup import (
    API_KEY,
    FUNNEL_SOCKETS,
    LAUNCHD_SOCKETS,
    PORT,
    READ_TIMEOUT_S,
    Tailnet,
    client_of,
    tailnet,
    tailscale_environment,
)
from .settings import MOST_CALLS_RUNNING

IDLE_S = 60
BY_HAND_IDLE_S = float("inf")
FUNNEL_REFUSALS_LOGGED_EVERY_S = 60
# Tailscale Serve sets these on every request it proxies, and drops a caller's own copies:
# https://tailscale.com/s/serve-headers. The Funnel node sets X-Forwarded-For alone, from tsnet's FunnelConn.Src.
LOGIN = "Tailscale-User-Login"
ADDRESS = "X-Forwarded-For"
CLOUD = "funnel:"
TAILNET_SOCKET = ("127.0.0.1", PORT)

Entry = Literal["tailnet", "funnel"]
DEVICE: ContextVar[str | None] = ContextVar("device", default=None)


class Shut(Exception):
    def __init__(self, said: str, device: str | None = None, logged: str | None = None, code: int = 403) -> None:
        super().__init__(said)
        self.device = device
        self.logged = logged or said
        self.code = code


class FunnelRefusals:
    def __init__(self) -> None:
        self.quiet_until: dict[tuple[str | None, str], float] = {}
        self.unlogged: Counter[tuple[str | None, str]] = Counter()

    def note(self, shut: Shut) -> None:
        kind, now = (shut.device, str(shut)), time.monotonic()
        if now < self.quiet_until.get(kind, float("-inf")):
            self.unlogged[kind] += 1
            return
        self.quiet_until[kind] = now + FUNNEL_REFUSALS_LOGGED_EVERY_S
        self.note_unlogged(kind)
        _note(shut.device, "refused", shut.logged)

    def note_unlogged(self, kind: tuple[str | None, str]) -> None:
        if count := self.unlogged.pop(kind, 0):
            device, said = kind
            _note(device, "refused", f"{count} more through Funnel, not logged one by one: {said}")

    def note_all_unlogged(self) -> None:
        for kind in list(self.unlogged):
            self.note_unlogged(kind)


def entry(scope: Scope, funnel_socket: str) -> Entry | None:
    """The socket a request came in on: uvicorn names a unix socket in `server` as its path and None."""
    server = scope.get("server")
    return "tailnet" if server == TAILNET_SOCKET else "funnel" if server == (funnel_socket, None) else None


def funnel_hosts(tailnet: Tailnet) -> tuple[str, str]:
    return funnel.name(tailnet), f"{funnel.name(tailnet)}:443"


class Gate:
    """The socket a request came in on, never a header, says whether it came from the tailnet or through Funnel."""

    def __init__(self, app: ASGIApp, tailnet: Tailnet, funnel_socket: str) -> None:
        self.app = app
        self.tailnet = tailnet
        self.funnel_socket = funnel_socket
        self.funnel_hosts = funnel_hosts(tailnet)
        self.running: Counter[str] = Counter()
        self.funnel_refusals = FunnelRefusals()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            self.funnel_refusals.note_all_unlogged()
            return
        if scope["method"] != "POST":
            # MCP Streamable HTTP lets a server answer 405 to the event stream (GET) and to ending a session (DELETE).
            refused = PlainTextResponse("the door takes POST only", status_code=405, headers={"Allow": "POST"})
            await refused(scope, receive, send)
            return
        headers = Headers(scope=scope)
        way = entry(scope, self.funnel_socket)
        with contextlib.ExitStack() as held:
            try:
                if way is None:
                    raise RuntimeError(f"a request on {scope.get('server')!r}, neither of the door's sockets")
                device = self.cloud(headers) if way == "funnel" else await self.device(headers)
                held.enter_context(self.one_more(device))
            except Shut as shut:
                if way == "funnel":
                    self.funnel_refusals.note(shut)
                else:
                    _note(shut.device, "refused", shut.logged)
                await PlainTextResponse(str(shut), status_code=shut.code)(scope, receive, send)
                return
            except Exception as error:
                said = f"the door failed: {error!r}"
                _note(None, "failed", said)
                shown = said if way == "tailnet" else "the door failed"
                await PlainTextResponse(shown, status_code=500)(scope, receive, send)
                return
            DEVICE.set(device)
            await self.app(scope, receive, send)

    @contextlib.contextmanager
    def one_more(self, device: str) -> Iterator[None]:
        if self.running[device] >= MOST_CALLS_RUNNING:
            raise Shut(
                f"refused: {MOST_CALLS_RUNNING} MCP calls of {device} are running. Send it again once one ends",
                device,
                code=429,
            )
        self.running[device] += 1
        try:
            yield
        finally:
            self.running[device] -= 1

    async def device(self, headers: Headers) -> str:
        host = headers.get("host", "")
        if host.rpartition(":")[0] != self.tailnet.name and host != self.tailnet.name:
            raise Shut(f"refused: the host {host!r} is not this Mac's tailnet name", code=421)
        login = headers.get(LOGIN)
        if login is None:
            raise Shut(f"refused: no {LOGIN}. The door is reached only through Tailscale Serve, by this Mac's owner")
        if login != self.tailnet.owner:
            raise Shut(f"refused: {login} is not this Mac's owner")
        address = headers.get(ADDRESS, "")
        try:
            ipaddress.ip_address(address)
        except ValueError:
            raise Shut(f"refused: {ADDRESS} is {address!r}, not the one address Tailscale Serve sets") from None
        with anyio.fail_after(READ_TIMEOUT_S):
            done = await anyio.run_process(
                [self.tailnet.cli, "whois", "--json", address],
                stdin=subprocess.DEVNULL,
                check=False,
                env=tailscale_environment(),
            )
        if done.returncode != 0:
            raise Shut(f"refused: Tailscale knows no device at {address}")
        found = json.loads(done.stdout)
        device: str = found["Node"]["ComputedName"]
        login = found["UserProfile"]["LoginName"]
        if login != self.tailnet.owner:
            said = f"refused: the device at {address} is not one of this Mac owner's"
            raise Shut(said, device, f"refused: {device} at {address} is {login}'s, not this Mac owner's")
        return device

    def cloud(self, headers: Headers) -> str:
        """A call through Funnel carries no login, so its client's token alone lets it in."""
        whence = f"through Funnel from {headers.get(ADDRESS)}"
        if (host := headers.get("host")) not in self.funnel_hosts:
            said = "refused: the host is not the Funnel node's name"
            raise Shut(said, logged=f"refused: the host {host!r} {whence}", code=421)
        token = headers.get(API_KEY)
        if token is None:
            raise Shut(
                f"refused: no {API_KEY}. Through Funnel the door lets in only a client's token",
                logged=f"refused: no {API_KEY} {whence}",
            )
        name = client_of(token)
        if name is None:
            raise Shut(
                f"refused: the {API_KEY} is no client's token", logged=f"refused: an {API_KEY} of no client {whence}"
            )
        return f"{CLOUD}{name}"


def _note(device: str | None, outcome: Outcome, error: str) -> None:
    Action(Caller("door", device)).end(outcome, error)


def app(server: MCPServer, tailnet: Tailnet, funnel_socket: str) -> Starlette:
    names = [tailnet.name, f"{tailnet.name}:*", *funnel_hosts(tailnet)]
    # Stateless, the SDK answers each request in a task started from it, so a tool sees the Gate's DEVICE.
    shielded = server.streamable_http_app(
        stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(allowed_hosts=names)
    )
    shielded.add_middleware(Gate, tailnet=tailnet, funnel_socket=funnel_socket)
    return shielded


class Down:
    """A door that cannot open says why on the tailnet, and only that it is down on any other socket."""

    def __init__(self, why: SystemExit) -> None:
        self.why = why

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        said = f"the door is down: {self.why}" if scope.get("server") == TAILNET_SOCKET else "the door is down"
        await PlainTextResponse(said, status_code=503)(scope, receive, send)


def serve(server: MCPServer, launchd: bool) -> None:
    if not launchd:
        funnel_socket = str(door_setup.funnel_socket(settings_module.load()))
        by_hand = app(server, tailnet(), funnel_socket)
        listeners = [socket.create_server(TAILNET_SOCKET), by_hand_funnel_socket(funnel_socket)]
        try:
            asyncio.run(on_demand(by_hand, listeners, BY_HAND_IDLE_S))
        finally:
            Path(funnel_socket).unlink()
        return
    sockets = launchd_sockets()
    try:
        gated: ASGIApp = app(server, tailnet(), str(door_setup.funnel_socket(settings_module.load())))
    except SystemExit as down:
        # launchd starts the job again while a connection waits unaccepted, so a door that cannot open still answers.
        gated = Starlette(routes=[Mount("/", Down(down))])
    asyncio.run(on_demand(gated, sockets, IDLE_S))


def by_hand_funnel_socket(path: str) -> socket.socket:
    """The socket launchd would hold for the Funnel node, made as launchd makes it: only this user connects."""
    folder = Path(path).parent
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    if Path(path).is_socket() and not _answers(path):
        # uvicorn ends a door stopped by a signal by that signal again, past any `finally` that would remove it.
        Path(path).unlink()
    listener = socket.socket(socket.AF_UNIX)
    try:
        listener.bind(path)
    except OSError as taken:
        raise SystemExit(f"the door cannot listen on {path}: {taken}. `unreel status` says if the door is on") from None
    Path(path).chmod(0o600)
    listener.listen()
    return listener


def _answers(path: str) -> bool:
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(path)
        except ConnectionRefusedError:
            return False
    return True


def launchd_sockets() -> list[socket.socket]:
    """The tailnet socket, and the Funnel socket while the Funnel node is on: launchd names no other."""
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    found = []
    for name in (LAUNCHD_SOCKETS, FUNNEL_SOCKETS):
        fds = ctypes.POINTER(ctypes.c_int)()
        count = ctypes.c_size_t()
        err = libc.launch_activate_socket(name.encode(), ctypes.byref(fds), ctypes.byref(count))
        # launchd answers ESRCH, not the ENOENT its man page names, for a name its plist lacks (macOS 26.7.3).
        if err == errno.ESRCH and name == FUNNEL_SOCKETS:
            continue
        if err:
            raise SystemExit(f"launchd gave no socket {name}, errno {err}: run unreel mcp --http without --launchd")
        found += [socket.socket(fileno=fds[i]) for i in range(count.value)]
        libc.free(fds)
    return found


class OnDemand(uvicorn.Server):
    """Ends once no HTTP request has run for `idle_s`; launchd keeps the socket and starts it again."""

    def __init__(self, app: ASGIApp, idle_s: float) -> None:
        super().__init__(
            uvicorn.Config(
                self.track, interface="asgi3", lifespan="on", log_level="warning", access_log=False, ws="none"
            )
        )
        self.gated = app
        self.idle_s = idle_s
        self.busy = 0
        self.last = time.monotonic()

    async def track(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The lifespan scope lasts the server's whole life, so it never counts as busy.
        if scope["type"] != "http":
            await self.gated(scope, receive, send)
            return
        self.busy += 1
        try:
            await self.gated(scope, receive, send)
        finally:
            self.busy -= 1
            self.last = time.monotonic()

    async def on_tick(self, counter: int) -> bool:
        idle = not self.busy and time.monotonic() - self.last > self.idle_s  # untestable: > and >= part at one instant
        return await super().on_tick(counter) or idle


async def on_demand(app: ASGIApp, sockets: list[socket.socket], idle_s: float) -> None:
    await OnDemand(app, idle_s).serve(sockets=sockets)
