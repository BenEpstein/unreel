import asyncio
import contextlib
import ctypes
import errno
import select
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import pytest
from fake_command import Command
from fake_funnel import short_tools
from fake_tailscale import ME, NAME, OWNER, STATUS, Fakes
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.types import Message, Scope

from unreel import cli, door, door_setup, mcp
from unreel.store import read_jsonl

FRIEND = "friend@example.com"
URL = f"https://{NAME}:8443/mcp"
CLOUD_URL = "https://unreel.example-tailnet.ts.net/mcp"
FUNNEL_SOCKET = "/unreel/run/door-funnel.sock"
TAILNET, FUNNEL = door.TAILNET_SOCKET, (FUNNEL_SOCKET, None)
LAPTOP, FRIENDS_PHONE, NOBODY, ODD = "100.64.0.2", "100.64.0.3", "100.64.0.9", "100.64.0.4"
WHOIS = {
    LAPTOP: {"Node": {"ComputedName": "laptop"}, "UserProfile": {"LoginName": OWNER}},
    FRIENDS_PHONE: {"Node": {"ComputedName": "friends-phone"}, "UserProfile": {"LoginName": FRIEND}},
    ODD: {"Node": {}},
}
# The names Tailscale Serve writes, from https://tailscale.com/s/serve-headers and its serve.go.
LOGIN, ADDRESS = "Tailscale-User-Login", "X-Forwarded-For"
THE_OWNER = {LOGIN: OWNER, ADDRESS: LAPTOP}
# The Funnel node sets only the caller's public address.
THE_CLOUD = {ADDRESS: "203.0.113.7"}


def fake_tailscale(folder: Path, status: Mapping[str, object]) -> Path:
    fakes = Fakes(folder)
    fakes.net(status, whois=WHOIS)
    return Path(fakes.cli)


@pytest.fixture
def audit_log(tmp_path, monkeypatch):
    settings = tmp_path / "settings.toml"
    settings.write_text(f'library = "{tmp_path / "library"}"\n')
    monkeypatch.setenv("UNREEL_SETTINGS", str(settings))
    return tmp_path / "library" / "audit.jsonl"


@pytest.fixture
def command(tmp_path, monkeypatch):
    folder = tmp_path / "command"
    folder.mkdir()
    monkeypatch.setattr(mcp, "COMMAND", (sys.executable, str(folder / "stub.py")))
    return Command(folder)


@pytest.fixture
def gate(tmp_path):
    cli = str(fake_tailscale(tmp_path / "tailscale", STATUS))
    return door.app(mcp.server, door_setup.Tailnet(cli, OWNER, NAME), FUNNEL_SOCKET)


Ask = Callable[[httpx2.AsyncClient], Awaitable[Any]]


def on_sockets(gate: Starlette) -> Callable[[Scope, Any, Any], Awaitable[None]]:
    """uvicorn names the door's socket a request came in on as the scope's `server`. Here a request to CLOUD_URL comes
    in on the Funnel socket, and any other on the tailnet's, whatever its Host header says."""

    async def app(scope: Scope, receive: Any, send: Any) -> None:
        server = FUNNEL if scope["server"][0] == CLOUD_URL.split("/")[2] else TAILNET
        await gate({**scope, "server": server}, receive, send)

    return app


async def through(gate: Starlette, headers: Mapping[str, str], ask: Ask) -> Any:
    to_app, app_reads = anyio.create_memory_object_stream[Message](1)
    app_says, from_app = anyio.create_memory_object_stream[Message](1)
    async with anyio.create_task_group() as running:
        lifespan: Scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
        running.start_soon(gate, lifespan, app_reads.receive, app_says.send)
        await to_app.send({"type": "lifespan.startup"})
        assert (await from_app.receive())["type"] == "lifespan.startup.complete"
        try:
            transport = httpx2.ASGITransport(app=on_sockets(gate))
            async with httpx2.AsyncClient(transport=transport, headers=headers) as http:
                return await ask(http)
        finally:
            await to_app.send({"type": "lifespan.shutdown"})
            assert (await from_app.receive())["type"] == "lifespan.shutdown.complete"


def call(gate: Starlette, headers: dict[str, str], tool: str, /, **arguments: object) -> CallToolResult:
    return _call(gate, headers, URL, tool, arguments)


