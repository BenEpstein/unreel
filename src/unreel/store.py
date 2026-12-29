import fcntl
import json
import os
import re
import shutil
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, NamedTuple

from .events import EventLog
from .settings import FOREVER, Settings
from .source import Source

Status = dict[str, Any]
State = Literal["running", "done", "failed", "forgotten"]
Forgetter = Literal["forget", "keep_days"]
Forgetting = Literal["forgot", "busy", "kept"]
DAY_S = 24 * 3600
KEPT_WHEN_FORGOTTEN = ("id", "source", "lang", "attempts", "error", "stage", "updated")
Reason = Literal[
    "blocked",
    "captions_failed",
    "chunk_layout",
    "crashed",
    "dead",
    "dead_or_blocked",
    "fetch_error",
    "internal_error",
    "leads_elsewhere",
    "memory",
    "no_headroom",
    "no_video",
    "not_set_up",
    "ocr_error",
    "private_address",
    "restricted",
    "tool_timeout",
    "stopped",
    "timeout",
    "too_large",
    "unreadable_media",
    "unsupported",
    "whisper_error",
]


Fault = Literal["source", "site", "machine", "guard", "stop"]


class Trait(NamedTuple):
    fault: Fault
    fetch_answer: bool = False


REASONS: dict[Reason, Trait] = {
    "blocked": Trait("site", fetch_answer=True),
    "captions_failed": Trait("site"),
    "chunk_layout": Trait("machine"),
    "crashed": Trait("machine"),
    "dead": Trait("source", fetch_answer=True),
    "dead_or_blocked": Trait("site", fetch_answer=True),
    "fetch_error": Trait("site", fetch_answer=True),
    "internal_error": Trait("machine"),
    "leads_elsewhere": Trait("source", fetch_answer=True),
    "memory": Trait("guard"),
    "no_headroom": Trait("guard"),
    "no_video": Trait("source", fetch_answer=True),
    "not_set_up": Trait("machine"),
    "ocr_error": Trait("machine"),
    "private_address": Trait("source", fetch_answer=True),
    "restricted": Trait("source", fetch_answer=True),
    "tool_timeout": Trait("machine"),
    "stopped": Trait("stop"),
    "timeout": Trait("guard"),
    "too_large": Trait("source", fetch_answer=True),
    "unreadable_media": Trait("source"),
    "unsupported": Trait("source", fetch_answer=True),
    "whisper_error": Trait("machine"),
}
SCREEN_NOT_READ = "screen not read"
CAPTIONS_FAILED = "captions exist but did not download, used Whisper"
GARBLED = "characters came out of Whisper as broken UTF-8"
SUSPECT = "suspect: "
GapKind = Literal["screen", "captions", "garbled", "suspect"]
IS_KIND: dict[GapKind, Callable[[str], bool]] = {
    "screen": lambda gap: gap.startswith(SCREEN_NOT_READ),
    "captions": lambda gap: gap.startswith(CAPTIONS_FAILED),
    "garbled": lambda gap: gap.endswith(GARBLED),
    "suspect": lambda gap: gap.startswith(SUSPECT),
}


DETAIL_CHARS = 500


class Failure(Exception):
    def __init__(self, reason: Reason, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason: Reason = reason
        self.detail = detail[:DETAIL_CHARS]


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    write_atomic(path, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def write_json(path: Path, value: Any) -> None:
    write_atomic(path, json.dumps(value, ensure_ascii=False, indent=1))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text())


def parse_jsonl(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.split("\n") if line]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return parse_jsonl(path.read_text())


def fold(text: str) -> str:
    """Whisper puts invisible direction marks and punctuation inside Hebrew text, so neither may block a match."""
    bare = "".join(
        c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) not in ("Mn", "Cf")
    )
    return " ".join(re.findall(r"\w+", bare))


def _without(gaps: list[str], kind: GapKind) -> list[str]:
    return [gap for gap in gaps if not IS_KIND[kind](gap)]


def suspect_notes(status: Status) -> list[str]:
    return [gap.removeprefix(SUSPECT) for gap in status["gaps"] if gap.startswith(SUSPECT)]


def try_lock(path: Path) -> int | None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


