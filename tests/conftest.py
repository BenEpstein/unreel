import argparse
import json
import os
import random
import signal
import sys
import time
import zlib
from functools import partial
from itertools import groupby
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from fake_home import Home
from fake_tailscale import Fakes, real_tools_in_reach
from local_server import LocalServer
from program import SHARED

import breaks
from unreel import cli, setup
from unreel.fetch import info
from unreel.model.guard import Job, Result
from unreel.settings import Settings
from unreel.store import Failure, Record

SLEEP = time.sleep
AT_0112 = time.mktime((2026, 11, 25, 1, 12, 0, 0, 0, -1))


def part(said: str) -> tuple[int, int]:
    n, _, of = said.partition("/")
    if not (n.isdigit() and of.isdigit() and 1 <= int(n) <= int(of)):
        raise argparse.ArgumentTypeError(f"want a part of the tests such as 2/5, not {said}")
    return int(n), int(of)


def pytest_addoption(parser):
    parser.addoption("--order-seed", type=int, default=random.randrange(10**6), help="the seed of the test order")
    parser.addoption("--part", type=part, help="2/5 runs the second of 5 parts of the tests, as a GitHub runner does")


LOOPBACK = (None, "127.0.0.1", "::1", "localhost")
reached: list[str] = []


def no_internet(event: str, args: tuple[object, ...]) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event in ("socket.connect", "socket.sendto") and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in LOOPBACK:
        reached.append(f"{event} {host}")
        raise AssertionError(f"a test reached the network at {host}: serve it on 127.0.0.1")


def pytest_configure(config):
    sys.addaudithook(no_internet)
    if hasattr(config, "workerinput"):
        config.option.order_seed = config.workerinput["order_seed"]
    breaks.watch(config)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    # xdist parses each worker's options again, so its own random default would give each worker another order.
    node.workerinput["order_seed"] = node.config.getoption("order_seed")


def pytest_collection_modifyitems(config, items):
    if split := config.getoption("part"):
        n, of = split
        # A file's tests go round the parts by name, from a part its name picks: each part gets its share of a slow
        # file, every test is in one part, and a new test moves none of another file.
        items.sort(key=lambda item: item.nodeid)
        mine = []
        for file, tests in groupby(items, key=lambda item: item.nodeid.partition("::")[0]):
            first = zlib.crc32(file.encode())
            mine += [test for at, test in enumerate(tests) if (first + at) % of == n - 1]
        config.hook.pytest_deselected(items=[test for test in items if test not in mine])
        items[:] = mine
    random.Random(config.getoption("order_seed")).shuffle(items)


