import ctypes
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY

import pytest

from unreel import machine
from unreel.fetch import classify
from unreel.job import wait_for_turn
from unreel.model import guard
from unreel.model.guard import MB, TOOL_SLOTS, Job, _start_time, kill_orphans, peak_footprint
from unreel.settings import Settings
from unreel.store import Failure, Record, read_json, read_jsonl, write_json

ALLOCATE = "b = bytearray({mb} * 1024 * 1024); b[::4096] = b'x' * len(b[::4096]); import time; time.sleep({hold})"


@pytest.fixture
def job(tmp_path):
    def make(**limits):
        lock = os.open(tmp_path / "lock", os.O_CREAT | os.O_WRONLY)
        record = Record(Settings(library=tmp_path, **limits), "abc")
        record.folder.mkdir(exist_ok=True)
        return Job(record, time.monotonic() + 30, lock)

    return make


def test_peak_of_a_process_that_exits_at_once_is_measured(job, tmp_path):
    result = job().run([sys.executable, "-c", ALLOCATE.format(mb=64, hold=0)], tmp_path / "run")
    assert result.code == 0
    assert result.peak_footprint >= 64 * MB


def test_a_step_that_exits_at_once_returns_before_the_next_memory_sample(job, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "SAMPLE_S", 20)
    made = job()
    began = time.monotonic()
    assert made.run(["/usr/bin/true"], tmp_path / "run").code == 0
    assert time.monotonic() - began < 10


class RefusingKqueue:
    """macOS refuses an exit wake for a tool whose exit has begun, and waitid sees that exit only later."""

    kqueue = select.kqueue

    def __init__(self):
        self.real = self.kqueue()

    def control(self, changes, max_events, timeout=None):
        if changes:
            raise ProcessLookupError
        return self.real.control(None, max_events, timeout)

    def close(self):
        self.real.close()


def test_a_step_whose_exit_wake_is_refused_returns_when_it_exits_not_a_sample_later(job, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "SAMPLE_S", 20)
    monkeypatch.setattr(select, "kqueue", RefusingKqueue)
    began = time.monotonic()
    assert job().run(["/bin/sleep", "0.5"], tmp_path / "run").code == 0
    assert time.monotonic() - began < 10


def test_command_event_carries_the_cpu_time_the_child_used(job, tmp_path):
    burn = "import time\nend = time.process_time() + {s}\nwhile time.process_time() < end: pass"
    made = job()
    made.run([sys.executable, "-c", burn.format(s=0.6)], tmp_path / "before")
    made.run([sys.executable, "-c", burn.format(s=0.3)], tmp_path / "run")
    event = json.loads(made.record.events.record_file.read_text().splitlines()[-1])
    assert (event["event"], event["label"]) == ("tool", "run")
    assert 0.3 <= event["cpu_s"] < 0.6
    assert event["cpu_s"] <= event["wall_s"] < 2


def test_the_message_of_a_failed_download_survives_the_run_that_reads_it(job, tmp_path):
    said = b"ERROR: \r[download] Got error: HTTP Error 500: Internal Server Error. Giving up after 10 retries\n"
    result = job().run([sys.executable, "-c", f"import sys; sys.stderr.buffer.write({said!r})"], tmp_path / "run")
    assert (
        classify(result.err).detail
        == "ERROR: [download] Got error: HTTP Error 500: Internal Server Error. Giving up after 10 retries"
    )


def test_a_process_over_the_memory_limit_is_stopped(job, tmp_path, events):
    began = time.monotonic()
    made = job(memory_limit_mb=32)
    with pytest.raises(Failure) as caught:
        made.run([sys.executable, "-c", ALLOCATE.format(mb=64, hold=20)], tmp_path / "run")
    assert caught.value.reason == "memory"
    assert time.monotonic() - began < 10
    (event,) = events(made.record, "guard")
    assert (event["rule"], event["tool"], event["limit_mb"]) == ("memory_limit", Path(sys.executable).name, 32)
    assert event["measured_mb"] > 32
    assert "together" not in event
    assert caught.value.detail == f"{Path(sys.executable).name} reached {event['measured_mb']} MB, limit 32 MB"