@contextmanager
def held(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def is_locked(path: Path) -> bool:
    fd = try_lock(path)
    if fd is None:
        return True
    os.close(fd)
    return False


class Record:
    def __init__(self, settings: Settings, id: str) -> None:
        self.settings = settings
        self.id = id
        self.folder = settings.library / id
        self.chunks = self.folder / "chunks"
        self.scratch = settings.scratch / id
        self.staged_pictures = self.scratch / "pictures"
        self.lock_file = self.folder / ".lock"
        self.status_file = self.folder / "status.json"
        self.metadata_file = self.folder / "metadata.json"
        self.transcript_file = self.folder / "transcript.jsonl"
        self.screen_file = self.folder / "screen.jsonl"
        self.pictures = self.folder / "pictures"
        self.worker_log = self.folder / "worker.log"
        self.read_stamp = self.folder / ".read"
        self.events = EventLog(id, self.folder / "log.jsonl", settings.library_log)
        self._writing = threading.RLock()

    def status(self) -> Status | None:
        return read_json(self.status_file) if self.status_file.exists() else None

    def metadata(self) -> dict[str, Any]:
        return read_json(self.metadata_file) if self.metadata_file.exists() else {}

    def update(self, **changes: Any) -> Status:
        with self._writing:
            status = {**(self.status() or {"id": self.id}), **changes, "updated": _now()}
            write_json(self.status_file, status)
            return status

    def _gaps(self) -> list[str]:
        status = self.status()
        assert status is not None
        gaps: list[str] = status["gaps"]
        return gaps

    def add_gap(self, note: str) -> None:
        self.events.emit("gap", note=note)
        with self._writing:
            gaps = self._gaps()
            if note not in gaps:
                self.update(gaps=[*gaps, note])

    def replace_gaps(self, kind: GapKind, notes: list[str]) -> None:
        with self._writing:
            gaps = self._gaps()
            if (replaced := [*_without(gaps, kind), *notes]) != gaps:
                self.update(gaps=replaced)

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        self.update(stage=name, progress=None)
        self.events.emit("stage_start", stage=name)
        began = time.monotonic()
        outcome = "failed"
        try:
            yield
            outcome = "ok"
        finally:
            self.events.emit("stage_end", stage=name, outcome=outcome, duration_s=round(time.monotonic() - began, 2))

    def fail(self, failure: Failure) -> Status:
        status = self.status()
        assert status is not None
        if before := status.get("reread"):
            return self._restore_before_reread(before, failure)
        error = {"reason": failure.reason, "detail": failure.detail}
        self.events.emit(
            "failure", stage=status.get("stage"), progress=status.get("progress"), attempts=status["attempts"], **error
        )
        if REASONS[failure.reason].fault == "source" and self.scratch.exists():
            shutil.rmtree(self.scratch)
        return self.update(state="failed", error=error)

    def crash(self) -> Status:
        log = self.worker_log
        said = log.read_text(errors="replace").strip()[-300:] if log.exists() else ""
        return self.fail(
            Failure("crashed", f"the worker died. worker.log ends with: {said}" if said else "the worker died")
        )

    def fail_if_worker_died(self) -> Status | None:
        status = self.status()
        if status is None or status["state"] != "running" or (lock := try_lock(self.lock_file)) is None:
            return status
        try:
            status = self.status()
            assert status is not None
            return self.crash() if status["state"] == "running" else status
        finally:
            os.close(lock)

    def _restore_before_reread(self, before: dict[str, Any], failure: Failure) -> Status:
        self.events.emit("reread_failed", reason=failure.reason, detail=failure.detail)
        write_json(self.metadata_file, before["metadata"])
        if self.scratch.exists():
            shutil.rmtree(self.scratch)
        gaps = [*before["gaps"], f"{SCREEN_NOT_READ} again, {failure.reason}: {failure.detail}"]
        return self.update(state="done", stage="record", progress=None, screen=before["screen"], gaps=gaps, reread=None)

    def _content(self) -> tuple[Path, ...]:
        return self.metadata_file, self.transcript_file, self.screen_file, self.pictures, self.chunks, self.scratch

    def is_forgotten(self, status: Status) -> bool:
        return status["state"] == "forgotten" and not any(path.exists() for path in self._content())

    def delete_content(self) -> None:
        flags = self.settings.flags_file
        with held(self.settings.flags_lock):
            rows = read_jsonl(flags) if flags.exists() else []
            if (others := [row for row in rows if row["id"] != self.id]) != rows:
                write_jsonl(flags, others)
        for path in self._content():
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)

    def forget(self, by: Forgetter, read_before: float | None = None) -> Forgetting:
        if (lock := try_lock(self.lock_file)) is None:
            return "busy"
        try:
            status = self.status()
            assert status is not None
            if self.is_forgotten(status):
                return "kept"
            cut_short = status["state"] == "forgotten"
            if not cut_short and read_before is not None and self.read_stamp.stat().st_mtime >= read_before:
                return "kept"
            kept = {key: status[key] for key in KEPT_WHEN_FORGOTTEN}
            write_json(self.status_file, kept | {"state": "forgotten", "progress": None, "gaps": []})
            self.delete_content()
            self.events.emit("forgotten", by=by)
            return "forgot"
        finally:
            os.close(lock)

    def view(self) -> dict[str, Any]:
        status = self.fail_if_worker_died()
        assert status is not None
        return {
            "id": self.id,
            "state": status["state"],
            "stage": status["stage"],
            "progress": status["progress"],
            "error": status["error"],
            "attempts": status["attempts"],
            "metadata": self.metadata(),
            "folder": str(self.folder),
            "gaps": status["gaps"],
        }