def call_through_funnel(gate: Starlette, headers: dict[str, str], tool: str, /, **arguments: object) -> CallToolResult:
    return _call(gate, headers, CLOUD_URL, tool, arguments)


def _call(
    gate: Starlette, headers: dict[str, str], url: str, tool: str, arguments: dict[str, object]
) -> CallToolResult:
    async def ask(http: httpx2.AsyncClient) -> CallToolResult:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            return await client.call_tool(tool, arguments)

    result: CallToolResult = anyio.run(through, gate, headers, ask)
    return result


STATUS_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "status", "arguments": {}}}


def post(gate: Starlette, headers: Mapping[str, str], url: str = URL) -> httpx2.Response:
    answered: httpx2.Response = anyio.run(through, gate, headers, lambda http: http.post(url, json=STATUS_CALL))
    return answered


def door_lines(audit_log: Path) -> list[dict[str, object]]:
    return [
        {key: row[key] for key in ("device", "command", "outcome", "error")}
        for row in read_jsonl(audit_log)
        if row["via"] == "door"
    ]


def said(result: CallToolResult) -> tuple[bool, str]:
    [block] = result.content
    assert isinstance(block, TextContent)
    return bool(result.is_error), block.text


def test_the_owner_on_their_own_device_gets_in_and_a_read_carries_the_device(gate, command, audit_log):
    command.answer('{"state": "done"}\n')
    assert said(call(gate, THE_OWNER, "read", source="https://youtu.be/x")) == (False, '{"state": "done"}')
    assert command.calls() == [["--wait=50", "--device=laptop", "--", "https://youtu.be/x"]]
    assert door_lines(audit_log) == [{"device": "laptop", "command": "read", "outcome": "answered", "error": None}]


@pytest.mark.parametrize("cloud", [False, True])
def test_the_command_a_call_over_the_door_runs_is_told_the_device_and_the_call_it_runs_under(
    gate, command, audit_log, token, cloud
):
    (call_through_funnel if cloud else call)(gate, THE_CLOUD | {"x-api-key": token} if cloud else THE_OWNER, "status")
    device = "funnel:claude-ai" if cloud else "laptop"
    [line] = read_jsonl(audit_log)
    assert (line["via"], line["device"], line["command"]) == ("door", device, "status")
    [caller] = command.callers()
    assert caller is not None
    assert (caller["via"], caller["device"], caller["under"]) == ("door", device, line["call"])


@pytest.mark.parametrize(
    ("cloud", "arguments", "argv"),
    [
        (True, {"errors": True}, ["log", "--device=funnel:claude-ai", "--errors"]),
        (True, {"id": "talk"}, ["log", "--", "talk"]),
        (True, {"of": "audit"}, ["log", "--of=audit", "--device=funnel:claude-ai"]),
        (False, {"device": "phone"}, ["log", "--device=phone"]),
        (False, {"of": "funnel"}, ["log", "--of=funnel"]),
    ],
)
def test_a_cloud_client_reads_only_its_own_actions_and_a_device_on_the_tailnet_every_one(
    gate, command, token, cloud, arguments, argv
):
    calling = call_through_funnel if cloud else call
    calling(gate, THE_CLOUD | {"x-api-key": token} if cloud else THE_OWNER, "log", **arguments)
    assert command.calls() == [argv]


ONLY_ITS_OWN = "refused: funnel:claude-ai reads only its own actions"


@pytest.mark.parametrize(
    ("arguments", "refused"),
    [
        ({"device": "laptop"}, ONLY_ITS_OWN),
        ({"of": "library"}, f"{ONLY_ITS_OWN}, never the library log"),
    ],
)
def test_a_cloud_client_asking_for_another_devices_actions_or_another_log_is_refused(
    gate, command, token, arguments, refused
):
    assert said(call_through_funnel(gate, THE_CLOUD | {"x-api-key": token}, "log", **arguments)) == (True, refused)
    assert command.calls() == []


def test_no_token_reaches_the_audit_log_the_door_log_or_the_arguments_and_caller_of_the_command_the_door_runs(
    gate, command, audit_log, token, capfd, caplog
):
    mistyped = token[:-1]

    async def each(http: httpx2.AsyncClient) -> list[int]:
        keys = [THE_CLOUD | {"x-api-key": key} for key in (token, mistyped)]
        return [(await http.post(CLOUD_URL, json=STATUS_CALL, headers=headers)).status_code for headers in keys]

    assert anyio.run(through, gate, {}, each) == [200, 403]
    assert command.calls() == [["status"]]
    door_log = capfd.readouterr().err + caplog.text
    seen = [audit_log.read_text(), door_log, str(command.calls()), str(command.callers())]
    assert not [each for each in seen if mistyped in each]


