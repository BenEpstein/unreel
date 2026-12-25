import contextlib
import ctypes
import os
import select
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any

from .. import machine
from .. import settings as settings_module
from ..machine import raise_if_stopped
from ..settings import Settings
from ..store import Failure, Record, read_json, write_json

MB = 1024 * 1024
GB = 1024 * MB
TOOL_SLOTS = (0, 1)
SAMPLE_S = 0.2
# DISPATCH_MEMORYPRESSURE_CRITICAL in <dispatch/source.h>. 2 is a warning, which everyday apps alone can cause: xnu
# says it once compressed memory fills over half of what is not wired, and until it fills under 40%
# (VM_PRESSURE_NORMAL_TO_WARNING, VM_PRESSURE_WARNING_TO_NORMAL).
CRITICAL_PRESSURE = 4

# struct rusage_info_v4 in <sys/resource.h>: a 16 byte uuid, then uint64 fields.
# ri_lifetime_max_phys_footprint is the 29th of them. The footprint counts Metal
# buffers, which RSS does not.
_RUSAGE_INFO_V4 = 4
_RUSAGE_WORDS = 37
_LIFETIME_MAX_FOOTPRINT = 2 + 28
_START_ABSTIME = 2 + 8
# PROC_PGRP_ONLY in <sys/proc_info.h>.
_PROC_PGRP_ONLY = 2
_libproc = ctypes.CDLL("libproc.dylib", use_errno=True)


def _rusage(pid: int) -> ctypes.Array[ctypes.c_uint64]:
    info = (ctypes.c_uint64 * _RUSAGE_WORDS)()
    if _libproc.proc_pid_rusage(pid, _RUSAGE_INFO_V4, ctypes.byref(info)) != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"cannot read process {pid}: {os.strerror(error)}")
    return info


def peak_footprint(pid: int) -> int:
    return int(_rusage(pid)[_LIFETIME_MAX_FOOTPRINT])


