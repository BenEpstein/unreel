import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from functools import cache
from importlib import metadata
from pathlib import Path
from typing import Any, Literal, get_args

from .store import Failure, held, is_locked, try_lock

FOLDER = Path("~/.local/share/unreel").expanduser()
_CHECKOUT = Path(__file__).resolve().parents[2]
_SYSCTL = "/usr/sbin/sysctl"
_SWAP_USED = re.compile(r"used = ([\d.]+)M")
_READ_TIMEOUT_S = 5

Kind = Literal["waiting", "job", "benchmark"]
_RUN_FILE = re.compile(rf"({'|'.join(get_args(Kind))})-(\d+)-[0-9a-f]{{8}}\.json")
_skipped: set[Path] = set()
_STOP_ASKED = threading.Event()


@cache
def boot() -> str:
    return subprocess.check_output([_SYSCTL, "-n", "kern.bootsessionuuid"], text=True, timeout=_READ_TIMEOUT_S).strip()


def turn_file() -> Path:
    return FOLDER / ".lock"


def instagram_stamp() -> Path:
    return FOLDER / ".instagram-last"


def admit_file() -> Path:
    return FOLDER / ".admit"


def admitting() -> AbstractContextManager[None]:
    return held(admit_file())


def block_stamp() -> Path:
    return FOLDER / ".blocked"


def child_file(slot: int = 0) -> Path:
    return FOLDER / (".child" if slot == 0 else f".child-{slot}")


def runs_folder() -> Path:
    return FOLDER / "runs"