def test_two_tools_at_once_are_held_to_the_jobs_memory_limit_together(job, tmp_path, events):
    words = job(memory_limit_mb=96)
    each_under_its_own_limit = [sys.executable, "-c", ALLOCATE.format(mb=64, hold=3)]
    failed = []

    def run(side, name):
        try:
            side.run(each_under_its_own_limit, tmp_path / name)
        except Failure as failure:
            failed.append(failure)

    first = threading.Thread(target=run, args=(words, "words"))
    first.start()
    deadline = time.monotonic() + 10
    while not machine.child_file().exists():
        assert time.monotonic() < deadline, "the first tool never started"
        time.sleep(0.05)
    run(words.beside(threading.Event(), "screen"), "screen")
    first.join()
    assert failed and {failure.reason for failure in failed} == {"memory"}
    assert all("and the tool beside it reached" in failure.detail for failure in failed)
    trips = events(words.record, "guard")
    assert trips and {(trip["rule"], trip["limit_mb"], trip["together"]) for trip in trips} == {
        ("memory_limit", 96, True)
    }
    assert all(trip["measured_mb"] >= trip["limit_mb"] for trip in trips)


def test_a_tool_that_grew_after_its_last_sample_is_caught_when_it_ends(job, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "SAMPLE_S", 1)
    grows_after_the_first_sample = [
        sys.executable,
        "-c",
        f"import time; time.sleep(0.3); {ALLOCATE.format(mb=128, hold=20)}",
    ]
    with pytest.raises(Failure) as caught:
        job(memory_limit_mb=96).run(grows_after_the_first_sample, tmp_path / "run", limit_s=0.8)
    assert caught.value.reason == "memory"


def test_a_tool_at_exactly_its_memory_limit_runs_to_its_end(job, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "peak_footprint", lambda pid: 32 * MB)
    assert job(memory_limit_mb=32).run(["/bin/sleep", "0.5"], tmp_path / "run").code == 0


def test_a_tool_that_ended_beside_another_is_summed_at_that_ones_next_sample():
    peaks = guard._Peaks()
    with peaks.running(TOOL_SLOTS[1]):
        assert peaks.together(TOOL_SLOTS[1], 10 * MB) == 10 * MB
        with peaks.running(TOOL_SLOTS[0]):
            assert peaks.together(TOOL_SLOTS[0], 50 * MB) == 60 * MB
        assert peaks.together(TOOL_SLOTS[1], 60 * MB) == 110 * MB
        assert peaks.together(TOOL_SLOTS[1], 60 * MB) == 60 * MB
    with peaks.running(TOOL_SLOTS[0]):
        assert peaks.together(TOOL_SLOTS[0], 5 * MB) == 5 * MB


def test_a_peak_kept_for_a_tool_that_samples_no_more_is_not_summed_against_the_next_run():
    peaks = guard._Peaks()
    with peaks.running(TOOL_SLOTS[0]):
        peaks.together(TOOL_SLOTS[0], 10 * MB)
        with peaks.running(TOOL_SLOTS[1]):
            peaks.together(TOOL_SLOTS[1], 50 * MB)
    with peaks.running(TOOL_SLOTS[0]):
        assert peaks.together(TOOL_SLOTS[0], 5 * MB) == 5 * MB


def test_two_runs_that_end_in_one_slot_beside_another_leave_the_higher_peak():
    peaks = guard._Peaks()
    with peaks.running(TOOL_SLOTS[1]):
        peaks.together(TOOL_SLOTS[1], 10 * MB)
        with peaks.running(TOOL_SLOTS[0]):
            peaks.together(TOOL_SLOTS[0], 50 * MB)
        with peaks.running(TOOL_SLOTS[0]):
            peaks.together(TOOL_SLOTS[0], 5 * MB)
        assert peaks.together(TOOL_SLOTS[1], 60 * MB) == 110 * MB


def test_a_tool_given_its_own_memory_limit_is_held_to_that_one(job, tmp_path):
    over_the_default = [sys.executable, "-c", ALLOCATE.format(mb=64, hold=0)]
    assert job(memory_limit_mb=32).run(over_the_default, tmp_path / "run", memory_limit_mb=256).code == 0
    with pytest.raises(Failure) as caught:
        job(memory_limit_mb=256).run(over_the_default, tmp_path / "run", memory_limit_mb=32)
    assert caught.value.reason == "memory"


def spawn_sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)


THIS_BOOT = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()


