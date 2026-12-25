import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_funnel import node, short_tools
from fake_home import Home
from fake_tailscale import NAME
from program import program

from unreel import cli, door_setup, funnel, launchd, machine, mcp
from unreel.model.guard import _start_time

PROBED = '{"format": {"format_name": "mov", "duration": "1.0"}, "streams": []}'
ENDINGS = {"done": f"print({PROBED!r})", "failed": "sys.exit(1)", "hangs": "time.sleep(300)"}


@pytest.fixture
def home(tmp_path):
    home = Home(tmp_path / "home")
    yield home
    for line in alive(home):
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(line.split()[0]), signal.SIGKILL)


def start(home: Home, ending: str) -> str:
    file, up = fake_step(home, ending)
    id = str(home.unreel(str(file), "--lang", "en", "--wait", "0")["id"])
    wait_until(home, up.exists, "the step never started its server")
    return id


def fake_step(home: Home, ending: str) -> tuple[Path, Path]:
    # The fake ffprobe starts a server of its own, as the Surya reader starts its llama-server.
    tool = home.settings.ffprobe
    tool.unlink()
    up = home.folder.parent / "server-up"
    server = f"import pathlib, time; pathlib.Path({str(up)!r}).touch(); time.sleep(300)"
    program(
        tool,
        "import os, subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {server!r}])\n"
        f"while not os.path.exists({str(up)!r}): time.sleep(0.05)\n"
        f"{ENDINGS[ending]}\n",
    )
    file = home.folder.parent / "talk.m4a"
    file.write_bytes(b"not read, the fake ffprobe answers")
    return file, up


def alive(home: Home) -> list[str]:
    # macOS hides the environment of its own binaries, such as /bin/sh, so a step is also known by its path.
    listed = subprocess.run(["/bin/ps", "-E", "-ww", "-x", "-o", "pid=,command="], capture_output=True, text=True)
    listed.check_returncode()
    return [line for line in listed.stdout.splitlines() if str(home.folder) in line]


def server_alive(home: Home) -> bool:
    return any("time.sleep(300)" in line for line in alive(home))


def wait_until(home: Home, done: Callable[[], bool], what: str) -> None:
    end = time.monotonic() + 30
    while not done():
        # The environment ps prints can hold tokens, so a failure shows the start of each line only.
        assert time.monotonic() < end, f"{what} after 30 s. Alive: {[line[:120] for line in alive(home)]}"
        time.sleep(0.02)


def off(home: Home) -> None:
    wait_until(home, lambda: not alive(home), "something of unreel is still alive")
    assert [*(home.settings.tools / "runs").iterdir()] == []
    assert [*home.settings.tools.glob(".child*")] == []


@pytest.mark.parametrize("ending", ["done", "failed"])
def test_nothing_of_unreel_is_alive_once_its_job_ends(home, ending):
    id = start(home, ending)
    off(home)
    assert home.unreel("show", id)["state"] == ending


def test_stop_leaves_nothing_alive(home):
    id = start(home, "hangs")
    home.unreel("stop")
    off(home)
    shown = home.unreel("show", id)
    assert (shown["state"], shown["error"]["reason"]) == ("failed", "stopped")


def test_the_step_of_a_killed_worker_lives_until_the_next_stop(home, monkeypatch):
    monkeypatch.setattr("unreel.machine.FOLDER", home.settings.tools)
    start(home, "hangs")
    [worker] = machine.alive_runs("job")
    os.kill(worker["pid"], signal.SIGKILL)
    wait_until(home, lambda: _start_time(worker["pid"]) is None, "the worker outlived SIGKILL")
    assert server_alive(home)
    home.unreel("stop")
    off(home)


def test_the_mcp_server_ends_with_its_client_and_ends_the_read_it_waits_on(home):
    file, up = fake_step(home, "hangs")
    server = subprocess.Popen(
        [sys.executable, "-m", "unreel", "mcp"], env=home.env(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL
    )
    assert server.stdin
    read = {"name": "read", "arguments": {"source": str(file), "lang": "en"}}
    meta = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    }
    server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": read | meta}).encode())
    server.stdin.write(b"\n")
    server.stdin.flush()
    wait_until(home, up.exists, "the step never started its server")
    reading = f"--wait={mcp.WAIT_S}"
    assert [line for line in alive(home) if reading in line]
    server.stdin.close()
    assert server.wait(timeout=10) == 0
    wait_until(home, lambda: not [line for line in alive(home) if reading in line], "the read outlived the server")
    home.unreel("stop")
    off(home)


def test_with_the_door_and_the_funnel_node_off_twice_nothing_is_loaded_or_kept_and_other_routes_stay(
    fakes, run_cli, monkeypatch
):
    monkeypatch.setattr(cli, "setup", lambda settings, turn, with_funnel, **_: [])
    monkeypatch.setattr(cli, "recheck", lambda settings: {})
    home_assistant = {"TCP": {"443": {"HTTPS": True}}, "Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "x"}}}}}
    home_assistant["AllowFunnel"] = {f"{NAME}:443": True}
    fakes.set_serve(home_assistant)
    with short_tools() as settings:
        node(settings)
        funnel.sign_in(settings, door_setup.tailnet())
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        funnel.turn_on(settings)
        assert set(fakes.loaded()) == {f"{fakes.domain()}/unreel.door", f"{fakes.domain()}/unreel.funnel"}
        for _ in range(2):
            run_cli(settings, "setup", "--no-tailscale")
        assert not funnel.state_folder(settings).exists()
        assert (door_setup.state(), funnel.state(settings)) == ("off", "off")
    assert fakes.loaded() == {}
    assert [*launchd.LAUNCH_AGENTS.iterdir()] == []
    assert fakes.serve() == home_assistant