SERVE_SETS = "not the one address Tailscale Serve sets"


@pytest.mark.parametrize(
    ("headers", "device", "why"),
    [
        (
            {ADDRESS: LAPTOP},
            None,
            "refused: no Tailscale-User-Login. The door is reached only through Tailscale Serve, by this Mac's owner",
        ),
        (
            {LOGIN: FRIEND, ADDRESS: FRIENDS_PHONE},
            None,
            f"refused: {FRIEND} is not this Mac's owner",
        ),
        ({LOGIN: OWNER}, None, f"refused: X-Forwarded-For is '', {SERVE_SETS}"),
        ({LOGIN: OWNER, ADDRESS: "--help"}, None, f"refused: X-Forwarded-For is '--help', {SERVE_SETS}"),
        ({LOGIN: OWNER, ADDRESS: NOBODY}, None, f"refused: Tailscale knows no device at {NOBODY}"),
    ],
)
def test_a_request_not_from_the_owner_through_serve_is_refused_403_and_logged(
    gate, command, audit_log, headers, device, why
):
    answered = post(gate, headers)
    assert (answered.status_code, answered.text) == (403, why)
    assert command.calls() == []
    assert door_lines(audit_log) == [{"device": device, "command": None, "outcome": "refused", "error": why}]


@pytest.fixture
def token(audit_log):
    return door_setup.make_token("claude-ai")


NO_KEY = "refused: no x-api-key. Through Funnel the door lets in only a client's token"
NO_CLIENT = "refused: the x-api-key is no client's token"


@pytest.mark.parametrize(
    ("headers", "why", "logged"),
    [
        (THE_CLOUD, NO_KEY, "refused: no x-api-key through Funnel from 203.0.113.7"),
        # The owner's own headers, forged: through Funnel the door never reads them.
        (
            {**THE_OWNER, "Tailscale-Funnel-Request": "?1"},
            NO_KEY,
            f"refused: no x-api-key through Funnel from {LAPTOP}",
        ),
        (
            THE_CLOUD | {"x-api-key": "guessed"},
            NO_CLIENT,
            "refused: an x-api-key of no client through Funnel from 203.0.113.7",
        ),
    ],
)
def test_a_call_through_funnel_without_a_clients_token_is_refused_403_and_logged(
    gate, command, audit_log, token, headers, why, logged
):
    answered = post(gate, headers, CLOUD_URL)
    assert (answered.status_code, answered.text) == (403, why)
    assert command.calls() == []
    assert door_lines(audit_log) == [{"device": None, "command": None, "outcome": "refused", "error": logged}]


def test_a_cancelled_token_is_refused_at_once_and_another_clients_still_gets_in(gate, command, audit_log, token):
    other = door_setup.make_token("cc-cloud")
    door_setup.cancel_token("claude-ai")

    async def each(http: httpx2.AsyncClient) -> list[int]:
        keys = [THE_CLOUD | {"x-api-key": key} for key in (token, other)]
        return [(await http.post(CLOUD_URL, json=STATUS_CALL, headers=headers)).status_code for headers in keys]

    assert anyio.run(through, gate, {}, each) == [403, 200]
    assert [line["device"] for line in door_lines(audit_log)] == [None, "funnel:cc-cloud"]