def identity(pid):
    return {"pid": pid, "started": _start_time(pid)}


def child_entry(worker, leader, boot=THIS_BOOT):
    return {"boot": boot, "worker": worker["pid"], "worker_started": worker["started"], **leader, "members": [leader]}


def a_dead_worker():
    worker = spawn_sleeper()
    was = identity(worker.pid)
    worker.kill()
    worker.wait()
    return was


def still_alive(child):
    with pytest.raises(subprocess.TimeoutExpired):
        child.wait(timeout=0.2)


@pytest.fixture
def signalled(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "killpg", lambda *call: calls.append(call))
    return calls


def test_orphan_of_a_dead_worker_is_killed(tmp_path):
    child = spawn_sleeper()
    write_json(machine.child_file(), child_entry(a_dead_worker(), identity(child.pid)))
    assert kill_orphans() == [{"rule": "orphan_killed", "pid": child.pid}]
    assert child.wait(timeout=5) == -9
    assert not machine.child_file().exists()


def test_a_worker_that_finds_the_turn_free_first_ends_the_tool_a_killed_worker_left(tmp_path):
    orphan = spawn_sleeper()
    write_json(machine.child_file(), child_entry(a_dead_worker(), identity(orphan.pid)))
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir(parents=True)
    os.close(wait_for_turn(record))
    assert orphan.wait(timeout=5) == -9
    assert [row["rule"] for row in read_jsonl(record.events.record_file) if row["event"] == "guard"] == [
        "orphan_killed"
    ]


def test_a_command_that_takes_the_turn_now_ends_the_tool_a_killed_worker_left(capsys):
    orphan = spawn_sleeper()
    write_json(machine.child_file(), child_entry(a_dead_worker(), identity(orphan.pid)))
    os.close(machine.take_turn("setup refused", "again later"))
    assert orphan.wait(timeout=5) == -9
    assert '"orphan_killed"' in capsys.readouterr().err


def test_child_of_a_live_worker_is_left_alone(signalled):
    me = identity(os.getpid())
    write_json(machine.child_file(), child_entry(me, me))
    assert kill_orphans() == []
    assert signalled == []
    assert machine.child_file().exists()


def test_reused_pid_is_not_killed():
    child = spawn_sleeper()
    earlier = {"pid": child.pid, "started": identity(child.pid)["started"] - 1}
    write_json(machine.child_file(), child_entry(a_dead_worker(), earlier))
    assert kill_orphans() == [{"rule": "stale_child", "pid": child.pid, "found": ANY}]
    still_alive(child)
    child.kill()
    child.wait()


def test_a_job_waits_until_headroom_is_back(job, monkeypatch):
    made = job()
    problems = ["memory pressure level 2 (1 is normal)", None]
    monkeypatch.setattr("unreel.model.guard.headroom_problem", lambda _settings: problems.pop(0))
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    made.wait_for_headroom()
    waiting, cleared = [json.loads(line) for line in made.record.events.record_file.read_text().splitlines()]
    assert (waiting["rule"], waiting["waiting_for"]) == ("headroom", "memory pressure level 2 (1 is normal)")
    assert cleared["cleared"] is True
    assert problems == []


def test_a_job_that_never_gets_headroom_fails_and_names_why(job):
    made = job(min_free_disk_gb=10**9)
    made.deadline = time.monotonic() - 1
    with pytest.raises(Failure) as caught:
        made.wait_for_headroom()
    assert caught.value.reason == "no_headroom"
    assert "free disk" in caught.value.detail


def test_a_job_waits_for_disk_at_most_disk_wait_s_of_one_unbroken_shortage(job, monkeypatch):
    made = job(disk_wait_s=20)
    clock = [0.0]
    low = "free disk 1.0 GB is under 20 GB"
    disk_at = {0.0: low, 10.0: low, 20.0: None, 30.0: low, 40.0: low, 50.0: low}
    monkeypatch.setattr(guard, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(guard, "disk_problem", lambda _settings: disk_at[clock[0]])
    monkeypatch.setattr(guard, "headroom_problem", lambda _settings: disk_at[clock[0]] or "memory pressure level 2")
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: clock.__setitem__(0, clock[0] + seconds))
    with pytest.raises(Failure) as caught:
        made.wait_for_headroom()
    assert (caught.value.reason, clock[0]) == ("no_headroom", 50)
    assert low in caught.value.detail


