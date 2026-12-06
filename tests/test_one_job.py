import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from unreel import cli, job, machine, stats
from unreel import settings as settings_module
from unreel.model import pins
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import Record, is_locked, read_jsonl, try_lock, write_json

SOURCE = {"kind": "file", "ref": "/talks/one.m4a"}
THIS_BOOT = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()


@pytest.fixture
def worker(monkeypatch):
    def run(settings, stages):
        record = Record(settings, "abc")
        record.folder.mkdir(parents=True)
        record.update(state="running", stage="queued", progress=None, attempts=1, source=SOURCE)
        monkeypatch.setattr(job, "_pipeline", lambda *_: stages(record))
        job.work(settings, "abc")

    return run


def library(tmp_path, name):
    return Settings(library=tmp_path / name, tools=tmp_path / f"{name}-tools")


def test_a_job_waits_while_the_machine_runs_another(tmp_path, monkeypatch, worker):
    another = try_lock(machine.turn_file())
    assert another is not None
    order = []

    def wait(seconds):
        order.append("waited")
        os.close(another)

    monkeypatch.setattr(job, "sleep", wait)
    worker(library(tmp_path, "mine"), lambda record: order.append("ran"))
    assert order == ["waited", "ran"]


def test_a_waiting_job_survives_a_stale_child_that_names_a_root_process(tmp_path, monkeypatch, worker):
    ahead = try_lock(machine.turn_file())
    assert ahead is not None
    launchd = 1
    stale = {"boot": THIS_BOOT, "worker": launchd, "worker_started": 0, "pid": launchd, "started": 0, "members": []}
    write_json(machine.child_file(), stale)
    signalled = []
    monkeypatch.setattr(os, "killpg", lambda *call: signalled.append(call))
    monkeypatch.setattr(job, "sleep", lambda _: os.close(ahead))
    ran = []
    mine = library(tmp_path, "mine")
    worker(mine, lambda record: ran.append(record.id))
    assert ran == ["abc"]
    assert signalled == []
    assert not machine.child_file().exists()
    [guard] = [row for row in read_jsonl(Record(mine, "abc").events.record_file) if row["event"] == "guard"]
    assert (guard["rule"], guard["pid"]) == ("stale_child", launchd)


def test_status_names_the_job_another_library_runs_and_reads_its_heartbeat(tmp_path, worker):
    mine, theirs = library(tmp_path, "mine"), library(tmp_path, "theirs")
    seen = []

    def stages(record):
        record.events.heartbeat(pid=os.getpid())
        seen.append(cli.status(mine))

    worker(theirs, stages)
    shown = seen[0]["job"]
    assert seen[0]["worker"] == "running"
    assert shown.pop("since")
    assert shown == {
        "library": str(theirs.library),
        "id": "abc",
        "stage": "queued",
        "progress": None,
        "source": SOURCE,
        "checkout": str(Path(__file__).resolve().parents[1]),
        "pid": os.getpid(),
    }
    assert seen[0]["last_heartbeat"]["age_s"] == 0
    after = cli.status(mine)
    assert (after["worker"], after["job"], after["last_heartbeat"]) == ("idle", None, None)