@contextmanager
def announce(kind: Kind, library: Path, **plan: Any) -> Iterator[None]:
    folder = runs_folder()
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{kind}-{os.getpid()}-{secrets.token_hex(4)}.json"
    writing = file.with_suffix(".writing")
    fd = os.open(writing, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    since = datetime.now().astimezone().isoformat(timespec="seconds")
    run = {"kind": kind, "library": str(library), "checkout": _where(), "since": since, **plan}
    os.write(fd, json.dumps(run, ensure_ascii=False).encode())
    writing.rename(file)
    try:
        yield
    finally:
        file.unlink(missing_ok=True)
        os.close(fd)


def alive_runs(*kinds: Kind) -> list[dict[str, Any]]:
    alive: list[tuple[int, dict[str, Any]]] = []
    for file in runs_folder().glob("*.json"):
        if (name := _RUN_FILE.fullmatch(file.name)) is None:
            if file not in _skipped:
                _skipped.add(file)
                print(f"unreel: skipped {file}, not a run file unreel writes: remove it", file=sys.stderr)
            continue
        kind, pid = name[1], int(name[2])
        if kind not in kinds:
            continue
        try:
            fd = os.open(file, os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            file.unlink(missing_ok=True)
        except BlockingIOError:
            # announce writes a run file once, so its mtime is when the run came in.
            written = os.fstat(fd)
            alive.append((written.st_mtime_ns, json.loads(os.read(fd, written.st_size)) | {"pid": pid}))
        finally:
            os.close(fd)
    return [run for _, run in sorted(alive, key=lambda pair: pair[0])]


def holder() -> str | None:
    for turn in alive_runs("job"):
        return f"job {turn['id']} from {Path(turn['checkout']).name} holds the machine since {turn['since']}"
    for run in alive_runs("benchmark"):
        return f"a benchmark is alive, started from {Path(run['checkout']).name}"
    if is_locked(turn_file()):
        return "a job starting, setup or a repo tool holds the turn"
    return None


def take_turn(refused: str, then: str) -> int:
    """The turn now, for a command that never waits for it: a benchmark and a save that waits for the turn go first."""
    from .model.guard import kill_orphans

    waiting: list[dict[str, Any]] = []
    if (lock := try_lock(turn_file())) is not None:
        for found in kill_orphans():
            print(f"unreel: guard {json.dumps(found)}", file=sys.stderr)
        # A save is being admitted until its worker announces that it waits.
        with admitting():
            waiting = alive_runs("waiting")
            if not waiting and not alive_runs("benchmark"):
                return lock
        os.close(lock)
    waits = (f"job {run['id']} waits its turn" for run in waiting)
    raise SystemExit(f"{refused}: {holder() or next(waits, 'another command took the turn first')}. {then}")


def in_checkout() -> bool:
    return (_CHECKOUT / ".git").exists()


def _where() -> str:
    return str(_CHECKOUT) if in_checkout() else "installed"


def free_disk(path: Path) -> int:
    return shutil.disk_usage(next(folder for folder in (path, *path.parents) if folder.exists())).free


def command() -> Path:
    """The worker runs as `python -m unreel`, so `sys.argv[0]` is not a command anyone can call.

    A link on PATH to this same install is named first: it outlives an upgrade that moves the install."""
    installed = Path(sys.executable).parent / "unreel"
    on_path = shutil.which("unreel")
    if on_path and Path(on_path).resolve() == installed.resolve():
        return Path(on_path).absolute()
    return installed


def uv_tool(command: str) -> str | None:
    """uv, when this unreel is a `uv tool install`; None when it runs from a checkout."""
    if not (Path(sys.prefix) / "uv-receipt.toml").exists():
        return None
    if (uv := shutil.which("uv")) is None:
        raise SystemExit(f"{command} refused: uv is not on PATH")
    return uv


def _installed_from() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(metadata.distribution("unreel").read_text("direct_url.json") or "{}")
    return found


def git_commit() -> str | None:
    installed_from = _installed_from()
    return installed_from["vcs_info"]["commit_id"][:12] if "vcs_info" in installed_from else None


def version() -> str:
    package = metadata.distribution("unreel")
    if in_checkout():
        describe = [
            "/usr/bin/git",
            "-C",
            str(_CHECKOUT),
            "describe",
            "--always",
            "--dirty=.dirty",
            "--abbrev=12",
            "--exclude=*",
        ]
        build = subprocess.check_output(describe, text=True, timeout=_READ_TIMEOUT_S, stderr=subprocess.DEVNULL).strip()
    else:
        if "dir_info" in _installed_from():
            raise SystemExit(
                "this unreel was installed from a folder, so its commit is unknown: install it as the README says"
            )
        build = git_commit() or ""
    return f"{package.version}+{build}" if build else package.version


def memory() -> dict[str, int]:
    names = ["vm.page_free_count", "vm.page_speculative_count", "hw.pagesize"]
    free, speculative, page = (
        int(value) for value in subprocess.check_output([_SYSCTL, "-n", *names], timeout=_READ_TIMEOUT_S).split()
    )
    swap = subprocess.check_output([_SYSCTL, "-n", "vm.swapusage"], text=True, timeout=_READ_TIMEOUT_S)
    used = _SWAP_USED.search(swap)
    if used is None:
        raise RuntimeError(f"cannot read swap from sysctl: {swap!r}")
    return {"free_mb": (free + speculative) * page // (1024 * 1024), "swap_used_mb": round(float(used[1]))}


def unwind_on_sigterm() -> None:
    def unwind(*_: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        sys.exit(143)

    signal.signal(signal.SIGTERM, unwind)


def lower_priority_to(niceness: int) -> None:
    # os.nice adds, and macOS libc caps the sum at 19, so at 20 it asks for a higher priority and is refused.
    if os.getpriority(os.PRIO_PROCESS, 0) < niceness:
        os.setpriority(os.PRIO_PROCESS, 0, niceness)


def stop_on_sigterm() -> None:
    signal.signal(signal.SIGTERM, lambda *_: _STOP_ASKED.set())


def raise_if_stopped() -> None:
    if _STOP_ASKED.is_set():
        raise Failure("stopped", "`unreel stop` ended it")