def _members(pgid: int) -> list[int]:
    pids = (ctypes.c_int * 256)()
    ctypes.set_errno(0)
    filled = _libproc.proc_listpids(_PROC_PGRP_ONLY, pgid, pids, ctypes.sizeof(pids))
    # proc_listpids answers an error with 0 and errno, and an empty group with 0 alone.
    if filled <= 0 and (error := ctypes.get_errno()):
        raise OSError(error, f"cannot list process group {pgid}: {os.strerror(error)}")
    return [pid for pid in pids[: filled // ctypes.sizeof(ctypes.c_int)] if pid]


def summed_peaks(pids: list[int]) -> int:
    total = 0
    for pid in pids:
        # macOS refuses to read a setuid process such as /bin/ps. None of unreel's tools is one.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            total += peak_footprint(pid)
    return total


def _started(pid: int) -> int:
    return int(_rusage(pid)[_START_ABSTIME])


def _start_time(pid: int) -> int | None:
    try:
        return _started(pid)
    except (ProcessLookupError, PermissionError):
        return None


def _kill_group(pid: int) -> None:
    # macOS answers EPERM when the group holds only zombies.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def not_set_up(missing: str | Path) -> Failure:
    return Failure("not_set_up", f"{missing} is missing, run `{machine.command()} setup`")


def hebrew_off() -> Failure:
    return Failure(
        "not_set_up",
        f"the speech is Hebrew and Hebrew is off: run `{machine.command()} setup --with-hebrew`, then read it again",
    )


def need_files(*files: Path) -> None:
    for needed in files:
        if not needed.exists():
            raise not_set_up(needed)


def _still_alive(processes: list[dict[str, Any]]) -> set[int]:
    return {p["pid"] for p in processes if _start_time(p["pid"]) == p["started"]}


def kill_orphans() -> list[dict[str, Any]]:
    return [found for slot in TOOL_SLOTS if (found := _kill_orphan(machine.child_file(slot)))]


def _kill_orphan(file: Path) -> dict[str, Any] | None:
    try:
        child = read_json(file)
    except FileNotFoundError:
        return None
    if _start_time(child["worker"]) == child["worker_started"]:
        return None
    group = child["pid"]
    members = _members(group)
    if child["boot"] != machine.boot():
        found = "written before the last boot"
    elif _still_alive(child["members"]) & set(members):
        # A pid is not reused while a group of that id lives, so one of ours alive in the group proves it ours.
        _kill_group(group)
        found = None
    elif members:
        found = f"none of the live processes in group {group} is one it started"
    else:
        found = f"group {group} has ended"
    file.unlink(missing_ok=True)
    if found is None:
        return {"rule": "orphan_killed", "pid": group}
    return {"rule": "stale_child", "pid": group, "found": found}


def disk_problem(settings: Settings) -> str | None:
    free = machine.free_disk(settings.library)
    if free < settings.min_free_disk_gb * GB:
        return f"free disk {free / GB:.1f} GB is under {settings.min_free_disk_gb} GB"
    return None


def headroom_problem(settings: Settings) -> str | None:
    if problem := disk_problem(settings):
        return problem
    level = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"]))
    if level >= CRITICAL_PRESSURE:
        return "memory pressure is critical"
    return None


def _read_back(file: IO[bytes]) -> str:
    file.seek(0)
    # Whisper can split a multibyte character across tokens, so its output is not always valid UTF-8.
    return file.read().decode(errors="replace")


@dataclass
class Result:
    code: int
    out: str
    err: str
    peak_footprint: int
    ended_by_watch: bool = False


@dataclass
class _Peaks:
    lock: threading.Lock = field(default_factory=threading.Lock)
    live: dict[int, int] = field(default_factory=dict)
    # A tool that ended beside a live one: its peak, until that one samples or ends.
    gone: dict[int, int] = field(default_factory=dict)

    @contextlib.contextmanager
    def running(self, slot: int) -> Iterator[None]:
        with self.lock:
            self.live[slot] = 0
        try:
            yield
        finally:
            with self.lock:
                peak = self.live.pop(slot)
                self.gone.pop(1 - slot, None)
                if self.live:
                    self.gone[slot] = max(peak, self.gone.get(slot, 0))

    def together(self, slot: int, peak: int) -> int:
        with self.lock:
            self.live[slot] = peak
            return peak + max(self.live.get(1 - slot, 0), self.gone.pop(1 - slot, 0))


@dataclass
class Job:
    record: Record
    deadline: float
    turn_fd: int
    last_heartbeat: float = 0.0
    slot: int = TOOL_SLOTS[0]
    called_off: threading.Event = field(default_factory=threading.Event)
    peaks: _Peaks = field(default_factory=_Peaks)
    stage: str | None = None
    models_checked: set[Path] = field(default_factory=set)

    @property
    def settings(self) -> Settings:
        return self.record.settings

    def beside(self, called_off: threading.Event, stage: str) -> "Job":
        return replace(self, slot=TOOL_SLOTS[1], called_off=called_off, stage=stage)

    def check(self) -> None:
        now = time.monotonic()
        if now - self.last_heartbeat >= settings_module.HEARTBEAT_S:
            self.last_heartbeat = now
            status = self.record.status() or {}
            self.record.events.heartbeat(pid=os.getpid(), stage=status.get("stage"), progress=status.get("progress"))
        raise_if_stopped()
        if self.called_off.is_set():
            raise Failure("stopped", "the job called off the work beside its words")
        if now > self.deadline:
            limit = self.settings.job_time_limit_s
            self.record.events.emit(
                "guard", rule="time_limit", measured_s=round(limit + now - self.deadline), limit_s=limit
            )
            raise Failure("timeout", f"passed the {limit} s job limit")

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.check()
            time.sleep(min(1, left))

    def wait_for_headroom(self) -> None:
        began = time.monotonic()
        waited_for = None
        disk_since = None
        while problem := headroom_problem(self.settings):
            if problem != waited_for:
                self.record.events.emit("guard", rule="headroom", waiting_for=problem)
                waited_for = problem
            now = time.monotonic()
            if disk := disk_problem(self.settings):
                disk_since = now if disk_since is None else disk_since
                if now - disk_since >= self.settings.disk_wait_s:
                    raise Failure("no_headroom", f"{disk} after {self.settings.disk_wait_s} s of waiting for it")
            else:
                disk_since = None
            try:
                self.sleep(10)
            except Failure as f:
                if f.reason == "timeout":
                    raise Failure("no_headroom", problem) from f
                raise
        if waited_for:
            self.record.events.emit("guard", rule="headroom", cleared=True, waited_s=round(time.monotonic() - began, 1))

    def run(
        self,
        cmd: list[str | Path],
        log: Path,
        memory_limit_mb: int | None = None,
        limit_s: float | None = None,
        watch: Callable[[], bool] | None = None,
        secret_out: bool = False,
    ) -> Result:
        memory_limit = (self.settings.memory_limit_mb if memory_limit_mb is None else memory_limit_mb) * MB
        tool = Path(cmd[0]).name
        began = time.monotonic()
        child = {"boot": machine.boot(), "worker": os.getpid(), "worker_started": _started(os.getpid())}
        # A file with no name is gone the moment its last holder dies, also on a kill.
        with (
            tempfile.TemporaryFile() if secret_out else log.with_suffix(".out").open("w+b") as o,
            log.with_suffix(".err").open("w+b") as e,
            contextlib.closing(select.kqueue()) as exited_wakes,
            self.peaks.running(self.slot),
        ):
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=o,
                    stderr=e,
                    pass_fds=(self.turn_fd,),
                    start_new_session=True,
                )
            except FileNotFoundError as error:
                raise not_set_up(cmd[0]) from error
            peak = 0
            recorded = [proc.pid]
            ended_by_watch = False
            measured = 0
            try:
                try:
                    exit_event = select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT, select.KQ_NOTE_EXIT
                    exited_wakes.control([select.kevent(proc.pid, *exit_event)], 0)
                except ProcessLookupError:
                    # kqueue refuses a process once its exit has begun, before waitid can see the exit (xnu
                    # kern_exit.c: proc_prepareexit hides it from proc_find, proc_exit makes it a zombie later).
                    os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
                leader = {"pid": proc.pid, "started": _started(proc.pid)}
                child |= leader
                write_json(machine.child_file(self.slot), child | {"members": [leader]})
                while True:
                    self.check()
                    if limit_s is not None and time.monotonic() - began > limit_s:
                        self.record.events.emit("guard", rule="tool_time_limit", tool=tool, limit_s=round(limit_s))
                        raise Failure("tool_timeout", f"{tool} passed its {round(limit_s)} s limit")
                    watch_says_end = watch is not None and watch()
                    # WNOWAIT leaves the exited process readable, so a short run's peak is not lost.
                    exited = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    members = sorted(_members(proc.pid))
                    if members != recorded:
                        recorded = members
                        alive = [{"pid": pid, "started": at} for pid in members if (at := _start_time(pid)) is not None]
                        write_json(machine.child_file(self.slot), child | {"members": alive})
                    peak = max(peak, peak_footprint(proc.pid), summed_peaks(members))
                    measured = max(measured, self.peaks.together(self.slot, peak))
                    if exited or measured > memory_limit:
                        break
                    if watch_says_end:
                        ended_by_watch = True
                        break
                    if exited_wakes.control(None, 1, SAMPLE_S):
                        # NOTE_EXIT fires before the exit is waitable, and the next sample is SAMPLE_S away.
                        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
            finally:
                # The last sample, as the kill finds the tool: it can grow after the loop's.
                peak = max(peak, summed_peaks(recorded))
                # Before the wait, while the unreaped pid still names the group: what the step started dies with it.
                _kill_group(proc.pid)
                measured = max(measured, self.peaks.together(self.slot, peak))
                _, waited, used = os.wait4(proc.pid, 0)
                proc.returncode = os.waitstatus_to_exitcode(waited)
                machine.child_file(self.slot).unlink(missing_ok=True)
                # Over the limit is the job's failure, whatever else was ending the run: a stop hides no overlap.
                if measured > memory_limit:
                    beside = measured != peak
                    self.record.events.emit(
                        "guard",
                        rule="memory_limit",
                        tool=tool,
                        measured_mb=measured // MB,
                        limit_mb=memory_limit // MB,
                        **({"together": True} if beside else {}),
                    )
                    named = f"{tool} and the tool beside it" if beside else tool
                    raise Failure("memory", f"{named} reached {measured // MB} MB, limit {memory_limit // MB} MB")
            said, complained = _read_back(o), _read_back(e)
        self.record.events.emit(
            "tool",
            label=log.stem,
            tool=tool,
            code=proc.returncode,
            wall_s=round(time.monotonic() - began, 2),
            cpu_s=round(used.ru_utime + used.ru_stime, 2),
            peak_mb=peak // MB,
            limit_mb=memory_limit // MB,
            **({"stage": self.stage} if self.stage else {}),
            **({"ended_by_watch": True} if ended_by_watch else {}),
        )
        return Result(proc.returncode, said, complained, peak, ended_by_watch)
