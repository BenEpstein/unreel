import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any


class EventLog:
    def __init__(self, id: str, record_file: Path, library_file: Path) -> None:
        self.id = id
        self.record_file = record_file
        self.library_file = library_file

    def emit(self, event: str, **fields: Any) -> None:
        line = _line(self.id, event, fields)
        append(self.record_file, line)
        append(self.library_file, line)

    def heartbeat(self, **fields: Any) -> None:
        append(self.library_file, _line(self.id, "heartbeat", fields))


def emit_without_record(library_file: Path, event: str, **fields: Any) -> None:
    library_file.parent.mkdir(parents=True, exist_ok=True)
    append(library_file, _line(None, event, fields))


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _line(id: str | None, event: str, fields: dict[str, Any]) -> bytes:
    row = {"ts": now(), "id": id, "event": event, **fields}
    return (json.dumps(row, ensure_ascii=False) + "\n").encode()


def append(path: Path, line: bytes) -> os.stat_result:
    # One O_APPEND write per line, so concurrent workers and callers never interleave.
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        if os.write(fd, line) != len(line):
            raise OSError(f"short write to {path}")
        return os.fstat(fd)
    finally:
        os.close(fd)


def last(path: Path, event: str) -> dict[str, Any] | None:
    if not path.exists():
        return None
    wanted = json.dumps({"event": event})[1:-1].encode()
    found: dict[str, Any] | None = None
    with path.open("rb") as file:
        for line in file:
            if wanted in line:
                found = json.loads(line)
    return found