def test_each_refusal_through_funnel_is_logged_once_a_minute_and_counted_between_and_the_tailnets_each_time(
    gate, command, audit_log, token, monkeypatch
):
    now = [0.0]
    monkeypatch.setattr(door, "time", SimpleNamespace(monotonic=lambda: now[0]))
    guessed, no_login = THE_CLOUD | {"x-api-key": "guessed"}, {ADDRESS: LAPTOP}
    # Each caller sets its own address: the kind a refusal is counted under never holds one.
    elsewhere = {ADDRESS: "198.51.100.1"}
    asked = [
        (0, CLOUD_URL, THE_CLOUD),
        (1, CLOUD_URL, elsewhere),
        (2, CLOUD_URL, guessed),
        (3, CLOUD_URL, THE_CLOUD),
        (3, URL, no_login),
        (3, URL, no_login),
        (60, CLOUD_URL, THE_CLOUD),
        (61, CLOUD_URL, THE_CLOUD),
    ]

    async def each(http: httpx2.AsyncClient) -> list[int]:
        answered = []
        for at, url, headers in asked:
            now[0] = at
            answered.append((await http.post(url, json=STATUS_CALL, headers=headers)).status_code)
        return answered

    assert anyio.run(through, gate, {}, each) == [403] * len(asked)
    no_key = "refused: no x-api-key through Funnel from 203.0.113.7"
    no_login_said = (
        "refused: no Tailscale-User-Login. The door is reached only through Tailscale Serve, by this Mac's owner"
    )
    assert [line["error"] for line in door_lines(audit_log)] == [
        no_key,
        "refused: an x-api-key of no client through Funnel from 203.0.113.7",
        no_login_said,
        no_login_said,
        f"2 more through Funnel, not logged one by one: {NO_KEY}",
        no_key,
        f"1 more through Funnel, not logged one by one: {NO_KEY}",
    ]
    assert command.calls() == []


@pytest.mark.parametrize("cloud", [False, True])
def test_a_caller_with_its_most_mcp_calls_running_is_refused_429_until_one_ends(
    gate, command, audit_log, token, monkeypatch, cloud
):
    caller = THE_CLOUD | {"x-api-key": token} if cloud else THE_OWNER
    device = "funnel:claude-ai" if cloud else "laptop"
    url = CLOUD_URL if cloud else URL
    running, both, ended = 0, anyio.Event(), anyio.Event()

    async def held(*args: str, **kwargs: object) -> str:
        nonlocal running
        running += 1
        if running == 5:
            both.set()
        await ended.wait()
        return "{}"

    monkeypatch.setattr(mcp, "unreel", held)

    async def ask(http: httpx2.AsyncClient) -> tuple[list[int], tuple[int, str], int]:
        answered: list[int] = []

        async def one() -> None:
            answered.append((await http.post(url, json=STATUS_CALL)).status_code)

        async with anyio.create_task_group() as calls:
            for _ in range(5):
                calls.start_soon(one)
            try:
                with anyio.fail_after(30):
                    await both.wait()
                    third = await http.post(url, json=STATUS_CALL)
            finally:
                ended.set()
        after = await http.post(url, json=STATUS_CALL)
        return answered, (third.status_code, third.text), after.status_code

    refused = f"refused: 5 MCP calls of {device} are running. Send it again once one ends"
    assert anyio.run(through, gate, caller, ask) == ([200] * 5, (429, refused), 200)
    assert {"device": device, "command": None, "outcome": "refused", "error": refused} in door_lines(audit_log)


def test_the_owners_login_from_another_logins_device_is_refused_and_only_the_log_names_that_login(
    gate, command, audit_log
):
    answered = post(gate, {LOGIN: OWNER, ADDRESS: FRIENDS_PHONE})
    said = f"refused: the device at {FRIENDS_PHONE} is not one of this Mac owner's"
    assert (answered.status_code, answered.text) == (403, said)
    logged = f"refused: friends-phone at {FRIENDS_PHONE} is {FRIEND}'s, not this Mac owner's"
    assert door_lines(audit_log) == [
        {"device": "friends-phone", "command": None, "outcome": "refused", "error": logged}
    ]


@pytest.mark.parametrize(
    ("tool", "arguments", "detail"),
    [
        ("nothing", {}, "ToolError('Unknown tool: nothing')"),
        ("show", {}, "id: Field required"),
    ],
)
def test_a_call_the_sdk_refuses_over_the_door_is_logged(gate, command, audit_log, tool, arguments, detail):
    assert said(call(gate, THE_OWNER, tool, **arguments))[0]
    [line] = door_lines(audit_log)
    assert (line["device"], line["command"], line["outcome"]) == ("laptop", tool, "failed")
    assert detail in str(line["error"])