def test_a_child_inherits_the_turn_so_it_blocks_the_next_job_if_its_worker_dies(job, tmp_path):
    made = job()
    inode = (tmp_path / "lock").stat().st_ino
    check = f"import os; assert os.fstat({made.turn_fd}).st_ino == {inode}"
    assert made.run([sys.executable, "-c", check], tmp_path / "run").code == 0


SERVER = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {server!r}]); time.sleep({hold})"


def test_the_memory_of_a_tool_and_the_server_it_starts_adds_up_against_its_memory_limit(job, tmp_path):
    each_under_the_memory_limit = ALLOCATE.format(mb=40, hold=20)
    step = SERVER.format(server=each_under_the_memory_limit, hold=0) + "\n" + each_under_the_memory_limit
    with pytest.raises(Failure) as caught:
        job().run([sys.executable, "-c", step], tmp_path / "run", memory_limit_mb=64)
    assert caught.value.reason == "memory"


def test_a_step_that_starts_a_setuid_process_the_guard_may_not_read_runs_to_its_end(job, tmp_path):
    assert Path("/bin/ps").stat().st_mode & 0o4000
    unreaped_ps_in_the_group = "import subprocess, time; subprocess.Popen(['/bin/ps', '-p', '1']); time.sleep(0.5)"
    assert job().run([sys.executable, "-c", unreaped_ps_in_the_group], tmp_path / "run").code == 0


def test_a_server_the_step_started_does_not_outlive_the_step(job, tmp_path):
    pid_file = tmp_path / "server.pid"
    server = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    made = job()
    starts = SERVER.format(server=server, hold=0) + f"\nwhile not os.path.exists({str(pid_file)!r}): time.sleep(0.05)"
    assert made.run([sys.executable, "-c", "import os\n" + starts], tmp_path / "run").code == 0
    server_pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _start_time(server_pid) is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _start_time(server_pid) is None


def test_a_step_past_its_own_time_limit_is_stopped_and_named(job, tmp_path, events):
    began = time.monotonic()
    made = job()
    with pytest.raises(Failure) as caught:
        made.run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path / "run", limit_s=0.5)
    assert caught.value.reason == "tool_timeout"
    assert time.monotonic() - began < 5
    (event,) = events(made.record, "guard")
    assert (event["rule"], event["tool"]) == ("tool_time_limit", Path(sys.executable).name)


def test_a_step_its_watch_ends_is_killed_at_once_and_named(job, tmp_path, events):
    made = job()
    began = time.monotonic()
    result = made.run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path / "run", watch=lambda: True)
    assert time.monotonic() - began < 5
    assert (result.ended_by_watch, result.code) == (True, -signal.SIGKILL)
    (event,) = events(made.record, "tool")
    assert event["ended_by_watch"] is True


@pytest.fixture
def group_whose_leader_exited():
    sleeper = "[sys.executable, '-c', 'import time; time.sleep(60)']"
    starts = f"import subprocess, sys; print(subprocess.Popen({sleeper}, stdout=subprocess.DEVNULL).pid)"
    leader = subprocess.Popen([sys.executable, "-c", starts], stdout=subprocess.PIPE, text=True, start_new_session=True)
    member = identity(int(leader.communicate()[0]))
    assert os.getpgid(member["pid"]) == leader.pid
    yield leader.pid, member
    if identity(member["pid"]) == member:
        os.kill(member["pid"], signal.SIGKILL)


def test_a_child_file_from_another_boot_is_not_killed_though_its_pid_and_start_time_match():
    child = spawn_sleeper()
    write_json(machine.child_file(), child_entry(a_dead_worker(), identity(child.pid), boot="an earlier boot"))
    assert kill_orphans() == [{"rule": "stale_child", "pid": child.pid, "found": ANY}]
    assert not machine.child_file().exists()
    still_alive(child)
    child.kill()
    child.wait()


def test_a_reused_pid_that_names_a_group_whose_leader_exited_is_not_killed(group_whose_leader_exited):
    group, member = group_whose_leader_exited
    write_json(machine.child_file(), child_entry(a_dead_worker(), {"pid": group, "started": 1}))
    assert kill_orphans() == [{"rule": "stale_child", "pid": group, "found": ANY}]
    assert not machine.child_file().exists()
    time.sleep(0.2)
    assert os.getpgid(member["pid"]) == group