def pytest_terminal_summary(terminalreporter, config):
    seed = config.getoption("order_seed")
    workers = f"-n {config.option.numprocesses} " if getattr(config.option, "numprocesses", None) else ""
    split = config.getoption("part")
    part = f" --part {split[0]}/{split[1]}" if split else ""
    terminalreporter.write_line(
        f"test order seed: {seed}, run this order again with {workers}--order-seed {seed}{part}"
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    reached.clear()
    result = yield
    assert time.sleep is SLEEP, "patch the waiting module's own sleep, such as job.sleep: subprocess polls time.sleep"
    assert not (real := real_tools_in_reach()), f"{real} in reach: keep the `fakes` folder first on PATH"
    assert not (seen := reached[:]), (
        f"{seen}: a test reached the network, its error caught or not: serve it on 127.0.0.1"
    )
    return result


@pytest.fixture(autouse=True)
def the_process_of_pytest_keeps_its_priority_and_signals(monkeypatch):
    """A job's worker lowers its own priority and takes SIGTERM, and a test that runs it runs inside pytest."""
    monkeypatch.setattr(os, "setpriority", lambda which, who, priority: None)
    monkeypatch.setattr(signal, "signal", lambda signalnum, handler: signal.getsignal(signalnum))


@pytest.fixture(autouse=True)
def machine_folder(tmp_path_factory, monkeypatch):
    monkeypatch.setattr("unreel.machine.FOLDER", tmp_path_factory.mktemp("machine"))
    monkeypatch.setattr("unreel.settings.DEFAULT_FILE", tmp_path_factory.mktemp("config") / "settings.toml")
    monkeypatch.setattr("check.FOLDER", tmp_path_factory.mktemp("check"))
    monkeypatch.setattr("real_runs.FOLDER", tmp_path_factory.mktemp("model"))
    monkeypatch.setattr("real_runs.MAC_WAIT_S", 0)
    monkeypatch.setattr("benchmark.not_quiet", lambda settings: None)
    monkeypatch.setattr("unreel.launchd.LAUNCH_AGENTS", tmp_path_factory.mktemp("LaunchAgents"))
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture(autouse=True)
def no_internet_and_no_go_but_the_fake(monkeypatch):
    """A test, also under a break, never downloads from the internet or runs a real Go: Go's module cache is a
    gigabyte, read only, that no cleanup of pytest's can remove."""
    download, go = setup._download, setup._go

    def local_download(model: setup.Download) -> None:
        url = urlparse(model.url)
        if url.scheme != "file" and url.hostname not in ("127.0.0.1", "localhost"):
            raise AssertionError(f"a test reached the internet for {model.url}: stub setup._download")
        download(model)

    def only_the_fake_go(folder: Path) -> Path:
        found = go(folder)
        if found.exists() and not found.resolve().is_relative_to(SHARED.resolve()):
            raise AssertionError(f"a test reached a real Go at {found}: a test's Go is fake_funnel.go")
        return found

    monkeypatch.setattr(setup, "_download", local_download)
    monkeypatch.setattr(setup, "_go", only_the_fake_go)


@pytest.fixture(autouse=True)
def fakes(tmp_path_factory, monkeypatch):
    """Each test runs on a fake launchd with no door and a fake tailnet, never the Mac's own."""
    fakes = Fakes(tmp_path_factory.mktemp("fakes") / "bin")
    # A test that removes the fake tailscale must find none, not the Mac's own further down PATH.
    kept = [folder for folder in os.environ["PATH"].split(":") if not (Path(folder) / "tailscale").exists()]
    monkeypatch.setenv("PATH", ":".join([str(fakes.folder), *kept]))
    monkeypatch.setattr("unreel.door_setup.TAILSCALE_IN_APP", fakes.folder / "no-app")
    # launchd starts the door with no TERM, and without one Tailscale's app binary is no CLI.
    monkeypatch.delenv("TERM", raising=False)
    return fakes


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    def run(settings, *args, main=cli.main):
        file = tmp_path / "settings.toml"
        file.write_text(f'library = "{settings.library}"\ntools = "{settings.tools}"\n')
        monkeypatch.setenv("UNREEL_SETTINGS", str(file))
        monkeypatch.setattr(sys, "argv", ["unreel", *args])
        return main()

    return run


@pytest.fixture
def home(tmp_path):
    home = Home(tmp_path / "home")
    yield home
    home.unreel("stop")


@pytest.fixture
def events():
    def logged(record, name):
        rows = [json.loads(line) for line in record.events.record_file.read_text().splitlines()]
        return [row for row in rows if row["event"] == name]

    return logged


@pytest.fixture
def job(tmp_path):
    record = Record(Settings(library=tmp_path / "library"), "abc")
    record.folder.mkdir(parents=True)
    record.scratch.mkdir(parents=True)
    return Job(record, time.monotonic() + 60, -1)


@pytest.fixture
def downloader(tmp_path, monkeypatch):
    clock = [AT_0112]
    asked = []
    answers: dict[str, Result] = {}

    def run(self, cmd, log, **_):
        asked.append(cmd[-1])
        return answers.get(cmd[-1], Result(0, "{}", "", 0))

    def ask(n, link, **changed):
        record = Record(Settings(library=tmp_path / "library", **changed), f"job{n}")
        record.folder.mkdir(parents=True)
        record.scratch.mkdir(parents=True)
        return info(Job(record, time.monotonic() + 60, -1), link, record.scratch)

    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: clock.__setitem__(0, clock[0] + max(seconds, 0)))
    return SimpleNamespace(clock=clock, asked=asked, answers=answers, ask=ask, began=AT_0112)


@pytest.fixture
def net(tmp_path, monkeypatch):
    """yt-dlp's process runs on the network of tests/net, and the names it tried and was refused are read back."""
    tried = tmp_path / "tried"
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent / "net"))
    monkeypatch.setenv("TRIED", str(tried))
    return SimpleNamespace(
        tried=lambda: tried.read_text().split() if tried.exists() else [],
        loaded=lambda: tried.with_name("tried.on").exists(),
    )


@pytest.fixture
def loopback(tmp_path, net):
    from http.server import BaseHTTPRequestHandler
    from threading import Thread

    pages: dict[str, tuple[int, dict[str, str], bytes]] = {}
    asked: list[str] = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            if self.path not in pages:
                self.send_error(404)
                return
            status, headers, body = pages[self.path]
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = LocalServer(("127.0.0.1", 0), Server)
    Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    lock = os.open(tmp_path / "lock", os.O_CREAT | os.O_WRONLY)
    record = Record(Settings(library=tmp_path / "library"), "abc")
    record.folder.mkdir(parents=True)
    record.scratch.mkdir(parents=True)
    yield SimpleNamespace(
        base=f"http://site.test:{server.server_port}",
        pages=pages,
        asked=asked,
        job=Job(record, time.monotonic() + 60, lock),
        scratch=record.scratch,
    )
    server.shutdown()
    os.close(lock)


@pytest.fixture
def page(loopback, net, monkeypatch):
    paced = []
    read_links = []
    run = Job.run

    def recorded(self, cmd, log, **kwargs):
        read_links.append(cmd[-1])
        return run(self, cmd, log, **kwargs)

    monkeypatch.setattr(Job, "sleep", lambda self, seconds: paced.append((seconds, net.tried())))
    monkeypatch.setattr(Job, "run", recorded)

    def read(status, headers, body):
        loopback.pages["/post"] = (status, {"Content-Type": "text/html", **headers}, body.encode())
        with pytest.raises(Failure) as caught:
            info(loopback.job, f"{loopback.base}/post", loopback.scratch)
        assert net.loaded(), "the test net did not load in yt-dlp's process"
        return SimpleNamespace(failure=caught.value, tried=net.tried(), paced=paced, read_links=read_links)

    return read


@pytest.fixture
def hold(request):
    """Holds a record's lock to the test's end, as the worker of a fake `_start_worker` would while it lives."""
    return lambda lock: request.addfinalizer(partial(os.close, os.dup(lock)))