def test_a_tool_that_crashes_over_the_door_is_logged_with_its_cause(gate, command, audit_log, monkeypatch):
    async def crashes(*args, **kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(mcp, "unreel", crashes)
    assert said(call(gate, THE_OWNER, "status")) == (True, "Error executing tool status")
    assert door_lines(audit_log) == [
        {"device": "laptop", "command": "status", "outcome": "failed", "error": "ValueError('boom')"}
    ]


def test_an_answer_of_tailscale_of_an_unexpected_shape_is_a_500_and_logged(gate, command, audit_log):
    answered = post(gate, {LOGIN: OWNER, ADDRESS: ODD})
    said = "the door failed: KeyError('ComputedName')"
    assert (answered.status_code, answered.text) == (500, said)
    assert door_lines(audit_log) == [{"device": None, "command": None, "outcome": "failed", "error": said}]


@pytest.mark.parametrize("cloud", [False, True])
def test_settings_are_never_changed_over_the_door_by_a_device_or_a_cloud_client(gate, command, audit_log, token, cloud):
    refused = (
        "refused: settings change only on this Mac, never over the door. "
        "On the Mac: unreel settings set -- tools /tmp/x"
    )
    caller = THE_CLOUD | {"x-api-key": token} if cloud else THE_OWNER
    calling = call_through_funnel if cloud else call
    assert said(calling(gate, caller, "settings_set", name="tools", value="/tmp/x")) == (True, refused)
    assert command.calls() == []


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "other.example-tailnet.ts.net:8443"])
def test_a_host_other_than_the_macs_own_tailnet_name_is_refused_421(gate, command, audit_log, host):
    answered = post(gate, THE_OWNER, f"http://{host}/mcp")
    assert answered.status_code == 421
    assert command.calls() == []


@pytest.mark.parametrize(
    ("url", "host", "why"),
    [
        (CLOUD_URL, NAME, "refused: the host is not the Funnel node's name"),
        (CLOUD_URL, "unreel.example-tailnet.ts.net:8443", "refused: the host is not the Funnel node's name"),
        (URL, "unreel.example-tailnet.ts.net", "refused: the host 'unreel.example-tailnet.ts.net' is not this Mac's"),
    ],
)
def test_each_socket_takes_only_its_own_name_as_host(gate, command, audit_log, token, url, host, why):
    answered = post(gate, THE_OWNER | {"x-api-key": token, "Host": host}, url)
    assert answered.status_code == 421
    assert answered.text.startswith(why)
    assert command.calls() == []


def test_a_host_through_funnel_is_logged_but_never_shown_to_the_caller(gate, command, audit_log):
    answered = post(gate, THE_CLOUD | {"Host": "anything.example"}, CLOUD_URL)
    assert "anything" not in answered.text
    assert door_lines(audit_log) == [
        {
            "device": None,
            "command": None,
            "outcome": "refused",
            "error": "refused: the host 'anything.example' through Funnel from 203.0.113.7",
        }
    ]


def test_a_request_on_neither_of_the_doors_sockets_is_a_500_that_only_the_log_explains(gate, audit_log):
    async def elsewhere(scope: Scope, receive: Any, send: Any) -> None:
        await gate({**scope, "server": ("127.0.0.1", 9)}, receive, send)

    async def ask() -> httpx2.Response:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=elsewhere), headers=THE_OWNER) as http:
            return await http.post(URL, json=STATUS_CALL)

    answered = anyio.run(ask)
    assert (answered.status_code, answered.text) == (500, "the door failed")
    [line] = door_lines(audit_log)
    assert line["outcome"] == "failed" and "neither of the door's sockets" in str(line["error"])


def test_a_door_failure_says_why_on_the_tailnet_and_only_that_it_failed_through_funnel(gate, command, audit_log):
    door_setup.tokens_file().write_text("not json")
    through_funnel = post(gate, THE_CLOUD | {"x-api-key": "anything"}, CLOUD_URL)
    assert (through_funnel.status_code, through_funnel.text) == (500, "the door failed")
    [line] = door_lines(audit_log)
    assert str(line["error"]).startswith("the door failed: JSONDecodeError")


@pytest.mark.parametrize(("server", "said"), [(FUNNEL, "the door is down"), (TAILNET, "the door is down: why")])
def test_a_door_that_is_down_says_why_only_on_the_tailnet(server, said):
    down = door.Down(SystemExit("why"))

    async def ask() -> httpx2.Response:
        async def at(scope: Scope, receive: Any, send: Any) -> None:
            await down({**scope, "server": server}, receive, send)

        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=at)) as http:
            return await http.post(URL)

    answered = anyio.run(ask)
    assert (answered.status_code, answered.text) == (503, said)