def refuse_change(status: Status, lang: str | None, metadata: dict[str, Any]) -> None:
    if lang and lang != status["lang"] and not _heard_as(status, metadata, lang):
        started = f"lang {status['lang']}" if status["lang"] else "no lang, to detect its language"
        raise SystemExit(f"{status['id']} was started with {started}. Delete its folder to redo it with {lang}")


def _heard_as(status: Status, metadata: dict[str, Any], lang: str) -> bool:
    from .model.suspect import codes

    heard = metadata.get("transcript", {}).get("langs", [])
    return status["state"] == "done" and status["lang"] is None and all(codes(code) == codes(lang) for code in heard)


def admit(
    status: Status | None,
    source: Source,
    lang: str | None,
    reread_screen: bool = False,
    metadata: dict[str, Any] | None = None,
) -> tuple[str, Status | None]:
    if status is not None and status["state"] == "forgotten":
        status = None
    queued = {
        "state": "running",
        "stage": "queued",
        "progress": None,
        "error": None,
        "source": {"kind": source.kind, "ref": source.ref},
    }
    if status is None:
        if reread_screen:
            raise SystemExit(f"no record {source.id} yet: --reread-screen is for a finished record")
        return "new", {
            "id": source.id,
            **queued,
            "lang": lang,
            "attempts": 1,
            "gaps": [],
        }
    refuse_change(status, lang, metadata or {})
    if status["state"] == "running":
        return "crashed", None
    if reread_screen:
        if status["state"] != "done":
            raise SystemExit(f"{status['id']} is {status['state']}: --reread-screen is for a finished record")
        assert metadata is not None
        before = {"screen": status["screen"], "gaps": status["gaps"], "metadata": metadata}
        return "reread_screen", {
            **status,
            **queued,
            "attempts": 1,
            "screen": None,
            "gaps": _without(status["gaps"], "screen"),
            "reread": before,
        }
    if status["state"] == "done":
        return "already_done", None
    return "retry", {
        **status,
        **queued,
        "attempts": status["attempts"] + 1,
    }


def records(settings: Settings) -> Iterator[Record]:
    if not settings.library.exists():
        return
    for folder in sorted(settings.library.iterdir()):
        if folder.is_dir() and not folder.name.startswith("."):
            yield Record(settings, folder.name)


def not_forgotten(settings: Settings) -> Iterator[Record]:
    for record in records(settings):
        if (status := record.status()) is not None and not record.is_forgotten(status):
            yield record


def forget_unread(settings: Settings) -> list[str]:
    if settings.keep_days == FOREVER:
        return []
    oldest = time.time() - settings.keep_days * DAY_S
    forgot = []
    for record in not_forgotten(settings):
        if not record.read_stamp.exists():
            record.read_stamp.touch()
        elif record.forget("keep_days", read_before=oldest) == "forgot":
            forgot.append(record.id)
    return forgot


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
