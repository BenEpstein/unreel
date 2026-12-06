import fcntl
import json
import os
import secrets
import sys
import time
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from . import settings as settings_module
from .events import append, now
from .settings import Settings
from .source import canonical_url, without_login

ROTATE_AT_BYTES = 5_000_000
ERROR_CHARS = 500
CALLER = "UNREEL_CALLER"

Via = Literal["cli", "mcp", "door"]
Log = Literal["audit", "library", "door", "funnel"]
Outcome = Literal["answered", "refused", "failed"]


@dataclass(frozen=True)
class Caller:
    via: Via = "cli"
    device: str | None = None
    agent: str | None = None
    under: str | None = None


@dataclass
class Action:
    caller: Caller
    command: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    call: str = field(default_factory=lambda: secrets.token_hex(4))
    began: float = field(default_factory=time.monotonic)
    record: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    file: Path | None = None
    logged: bool = True

    def end(self, outcome: Outcome, error: str | None = None, exit: int | None = None) -> None:
        if not self.logged:
            return
        try:
            self._write(outcome, error, exit)
        except (OSError, SystemExit) as failed:
            print(f"unreel: the audit line of {self.command} was not written: {failed}", file=sys.stderr)

    def _write(self, outcome: Outcome, error: str | None, exit: int | None) -> None:
        write(
            self.file or log_file(settings_module.load()),
            {
                "ts": now(),
                "call": self.call,
                **asdict(self.caller),
                "command": self.command,
                "args": self.args,
                "record": self.record,
                "outcome": outcome,
                "exit": exit,
                "error": error and error[:ERROR_CHARS],
                "result": self.result,
                "ms": round((time.monotonic() - self.began) * 1000),
            },
        )

    def end_by_exit(self, stop: SystemExit) -> None:
        if isinstance(stop.code, str):
            self.end("refused", stop.code, 1)
        elif stop.code:
            self.end("refused", f"exit {stop.code}", stop.code)
        else:
            self.end("answered", None, 0)


CURRENT: ContextVar[Action | None] = ContextVar("action", default=None)


def parent() -> Caller:
    said = os.environ.get(CALLER)
    return Caller(**json.loads(said)) if said else Caller()


def kept(arguments: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {
        name: _shown(value) if isinstance(value, str) else value for name, value in arguments.items() if name in names
    }


def _shown(value: str) -> str:
    if "://" not in value:
        return value
    try:
        return canonical_url(value)
    except SystemExit:
        return without_login(value)


def note(record: str | None = None, **result: Any) -> None:
    if (action := CURRENT.get()) is None:
        return
    action.record = record or action.record
    action.result |= result


def current_call() -> str | None:
    action = CURRENT.get()
    return action.call if action else None


def child_environment() -> dict[str, str] | None:
    if (action := CURRENT.get()) is None:
        return None
    return {**os.environ, CALLER: json.dumps(asdict(replace(action.caller, under=action.call)))}


def log_file(settings: Settings) -> Path:
    return settings.library / "audit.jsonl"


def older(file: Path) -> Path:
    return file.with_suffix(".1.jsonl")


def write(file: Path, row: dict[str, Any]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    written = append(file, (json.dumps(row, ensure_ascii=False, default=str) + "\n").encode())
    if written.st_size > ROTATE_AT_BYTES:
        _rotate_unless_rotated(file, written.st_ino)


def _rotate_unless_rotated(file: Path, written: int) -> None:
    folder = os.open(file.parent, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        if file.exists() and file.stat().st_ino == written:
            file.replace(older(file))
    finally:
        os.close(folder)


@dataclass(frozen=True)
class Filter:
    start: datetime | None
    via: Via | None
    device: str | None
    command: str | None
    record: str | None
    errors: bool

    def keeps(self, row: dict[str, Any]) -> bool:
        return (
            (self.start is None or datetime.fromisoformat(row["ts"]) >= self.start)
            and self.via in (None, row["via"])
            and self.device in (None, row["device"])
            and self.command in (None, row["command"])
            and self.record in (None, row["record"])
            and not (self.errors and row["outcome"] == "answered")
        )


def read(file: Path, wanted: Filter, last: int) -> list[dict[str, Any]]:
    return [row for row in _rows(file) if wanted.keeps(row)][-last:]


def _rows(file: Path) -> Iterator[dict[str, Any]]:
    for path in (older(file), file):
        if path.exists():
            with path.open("rb") as lines:
                yield from map(json.loads, lines)