def test_the_first_command_on_a_machine_makes_the_folder_of_the_turn(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(machine, "FOLDER", tmp_path / "not" / "there" / "yet")
    file = tmp_path / "settings.toml"
    file.write_text(f'library = "{tmp_path / "library"}"\n')
    monkeypatch.setenv("UNREEL_SETTINGS", str(file))
    monkeypatch.setattr(sys, "argv", ["unreel", "status"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["worker"] == "idle"


WORKER = """
import sys
from pathlib import Path
from typing import Any
from unreel import job, machine, settings
from unreel.settings import Settings
machine.FOLDER, settings.DEFAULT_FILE, root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
job._pipeline = lambda running, source: running.sleep(3600)
job.work(Settings(library=root, tools=root / "tools"), sys.argv[4])
"""


@pytest.fixture
def worker_process():
    started = []

    def start(settings, id, script=WORKER, nicer_by=0):
        record = Record(settings, id)
        record.folder.mkdir(parents=True)
        record.update(state="running", stage="queued", progress=None, attempts=1, source=SOURCE)
        folder, config = machine.FOLDER, settings_module.DEFAULT_FILE
        args = ["/usr/bin/nice", "-n", str(nicer_by), sys.executable, "-c", script]
        args += [str(folder), str(config), str(settings.library), id]
        started.append(subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.wait()


LOW_WORKER = """
import os, sys
from pathlib import Path
from typing import Any
from unreel import job, machine, settings
from unreel.settings import Settings
machine.FOLDER, settings.DEFAULT_FILE, root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
started = os.getpriority(os.PRIO_PROCESS, 0)
job._pipeline = lambda running, source: print(started, os.getpriority(os.PRIO_PROCESS, 0))
job.work(Settings(library=root, tools=root / "tools"), sys.argv[4])
"""


@pytest.mark.parametrize("nicer_by", [0, 20])
def test_a_worker_runs_its_job_at_niceness_10_or_lower_whatever_it_started_at(tmp_path, worker_process, nicer_by):
    process = worker_process(library(tmp_path, "mine"), "abc", LOW_WORKER, nicer_by)
    out, err = process.communicate(timeout=60)
    assert process.returncode == 0, err
    started, worked = map(int, out.split())
    assert worked == max(started, 10)


def ended_by_stop(run_cli, capsys, settings):
    assert run_cli(settings, "stop") == 0
    return json.loads(capsys.readouterr().out)["ended"]


def until(seen):
    deadline = time.monotonic() + 30
    while not seen():
        assert time.monotonic() < deadline, "the worker processes never reached their places"
        time.sleep(0.05)


def test_stop_ends_this_librarys_running_and_waiting_jobs_and_the_next_job_runs(
    tmp_path, run_cli, capsys, worker, worker_process
):
    mine, theirs = library(tmp_path, "mine"), library(tmp_path, "theirs")
    running, waiting = worker_process(mine, "running"), worker_process(mine, "waiting")
    until(lambda: {run["kind"] for run in machine.alive_runs("job", "waiting")} == {"job", "waiting"})
    other = worker_process(theirs, "theirs")
    until(lambda: len(machine.alive_runs("waiting")) == 2)
    ended = ended_by_stop(run_cli, capsys, mine)
    assert sorted(run["id"] for run in ended) == ["running", "waiting"]
    until(lambda: [run["id"] for run in machine.alive_runs("job")] == ["theirs"])
    assert ended_by_stop(run_cli, capsys, theirs) == [{"kind": "job", "library": str(theirs.library), "id": "theirs"}]
    assert other.wait(timeout=10) == 0, other.stderr.read()
    for process in (running, waiting):
        assert process.wait(timeout=10) == 0, process.stderr.read()
    for id in ("running", "waiting"):
        status = Record(mine, id).status()
        assert status is not None
        assert (status["state"], status["error"]["reason"]) == ("failed", "stopped")
    assert machine.alive_runs("job", "waiting") == []
    ran = []
    worker(mine, lambda record: ran.append(record.id))
    assert ran == ["abc"]


ANNOUNCER = """
import sys, time
from pathlib import Path
from typing import Any
from unreel import machine
machine.FOLDER = Path(sys.argv[1])
with machine.announce(sys.argv[2], Path(sys.argv[3])):
    print("announced", flush=True)
    time.sleep(3600)
"""

SLOW_TO_END = (
    """
import signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: (time.sleep(1), sys.exit(0)))
"""
    + ANNOUNCER
)


@pytest.fixture
def announcer():
    started = []

    def start(kind, library, script=ANNOUNCER):
        args = [sys.executable, "-c", script, str(machine.FOLDER), kind, str(library)]
        process = subprocess.Popen(args, stdout=subprocess.PIPE, text=True)
        started.append(process)
        assert process.stdout is not None
        assert process.stdout.readline() == "announced\n"
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()


def test_only_the_live_librarys_stop_ends_the_benchmark_every_library_shares(
    tmp_path, monkeypatch, run_cli, capsys, announcer
):
    real = live_library(tmp_path, monkeypatch)
    scratch = replace(library(tmp_path, "scratch"), tools=real.tools)
    running = announcer("benchmark", real.benchmark / "library")
    assert ended_by_stop(run_cli, capsys, scratch) == []
    assert running.poll() is None
    assert ended_by_stop(run_cli, capsys, real) == [
        {"kind": "benchmark", "library": str(real.benchmark / "library"), "id": None}
    ]
    assert running.wait(timeout=10) == -signal.SIGTERM


def test_a_run_that_stops_its_own_library_never_signals_itself(tmp_path, monkeypatch, run_cli, capsys):
    real = live_library(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("stop signalled its own process"))
    with machine.announce("benchmark", real.benchmark / "library"):
        assert ended_by_stop(run_cli, capsys, real) == []


def test_stop_signals_a_run_once_however_long_it_takes_to_end(tmp_path, monkeypatch, run_cli, capsys, announcer):
    mine = library(tmp_path, "mine")
    slow = announcer("job", mine.library, SLOW_TO_END)
    signalled = []
    kill = os.kill

    def noted(pid, sig):
        signalled.append((pid, sig))
        kill(pid, sig)

    monkeypatch.setattr(os, "kill", noted)
    assert ended_by_stop(run_cli, capsys, mine) == [{"kind": "job", "library": str(mine.library), "id": None}]
    assert slow.wait(timeout=10) == 0
    assert signalled == [(slow.pid, signal.SIGTERM)]


def locked_record(settings, id, status=True):
    record = Record(settings, id)
    record.folder.mkdir(parents=True)
    if status:
        record.update(state="running", stage="queued", progress=None, attempts=1, source=SOURCE)
    lock = try_lock(record.lock_file)
    assert lock is not None
    return lock


def test_stop_waits_for_a_worker_that_has_not_announced_itself_yet(tmp_path, monkeypatch, run_cli, capsys):
    settings = library(tmp_path, "mine")
    worker, request = locked_record(settings, "abc"), locked_record(settings, "starting", status=False)
    paused = []

    def worker_ends(seconds):
        paused.append(seconds)
        os.close(worker)

    monkeypatch.setattr(job, "sleep", worker_ends)
    assert ended_by_stop(run_cli, capsys, settings) == []
    assert len(paused) == 1
    os.close(request)


def test_stop_names_the_records_still_locked_when_it_gives_up(tmp_path, monkeypatch, run_cli):
    settings = library(tmp_path, "mine")
    lock = locked_record(settings, "abc")
    monkeypatch.setattr(job, "STOP_WAIT_S", 0.5)
    with pytest.raises(SystemExit, match=r"records locked: \['abc'\]"):
        run_cli(settings, "stop")
    os.close(lock)


def test_a_crash_inside_a_job_is_a_named_failure_and_still_raises(tmp_path, worker):
    settings = library(tmp_path, "mine")

    def crashes(record):
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        worker(settings, crashes)
    status = Record(settings, "abc").status()
    assert status is not None
    assert (status["error"]["reason"], status["error"]["detail"]) == ("internal_error", "ValueError: boom")


def live_library(tmp_path, monkeypatch):
    real = library(tmp_path, "real")
    live = tmp_path / "live-settings.toml"
    live.write_text(f'library = "{real.library}"\n')
    monkeypatch.setattr(settings_module, "DEFAULT_FILE", live)
    return real


def test_a_test_job_waits_while_a_real_save_waits_for_its_turn(tmp_path, monkeypatch, worker):
    real, test = live_library(tmp_path, monkeypatch), library(tmp_path, "test")
    save = ExitStack()
    order = []

    def wait(seconds):
        order.append("waited")
        save.close()

    monkeypatch.setattr(job, "sleep", wait)
    save.enter_context(machine.announce("waiting", real.library, id="real"))
    worker(test, lambda record: order.append("ran"))
    assert order == ["waited", "ran"]
    assert [row["behind"] for row in read_jsonl(Record(test, "abc").events.record_file) if row["event"] == "guard"] == [
        "real"
    ]


def test_a_test_job_gives_the_turn_to_a_real_save_that_came_between_its_look_and_its_lock(
    tmp_path, monkeypatch, worker
):
    real, test = live_library(tmp_path, monkeypatch), library(tmp_path, "test")
    save = ExitStack()
    order: list[str] = []

    def lock_after_the_real_save_came(path):
        if not order:
            save.enter_context(machine.announce("waiting", real.library, id="real"))
        order.append("locked")
        return try_lock(path)

    def wait(seconds):
        assert not is_locked(machine.turn_file())
        order.append("waited")
        save.close()

    monkeypatch.setattr(job, "try_lock", lock_after_the_real_save_came)
    monkeypatch.setattr(job, "sleep", wait)
    worker(test, lambda record: order.append("ran"))
    assert order == ["locked", "waited", "locked", "ran"]
    assert [row["behind"] for row in read_jsonl(Record(test, "abc").events.record_file) if row["event"] == "guard"] == [
        "real"
    ]


def test_a_real_save_takes_the_turn_without_reading_the_registry(tmp_path, monkeypatch, worker):
    real = live_library(tmp_path, monkeypatch)
    monkeypatch.setattr(job, "sleep", lambda _: pytest.fail("a real save waited on a free machine"))
    monkeypatch.setattr(machine, "alive_runs", lambda *_: pytest.fail("a real save read the registry"))
    ran = []
    worker(real, lambda record: ran.append(record.id))
    assert ran == ["abc"]


def test_status_shows_a_benchmark_and_who_waits_behind_it(tmp_path, monkeypatch):
    real, test = live_library(tmp_path, monkeypatch), library(tmp_path, "test")
    with (
        machine.announce("benchmark", real.tools / "bench" / "library", jobs=3),
        machine.announce("waiting", test.library, id="abc"),
    ):
        shown = cli.status(test)
    assert shown["worker"] == "idle"
    [run] = shown["runs"]
    assert (run["kind"], run["jobs"]) == ("benchmark", 3)
    assert [(job["library"], job["id"]) for job in shown["waiting"]] == [(str(test.library), "abc")]


def test_status_lists_waiting_jobs_in_the_order_they_came_in_not_by_their_file_names(tmp_path, monkeypatch):
    later_sorts_first = iter(["ffffffff", "cccccccc", "99999999", "66666666", "33333333"])
    monkeypatch.setattr(machine, "secrets", SimpleNamespace(token_hex=lambda _: next(later_sorts_first)))
    came = ["first", "second", "third", "fourth", "fifth"]
    with ExitStack() as waiting:
        for id in came:
            waiting.enter_context(machine.announce("waiting", tmp_path / "theirs", id=id))
        shown = cli.status(library(tmp_path, "mine"))
    assert [job["id"] for job in shown["waiting"]] == came


def a_run_that_ends_while_status_reads_it(monkeypatch, when):
    ending = ExitStack()
    ending.enter_context(machine.announce("job", Path("/library"), id="abc"))
    [file] = machine.runs_folder().glob("*.json")
    opened = os.open

    def open_and_end(path, *args, **kwargs):
        if os.fspath(path) != os.fspath(file):
            return opened(path, *args, **kwargs)
        if when == "before_open":
            ending.close()
        fd = opened(path, *args, **kwargs)
        if when == "after_open":
            file.unlink()
        return fd

    monkeypatch.setattr(os, "open", open_and_end)
    return ending


@pytest.mark.parametrize(
    "when, read",
    [
        pytest.param("before_open", [], id="a_run_that_ends_before_status_opens_it_reads_as_ended"),
        pytest.param(
            "after_open", [("job", "/library", "abc")], id="a_run_that_ends_after_status_opens_it_still_reads_whole"
        ),
    ],
)
def test_a_run_that_ends_while_status_reads_it_reads_as_ended_or_whole(monkeypatch, when, read):
    with a_run_that_ends_while_status_reads_it(monkeypatch, when):
        runs = machine.alive_runs("job")
    assert [(run["kind"], run["library"], run["id"]) for run in runs] == read


@pytest.mark.parametrize("name", ["notes.json", "backlog-123-0a1b2c3d.json"])
def test_a_file_unreel_did_not_name_in_the_runs_folder_is_skipped_once_loudly(tmp_path, capsys, worker, name):
    mine = library(tmp_path, "mine")
    machine.runs_folder().mkdir(parents=True)
    (machine.runs_folder() / name).write_text("{}")
    with machine.announce("waiting", tmp_path / "theirs", id="theirs"):
        shown = cli.status(mine)
    ran = []
    worker(mine, lambda record: ran.append(record.id))
    assert [job["id"] for job in shown["waiting"]] == ["theirs"]
    assert ran == ["abc"]
    assert capsys.readouterr().err.count(name) == 1
    assert (machine.runs_folder() / name).exists()


def test_stop_logs_a_stale_child_file_it_did_not_kill_and_stats_counts_it(tmp_path, run_cli, capsys):
    mine = library(tmp_path, "mine")
    stale = {"boot": "an earlier boot", "worker": 1, "worker_started": 0, "pid": 1, "started": 0, "members": []}
    write_json(machine.child_file(), stale)
    assert ended_by_stop(run_cli, capsys, mine) == []
    [guard] = read_jsonl(mine.library_log)
    assert (guard["event"], guard["id"], guard["rule"], guard["pid"]) == ("guard", None, "stale_child", 1)
    [trip] = stats.report(mine, timedelta(days=1), "day")["attention"]
    assert (trip["key"], trip["ids"]) == ("now.limits.guard_trips:stale_child", [])


def test_status_names_the_paths_a_caller_reads(tmp_path, run_cli, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    run_cli(settings, "status")
    paths = json.loads(capsys.readouterr().out)["paths"]
    assert (paths["home"], paths["library"]) == (str(tmp_path / "tools"), str(tmp_path / "library"))


REVISION = "5359861c739e955e79d9a303bcbc70fb988958b1"


def test_status_names_each_missing_tool_and_the_command_that_installs_it(tmp_path):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    old_layout = tmp_path / "tools/ocr/unreel-ocr"
    for present in (settings.ffmpeg, old_layout, pins.VAD.at(settings.models).file):
        present.parent.mkdir(parents=True, exist_ok=True)
        present.touch()
    install = f"{machine.command()} setup"
    source = hashlib.sha256((Path(__file__).parents[1] / "src/unreel/model/ocr.swift").read_bytes()).hexdigest()
    assert cli.status(settings)["missing"] == [
        {"tool": str(tmp_path / "tools/bin/ffprobe"), "install": install},
        {"tool": str(tmp_path / "tools/bin/whisper-cli"), "install": install},
        {"tool": str(tmp_path / f"tools/ocr/{source}/unreel-ocr"), "install": install},
        {
            "tool": str(tmp_path / "tools/models/hf/ggerganov/whisper.cpp" / REVISION / "ggml-large-v3-turbo.bin"),
            "install": install,
        },
    ]


def unreel_on_path(tmp_path, monkeypatch, target):
    folder = tmp_path / "on-path"
    folder.mkdir()
    (folder / "unreel").symlink_to(target)
    monkeypatch.setenv("PATH", str(folder))
    return folder / "unreel"


def test_the_command_is_this_installs_own_script(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert machine.command() == Path(sys.prefix) / "bin" / "unreel"
    assert subprocess.run([machine.command(), "--help"], capture_output=True).returncode == 0


def test_the_command_is_the_link_on_path_when_it_leads_to_this_install(tmp_path, monkeypatch):
    link = unreel_on_path(tmp_path, monkeypatch, Path(sys.prefix) / "bin" / "unreel")
    assert machine.command() == link


def test_another_unreel_on_path_is_never_named(tmp_path, monkeypatch):
    other = tmp_path / "other-unreel"
    other.touch()
    other.chmod(0o755)
    unreel_on_path(tmp_path, monkeypatch, other)
    assert machine.command() == Path(sys.prefix) / "bin" / "unreel"


def test_status_says_whether_hebrew_is_on_and_what_turns_it_on(tmp_path):
    off = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    assert cli.status(off)["hebrew"] == f"off: run `{machine.command()} setup --with-hebrew` to read Hebrew"
    assert cli.status(replace(off, with_hebrew=True))["hebrew"] == "on"


LINK = "https://example.com/v/1"
REFUSED = f"refused {LINK}: 2 jobs wait their turn and max_waiting is 2. Send it again later"


def waiting_line(tmp_path, count):
    line = ExitStack()
    for n in range(count):
        line.enter_context(machine.announce("waiting", tmp_path / "any-library", id=f"waiting-{n}"))
    return line


def test_a_new_link_past_the_cap_of_the_waiting_line_is_refused_and_says_to_send_it_later(tmp_path, monkeypatch):
    settings = replace(library(tmp_path, "mine"), max_waiting=2)
    monkeypatch.setattr(cli, "_start_worker", lambda *_: pytest.fail("started a worker past the cap"))
    with waiting_line(tmp_path, 2), pytest.raises(SystemExit) as refused:
        cli.request(settings, LINK, None)
    assert str(refused.value) == REFUSED
    assert Record(settings, source_for(LINK).id).status() is None
    assert [(row["decision"], row["detail"]) for row in read_jsonl(settings.library_log)] == [("refused", REFUSED)]


def test_a_malformed_link_is_refused_and_logged_without_a_login(tmp_path):
    link = "https://bob:hunter2@[::1/v.mp4"
    settings = library(tmp_path, "mine")
    refused = "refused https://[::1/v.mp4: it is not a link: Invalid IPv6 URL"
    with pytest.raises(SystemExit, match=re.escape(refused)):
        cli.request(settings, link, None, device="laptop")
    [row] = read_jsonl(settings.library_log)
    assert (row["source"], row["decision"], row["detail"]) == ("https://[::1/v.mp4", "refused", refused)


def test_a_call_waiting_on_a_first_call_refused_past_the_cap_is_refused_the_same(tmp_path, monkeypatch):
    settings = replace(library(tmp_path, "mine"), max_waiting=2)
    record = Record(settings, source_for(LINK).id)
    record.folder.mkdir(parents=True)
    first = try_lock(record.lock_file)
    assert first is not None
    monkeypatch.setattr(cli, "_start_worker", lambda *_: pytest.fail("started a worker past the cap"))
    monkeypatch.setattr(cli, "sleep", lambda _: os.close(first))
    with waiting_line(tmp_path, 2), pytest.raises(SystemExit) as refused:
        cli.request(settings, LINK, None)
    assert str(refused.value) == REFUSED


def test_a_device_with_its_cap_waiting_is_refused_and_another_device_or_this_mac_starts(tmp_path, monkeypatch):
    settings = replace(library(tmp_path, "mine"), max_waiting_per_device=2)
    started = []
    monkeypatch.setattr(cli, "_start_worker", lambda record, lock, device: started.append(device))
    line = ExitStack()
    for n, device in enumerate(["laptop", "laptop", None, None]):
        line.enter_context(machine.announce("waiting", tmp_path / "any-library", id=f"waiting-{n}", device=device))
    with line:
        with pytest.raises(SystemExit) as refused:
            cli.request(settings, LINK, None, device="laptop")
        cli.request(settings, f"{LINK}?n=1", None, device="phone")
        cli.request(settings, f"{LINK}?n=2", None)
    said = f"refused {LINK}: 2 jobs from laptop wait their turn and max_waiting_per_device is 2. Send it again later"
    assert str(refused.value) == said
    assert started == ["phone", None]


def test_at_the_defaults_one_device_sends_a_batch_of_15_but_cannot_fill_the_waiting_line_alone(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(cli, "_start_worker", lambda record, lock, device: started.append(device))
    defaults = library(tmp_path, "mine")
    line = ExitStack()
    for n in range(14):
        line.enter_context(machine.announce("waiting", tmp_path / "any-library", id=f"waiting-{n}", device="grokbot"))
    with line:
        cli.request(defaults, f"{LINK}?n=14", None, device="grokbot")
        line.enter_context(machine.announce("waiting", tmp_path / "any-library", id="waiting-14", device="grokbot"))
        with pytest.raises(SystemExit) as refused:
            cli.request(defaults, f"{LINK}?n=15", None, device="grokbot")
        cli.request(defaults, f"{LINK}?n=16", None, device="laptop")
    said = "15 jobs from grokbot wait their turn and max_waiting_per_device is 15. Send it again later"
    assert str(refused.value) == f"refused {LINK}?n=15: {said}"
    assert started == ["grokbot", "laptop"]


def test_the_worker_of_a_door_read_starts_with_its_device_and_hands_it_to_the_job(tmp_path, monkeypatch, run_cli):
    started = []

    class Ended:
        def __init__(self, argv, **_):
            started.append(argv)

        def poll(self):
            return 0

    monkeypatch.setattr(subprocess, "Popen", Ended)
    record = cli.request(library(tmp_path, "mine"), LINK, None, device="laptop")
    assert started == [[sys.executable, "-P", "-m", "unreel", "_work", record.id, "--device=laptop"]]
    worked = []
    monkeypatch.setattr(job, "work", lambda settings, id, device: worked.append((id, device)))
    run_cli(library(tmp_path, "mine"), *started[0][4:])
    assert worked == [(record.id, "laptop")]


@pytest.mark.parametrize(
    "state, reread, decision",
    [
        ("failed", False, "refused"),
        ("done", True, "refused"),
        ("done", False, "already_done"),
        ("running", False, "already_running"),
    ],
)
def test_past_the_cap_only_a_request_that_starts_no_worker_is_answered(tmp_path, monkeypatch, state, reread, decision):
    settings = replace(library(tmp_path, "mine"), max_waiting=2)
    record = Record(settings, source_for(LINK).id)
    record.folder.mkdir(parents=True)
    error = {"reason": "blocked", "detail": "x"} if state == "failed" else None
    record.update(
        state=state,
        stage="fetch",
        progress=None,
        error=error,
        attempts=1,
        lang=None,
        gaps=[],
        screen={"ocr": "apple-vision"},
        source={"kind": "url", "ref": LINK},
    )
    held = try_lock(record.lock_file) if state == "running" else None
    monkeypatch.setattr(cli, "_start_worker", lambda *_: pytest.fail("started a worker past the cap"))
    try:
        with (
            waiting_line(tmp_path, 2),
            pytest.raises(SystemExit, match=REFUSED) if decision == "refused" else ExitStack(),
        ):
            cli.request(settings, LINK, None, reread)
    finally:
        if held is not None:
            os.close(held)
    assert [row["decision"] for row in read_jsonl(record.events.record_file)] == [decision]
    assert (record.status() or {}).get("state") == state


def test_another_language_is_refused_while_another_call_holds_the_record(tmp_path):
    settings = library(tmp_path, "mine")
    record = Record(settings, source_for(LINK).id)
    record.folder.mkdir(parents=True)
    record.update(state="running", stage="queued", progress=None, error=None, attempts=1, lang="he", gaps=[])
    held = try_lock(record.lock_file)
    assert held is not None
    try:
        with pytest.raises(SystemExit, match="was started with lang he"):
            cli.request(settings, LINK, "en")
    finally:
        os.close(held)
    assert [row["decision"] for row in read_jsonl(record.events.record_file)] == ["refused"]


def test_a_file_over_the_door_is_refused_before_it_is_looked_for_and_logged_as_given(tmp_path):
    settings = library(tmp_path, "mine")
    missing = str(tmp_path / "no-such.mp4?si=1")
    with pytest.raises(SystemExit) as refused:
        cli.request(settings, missing, None, device="laptop")
    assert str(refused.value) == f"refused {missing}: a read over the door, from laptop, takes a link, never a file"
    [row] = read_jsonl(settings.library_log)
    assert row["source"] == missing


def test_a_language_a_done_record_was_heard_as_is_not_refused_while_another_call_holds_it(tmp_path):
    settings = library(tmp_path, "mine")
    record = Record(settings, source_for(LINK).id)
    record.folder.mkdir(parents=True)
    record.update(state="done", stage="done", progress=None, error=None, attempts=1, lang=None, gaps=[])
    write_json(record.metadata_file, {"transcript": {"langs": ["en"]}})
    held = try_lock(record.lock_file)
    assert held is not None
    threading.Timer(0.2, os.close, [held]).start()
    cli.request(settings, LINK, "en")
    assert [row["decision"] for row in read_jsonl(record.events.record_file)] == ["already_done"]


LATE_WORKER = """
import sys, time
from pathlib import Path
from typing import Any
from unreel import machine
machine.FOLDER = Path(sys.argv[1])
time.sleep(0.3)
with machine.announce("waiting", Path(sys.argv[2]), id=sys.argv[3]):
    time.sleep(3600)
"""


def test_a_burst_of_new_links_starts_no_more_workers_than_the_cap(tmp_path, monkeypatch):
    settings = replace(library(tmp_path, "mine"), max_waiting=1)
    workers = []
    popen = subprocess.Popen

    def start(cmd, **_):
        worker = [sys.executable, "-c", LATE_WORKER, str(machine.FOLDER), str(settings.library), cmd[-1]]
        workers.append(popen(worker))
        return workers[-1]

    monkeypatch.setattr(subprocess, "Popen", start)
    refused = 0
    try:
        for n in range(5):
            try:
                cli.request(settings, f"{LINK}?n={n}", None)
            except SystemExit:
                refused += 1
    finally:
        for worker in workers:
            worker.kill()
            worker.wait()
    assert (len(workers), refused) == (1, 4)


def test_a_job_has_job_time_limit_s_to_run_from_its_turn(tmp_path, monkeypatch):
    settings = replace(library(tmp_path, "mine"), job_time_limit_s=120)
    record = Record(settings, "abc")
    record.folder.mkdir(parents=True)
    record.update(state="running", stage="queued", progress=None, attempts=1, source=SOURCE)
    left = []
    monkeypatch.setattr(job, "_pipeline", lambda running, source: left.append(running.deadline - time.monotonic()))
    job.work(settings, "abc")
    assert 110 < left[0] <= 120


def test_a_job_logs_the_settings_that_differ_from_the_defaults_when_it_starts(tmp_path, worker):
    settings = replace(library(tmp_path, "mine"), min_free_disk_gb=5, keep_pictures=False)
    worker(settings, lambda record: None)
    events = read_jsonl(Record(settings, "abc").events.record_file)
    (start,) = [event for event in events if event["event"] == "worker_start"]
    assert start["settings_changed"] == {
        "library": str(tmp_path / "mine"),
        "tools": str(tmp_path / "mine-tools"),
        "min_free_disk_gb": 5,
        "keep_pictures": False,
    }


def test_a_sigterm_unwinds_a_tool_process_once_and_exits_143(monkeypatch):
    installed: dict[int, Any] = {}
    monkeypatch.setattr(signal, "signal", lambda signum, handler: installed.__setitem__(signum, handler))
    machine.unwind_on_sigterm()
    with pytest.raises(SystemExit) as unwound:
        installed[signal.SIGTERM](signal.SIGTERM, None)
    assert unwound.value.code == 143
    assert installed[signal.SIGTERM] is signal.SIG_IGN