def test_a_page_in_the_owners_browser_is_refused_by_its_origin(gate, command):
    answered = post(gate, THE_OWNER | {"Origin": "https://example.com"})
    assert (answered.status_code, answered.text) == (403, "Invalid Origin header")
    assert command.calls() == []


@pytest.mark.parametrize(
    ("status", "why"),
    [
        (STATUS | {"BackendState": "Stopped"}, "Tailscale is Stopped on this Mac: log in and connect"),
        (STATUS | {"Self": ME | {"Tags": ["tag:server"]}}, "this Mac is a tagged device on its tailnet"),
        (STATUS | {"Self": ME | {"DNSName": ""}}, "this Mac has no ts.net name: turn on MagicDNS"),
        (STATUS | {"Self": ME | {"CapMap": {}}}, "tailnet has HTTPS off, and Tailscale Serve needs it: turn on HTTPS"),
    ],
)
def test_a_tailscale_that_cannot_name_the_owner_refuses_the_door(tmp_path, monkeypatch, status, why):
    monkeypatch.setenv("PATH", str(fake_tailscale(tmp_path / "bin", status).parent))
    with pytest.raises(SystemExit, match=why):
        door_setup.tailnet()


def test_a_tailscale_only_in_its_app_is_found_there(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    in_app = fake_tailscale(tmp_path / "Tailscale.app", STATUS)
    monkeypatch.setattr(door_setup, "TAILSCALE_IN_APP", in_app)
    assert door_setup.tailnet() == door_setup.Tailnet(str(in_app), OWNER, NAME)


def test_a_tailscale_status_that_fails_refuses_the_door_with_its_words(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(fake_tailscale(tmp_path / "bin", {}).parent))
    with pytest.raises(SystemExit, match="tailscale status failed: failed to connect to local Tailscale service"):
        door_setup.tailnet()


def test_mcp_serves_over_stdio_and_mcp_http_through_the_door(monkeypatch):
    served = []
    monkeypatch.setattr(mcp.server, "run", lambda: served.append("stdio"))
    monkeypatch.setattr(door, "serve", lambda server, launchd: served.append(f"door, launchd {launchd}"))
    for argv in (["unreel", "mcp"], ["unreel", "mcp", "--http"], ["unreel", "mcp", "--http", "--launchd"]):
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()
    assert served == ["stdio", "door, launchd False", "door, launchd True"]


QUIET_DOOR = """
import anyio, httpx2
from unreel import mcp
app = mcp.server.streamable_http_app(stateless_http=True, json_response=True)
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
async def main():
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http:
            accept = {"accept": "application/json, text/event-stream"}
            print((await http.post("http://127.0.0.1:8443/mcp", json=LIST, headers=accept)).status_code)
anyio.run(main)
"""


def test_a_door_that_answers_a_request_and_ends_writes_nothing_to_its_log():
    # A fresh process, as launchd starts the door: pytest's own logging would hide what the SDK writes.
    done = subprocess.run([sys.executable, "-c", QUIET_DOOR], capture_output=True, text=True, check=True)
    assert (done.stdout, done.stderr) == ("200\n", "")


def test_the_by_hand_funnel_socket_takes_a_connection_before_the_door_serves():
    with short_tools() as settings:
        path = str(door_setup.funnel_socket(settings))
        with door.by_hand_funnel_socket(path), socket.socket(socket.AF_UNIX) as caller:
            caller.connect(path)


def test_a_mac_with_no_tailscale_refuses_mcp_http_and_says_why(tmp_path, monkeypatch):
    (tmp_path / "settings.toml").write_text(f'tools = "{tmp_path / "tools"}"\nlibrary = "{tmp_path / "library"}"\n')
    monkeypatch.setenv("UNREEL_SETTINGS", str(tmp_path / "settings.toml"))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(door_setup, "TAILSCALE_IN_APP", tmp_path / "Tailscale.app" / "Tailscale")
    monkeypatch.setattr(sys, "argv", ["unreel", "mcp", "--http"])
    with pytest.raises(SystemExit, match="the door needs Tailscale, and this Mac has none"):
        cli.main()
    assert not (tmp_path / "tools").exists()


def test_the_door_launchd_starts_answers_a_request_longer_than_its_idle_then_ends_once_idle():
    # The MCP app needs its lifespan, as this one does for its words.
    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[dict[str, str]]:
        yield {"said": "answered"}

    async def slow(request: Request) -> PlainTextResponse:
        await anyio.sleep(0.5)
        return PlainTextResponse(request.state.said)

    # launchd hands over a socket already listening, so a request can arrive before the server runs.
    listening = socket.create_server(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{listening.getsockname()[1]}/"
    got: list[tuple[str, bool]] = []

    def ask() -> None:
        answered = httpx2.get(url, timeout=10)
        got.append((answered.text, "date" in answered.headers))

    asker = threading.Thread(target=ask)
    began = time.monotonic()
    asker.start()
    a_connection_waits(listening)
    asyncio.run(
        asyncio.wait_for(door.on_demand(Starlette(routes=[Route("/", slow)], lifespan=lifespan), [listening], 0.3), 10)
    )
    asker.join()
    assert got == [("answered", True)]
    assert 0.5 + 0.3 <= time.monotonic() - began < 5


def a_connection_waits(listening: socket.socket) -> None:
    """The door's idle time counts from its start, so a door a test starts before its asker connects ends unasked when
    the asker's thread is slower than the idle. launchd starts the door for a connection that already waits, and a door
    started by hand never ends idle but in a test."""
    assert select.select([listening], [], [], 10)[0]


class Launchd:
    """libSystem as launchd answers the job it started: the file descriptors of each socket it holds by name."""

    def __init__(self, sockets: dict[str, socket.socket]) -> None:
        self.sockets = sockets
        self.given: list[Any] = []
        self.freed: list[int] = []

    def launch_activate_socket(self, name: bytes, fds: Any, count: Any) -> int:
        held = self.sockets.get(name.decode())
        if held is None:
            return errno.ESRCH
        given = (ctypes.c_int * 1)(held.detach())
        self.given.append(given)
        ctypes.pointer(fds._obj)[0] = ctypes.cast(given, ctypes.POINTER(ctypes.c_int))
        count._obj.value = 1
        return 0

    def free(self, fds: Any) -> None:
        self.freed.append(ctypes.addressof(fds.contents))


@pytest.mark.parametrize("with_funnel", [False, True])
def test_the_door_launchd_starts_takes_its_tailnet_socket_and_its_funnel_socket_while_it_has_one(
    monkeypatch, with_funnel
):
    held = {door_setup.LAUNCHD_SOCKETS: socket.socket()} | (
        {door_setup.FUNNEL_SOCKETS: socket.socket(socket.AF_UNIX)} if with_funnel else {}
    )
    libc = Launchd(held)
    monkeypatch.setattr(ctypes, "CDLL", lambda path: libc)
    found = door.launchd_sockets()
    families = [given.family for given in found]
    for given in found:
        given.close()
    assert families == [socket.AF_INET, socket.AF_UNIX][: len(held)]
    assert libc.freed == [ctypes.addressof(given) for given in libc.given]


def test_a_door_launchd_did_not_start_has_no_tailnet_socket_and_says_how_to_run_it(monkeypatch):
    monkeypatch.setattr(ctypes, "CDLL", lambda path: Launchd({}))
    with pytest.raises(
        SystemExit, match=f"launchd gave no socket {door_setup.LAUNCHD_SOCKETS}, errno 3: run unreel mcp"
    ):
        door.launchd_sockets()


def test_the_macs_tailnet_name_without_a_port_is_its_own_host(gate, command):
    command.answer("{}\n")
    answered = post(gate, THE_OWNER, f"https://{NAME}/mcp")
    assert (answered.status_code, len(command.calls())) == (200, 1)


@pytest.mark.parametrize(
    ("state", "settings", "why"),
    [
        ("Stopped", "", "Tailscale is Stopped on this Mac: log in and connect, then run it again"),
        ("Running", "max_waiting_per_device = 0\n", "max_waiting_per_device"),
    ],
)
def test_a_door_launchd_starts_that_cannot_reach_tailscale_answers_why_then_ends(
    tmp_path, monkeypatch, state, settings, why
):
    # An unaccepted connection would make launchd start the job again and again.
    listening = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(door, "launchd_sockets", lambda: [listening])
    monkeypatch.setattr(door, "TAILNET_SOCKET", listening.getsockname())
    monkeypatch.setattr(door, "IDLE_S", 0.3)
    monkeypatch.setenv("PATH", str(fake_tailscale(tmp_path / "bin", STATUS | {"BackendState": state}).parent))
    (tmp_path / "settings.toml").write_text(f'library = "{tmp_path / "library"}"\n' + settings)
    monkeypatch.setenv("UNREEL_SETTINGS", str(tmp_path / "settings.toml"))
    url = f"http://127.0.0.1:{listening.getsockname()[1]}/mcp"
    got: list[tuple[int, str]] = []

    def ask() -> None:
        answered = httpx2.post(url, timeout=10)
        got.append((answered.status_code, answered.text))

    asker = threading.Thread(target=ask)
    asker.start()
    a_connection_waits(listening)
    door.serve(mcp.server, launchd=True)
    asker.join()
    [(code, said)] = got
    assert code == 503 and said.startswith("the door is down: ") and why in said


def test_a_door_started_by_hand_takes_a_call_on_its_own_funnel_socket_as_through_funnel_then_removes_it(monkeypatch):
    monkeypatch.setattr(door, "TAILNET_SOCKET", ("127.0.0.1", 0))
    monkeypatch.setattr(door, "BY_HAND_IDLE_S", 0.3)
    bound, by_hand = threading.Event(), door.by_hand_funnel_socket

    def bind(path: str) -> socket.socket:
        listener = by_hand(path)
        bound.set()
        a_connection_waits(listener)
        return listener

    monkeypatch.setattr(door, "by_hand_funnel_socket", bind)
    got: list[tuple[int, str, int, int]] = []
    with short_tools() as settings:
        file = settings.tools.parent / "settings.toml"
        file.write_text(f'tools = "{settings.tools}"\nlibrary = "{settings.library}"\n')
        monkeypatch.setenv("UNREEL_SETTINGS", str(file))
        path = settings.tools / "run" / "door-funnel.sock"

        def ask() -> None:
            assert bound.wait(10)
            modes = stat.S_IMODE(path.stat().st_mode), stat.S_IMODE(path.parent.stat().st_mode)
            with httpx2.Client(transport=httpx2.HTTPTransport(uds=str(path)), timeout=10) as http:
                answered = http.post(CLOUD_URL.replace("https:", "http:"), headers=THE_CLOUD)
            got.append((answered.status_code, answered.text, *modes))

        asker = threading.Thread(target=ask)
        asker.start()
        door.serve(mcp.server, launchd=False)
        asker.join()
        assert not path.exists()
    assert got == [(403, "refused: no x-api-key. Through Funnel the door lets in only a client's token", 0o600, 0o700)]


def test_a_door_started_by_hand_clears_a_socket_a_door_stopped_by_a_signal_left_and_no_other():
    with short_tools() as settings:
        path = str(door_setup.funnel_socket(settings))
        with door.by_hand_funnel_socket(path):
            pass
        with door.by_hand_funnel_socket(path), pytest.raises(SystemExit, match="the door cannot listen on"):
            door.by_hand_funnel_socket(path)


def test_a_door_started_by_hand_while_its_funnel_socket_is_taken_says_so(tmp_path):
    taken = tmp_path / "run" / "door-funnel.sock"
    taken.parent.mkdir()
    taken.touch()
    with pytest.raises(SystemExit, match=r"the door cannot listen on .*door-funnel.sock: .*`unreel status` says"):
        door.by_hand_funnel_socket(str(taken))


def test_any_method_but_post_is_answered_405_allow_post(gate, audit_log):
    answered = anyio.run(through, gate, THE_OWNER, lambda http: http.delete(URL))
    assert (answered.status_code, answered.headers["allow"]) == (405, "POST")


def test_an_open_event_stream_is_answered_405_and_never_keeps_the_door_launchd_starts_from_ending(gate, audit_log):
    listening = socket.create_server(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{listening.getsockname()[1]}/mcp"
    got: list[tuple[int, str | None]] = []

    def listen() -> None:
        stream = THE_OWNER | {"Host": NAME, "Accept": "text/event-stream"}
        with httpx2.stream("GET", url, headers=stream, timeout=10) as answered:
            got.append((answered.status_code, answered.headers.get("allow")))
            answered.read()

    listener = threading.Thread(target=listen)
    listener.start()
    a_connection_waits(listening)
    asyncio.run(asyncio.wait_for(door.on_demand(gate, [listening], 0.3), 5))
    listener.join()
    assert got == [(405, "POST")]