JOB = """
import os, sys, time
from pathlib import Path
from types import SimpleNamespace
from unreel import machine
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.store import Record
machine.FOLDER, root = Path(sys.argv[1]), Path(sys.argv[2])
record = Record(Settings(library=root), "abc")
record.folder.mkdir(parents=True)
lock = os.open(root / "lock", os.O_CREAT | os.O_WRONLY)
Job(record, time.monotonic() + 60, lock).run([sys.executable, "-c", sys.argv[3]], root / "run")
"""


def test_a_server_left_by_a_dead_worker_and_a_dead_ocr_is_killed(tmp_path):
    pid_file = tmp_path / "server.pid"
    server = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    step = SERVER.format(server=server, hold=60)
    worker = subprocess.Popen([sys.executable, "-c", JOB, str(machine.FOLDER), str(tmp_path), step])
    deadline = time.monotonic() + 10
    while not (pid_file.exists() and len(json.loads(machine.child_file().read_text())["members"]) == 2):
        assert time.monotonic() < deadline, "the step never started its server"
        time.sleep(0.05)
    server_pid = int(pid_file.read_text())
    leader = json.loads(machine.child_file().read_text())["pid"]
    worker.kill()
    worker.wait()
    os.kill(leader, signal.SIGKILL)
    while _start_time(leader) is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert kill_orphans() == [{"rule": "orphan_killed", "pid": leader}]
    while _start_time(server_pid) is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _start_time(server_pid) is None


TWO_TOOLS = """
import os, sys, threading, time
from pathlib import Path
from types import SimpleNamespace
from unreel import machine
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.store import Record
machine.FOLDER, root = Path(sys.argv[1]), Path(sys.argv[2])
record = Record(Settings(library=root), "abc")
record.folder.mkdir(parents=True)
lock = os.open(root / "lock", os.O_CREAT | os.O_WRONLY)
words = Job(record, time.monotonic() + 60, lock)
tool = [sys.executable, "-c", "import time; time.sleep(60)"]
threading.Thread(target=words.beside(threading.Event(), "screen").run, args=(tool, root / "screen")).start()
words.run(tool, root / "words")
"""


def test_a_dead_worker_leaves_neither_of_the_two_tools_it_ran_at_once_alive(tmp_path):
    worker = subprocess.Popen([sys.executable, "-c", TWO_TOOLS, str(machine.FOLDER), str(tmp_path)])
    deadline = time.monotonic() + 10
    while not all(machine.child_file(slot).exists() for slot in TOOL_SLOTS):
        assert time.monotonic() < deadline, "the two tools never ran at once"
        time.sleep(0.05)
    leaders = sorted(read_json(machine.child_file(slot))["pid"] for slot in TOOL_SLOTS)
    worker.kill()
    worker.wait()
    assert sorted(kill_orphans(), key=lambda found: found["pid"]) == [
        {"rule": "orphan_killed", "pid": leader} for leader in leaders
    ]
    while any(_start_time(leader) is not None for leader in leaders) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [_start_time(leader) for leader in leaders] == [None, None]


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def test_a_start_time_is_the_moment_the_process_started_on_the_uptime_clock():
    timebase = _Timebase()
    assert ctypes.CDLL(None).mach_timebase_info(ctypes.byref(timebase)) == 0
    before = time.clock_gettime_ns(time.CLOCK_UPTIME_RAW)
    child = spawn_sleeper()
    after = time.clock_gettime_ns(time.CLOCK_UPTIME_RAW)
    started = _start_time(child.pid)
    child.kill()
    child.wait()
    assert started is not None
    assert before <= started * timebase.numer // timebase.denom <= after


GIVES_BACK = (
    "import mmap, time\nm = mmap.mmap(-1, 64 * 1024 * 1024)\nm[::4096] = b'x' * len(m[::4096])\nm.close()\n"
    "print('freed', flush=True)\ntime.sleep(30)"
)


def test_the_peak_counts_memory_the_process_gave_back():
    with subprocess.Popen([sys.executable, "-c", GIVES_BACK], stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout is not None and child.stdout.readline() == "freed\n"
            peak = peak_footprint(child.pid)
        finally:
            child.kill()
    assert 64 * MB <= peak < 96 * MB
