import contextlib
import os
import shutil
import signal
import subprocess
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from time import sleep
from typing import Any

from . import fetch, machine
from . import settings as settings_module
from .events import emit_without_record
from .machine import raise_if_stopped
from .model import screen, words
from .model.guard import GB, Job, kill_orphans
from .settings import Settings
from .source import Source
from .store import CAPTIONS_FAILED, Failure, Record, forget_unread, is_locked, records, try_lock, write_json

NO_AUDIO = "no audio track"
STOP_WAIT_S = 120
ARTICLE_CUT = "an X Article is read only to its title, opening and cover: the rest needs a login"
NOT_SAID: dict[screen.PrintedKind, str] = {"image": "an image", "pdf": "a PDF"}


def work(settings: Settings, id: str, device: str | None = None) -> None:
    record = Record(settings, id)
    machine.lower_priority_to(settings_module.NICENESS)
    machine.stop_on_sigterm()
    began = time.monotonic()
    status = record.status()
    assert status is not None
    source = Source(id, status["source"]["kind"], status["source"]["ref"])
    version = _read_machine(record, lambda: {"version": machine.version()})
    record.events.emit(
        "worker_start",
        pid=os.getpid(),
        attempt=status["attempts"],
        **version,
        settings_changed=settings_module.changed(settings),
    )
    try:
        with machine.announce("waiting", settings.library, id=id, device=device):
            turn_fd = wait_for_turn(record)
        record.events.emit(
            "worker_turn",
            waited_s=round(time.monotonic() - began, 1),
            **_read_machine(record, machine.memory),
        )
        with machine.announce("job", settings.library, id=id):
            # A job killed outright leaves its cookie, and holding the turn, no other job of the library needs one.
            fetch.forget_page_cookies(settings.scratch)
            forget_unread(settings)
            _pipeline(Job(record, time.monotonic() + settings.job_time_limit_s, turn_fd), source)
    except Failure as failure:
        record.fail(failure)
    except Exception as error:
        record.events.emit("traceback", text=traceback.format_exc()[-4000:])
        record.fail(Failure("internal_error", f"{type(error).__name__}: {error}"))
        raise
    finally:
        fetch.forget_page_cookie(record.scratch)
        state = (record.status() or {}).get("state")
        record.events.emit("worker_end", state=state, duration_s=round(time.monotonic() - began, 1))


def _read_machine(record: Record, read: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return read()
    # machine.version ends a command with SystemExit when unreel was installed from a folder. A job goes on without it.
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, SystemExit) as error:
        record.events.emit("machine_read_failed", detail=f"{type(error).__name__}: {error}"[:300])
        return {}


def wait_for_turn(record: Record) -> int:
    settings = record.settings
    live = settings_module.live().library

    def live_save() -> dict[str, Any] | None:
        if settings.library == live:
            return None
        return next((run for run in machine.alive_runs("waiting") if run["library"] == str(live)), None)

    behind = reported = None
    while True:
        raise_if_stopped()
        save = live_save()
        fd = try_lock(machine.turn_file()) if save is None else None
        # A live save can announce itself between the look and the lock, and would wait behind this whole job.
        if fd is not None and (save := live_save()) is not None:
            os.close(fd)
            fd = None
        if save is not None and save["id"] != behind:
            behind = save["id"]
            record.events.emit("guard", rule="live_first", behind=behind)
        # Also once the turn is ours: a process a tool started without the turn's fd outlives a killed worker
        # and leaves the turn free.
        if (found := kill_orphans()) and found != reported:
            reported = found
            for orphan in found:
                record.events.emit("guard", **orphan)
        if fd is not None:
            return fd
        sleep(1)


def stop(settings: Settings) -> list[dict[str, Any]]:
    libraries = {str(settings.library)}
    if settings.library == settings_module.live().library:
        libraries.add(str(settings.benchmark_library))

    def ours(run: dict[str, Any]) -> bool:
        return bool(run["library"] in libraries and run["pid"] != os.getpid())

    signalled: dict[int, dict[str, Any]] = {}
    deadline = time.monotonic() + STOP_WAIT_S
    while True:
        alive = [run for run in machine.alive_runs("waiting", "job", "benchmark") if ours(run)]
        locked = [r.id for r in records(settings) if r.status_file.exists() and is_locked(r.lock_file)]
        if not alive and not locked:
            break
        for run in alive:
            if run["pid"] not in signalled:
                signalled[run["pid"]] = {key: run.get(key) for key in ("kind", "library", "id")}
                with contextlib.suppress(ProcessLookupError):
                    os.kill(run["pid"], signal.SIGTERM)
        if time.monotonic() > deadline:  # untestable: the clock never lands on the deadline exactly
            raise SystemExit(f"still alive {STOP_WAIT_S} s after `unreel stop`: {alive}, records locked: {locked}")
        sleep(0.2)
    for found in kill_orphans():
        emit_without_record(settings.library_log, "guard", **found)
    return list(signalled.values())


def _cap_scratch(record: Record) -> None:
    scratch = record.settings.scratch
    used = sum(f.stat().st_size for f in scratch.rglob("*") if f.is_file())
    if used > record.settings.scratch_cap_gb * GB:
        dropped = [folder for folder in scratch.iterdir() if folder.is_dir() and folder != record.scratch]
        for folder in dropped:
            shutil.rmtree(folder)
        record.events.emit(
            "guard",
            rule="scratch_cap",
            used_bytes=used,
            limit_bytes=record.settings.scratch_cap_gb * GB,
            dropped=[f.name for f in dropped],
        )


def _captions_or_media(job: Job, found: dict[str, Any], lang: str | None) -> Path | None:
    record = job.record
    captions_file = record.chunks / "captions.json"
    if captions_file.exists():
        return None
    if not any(record.chunks.iterdir()):
        track = words.caption_track(found, lang)
        record.events.emit(
            "captions_choice",
            track=track and track[0],
            automatic=track and track[1],
            wanted=lang or found.get("language"),
            manual_tracks=sorted(found.get("subtitles") or {}),
            automatic_tracks=len(found.get("automatic_captions") or {}),
        )
        if track:
            try:
                lines = fetch.captions(job, record.scratch, track)
            except Failure as failure:
                if failure.reason != "captions_failed":
                    raise
                record.events.emit("captions_failed", track=track[0], detail=failure.detail)
                record.add_gap(f"{CAPTIONS_FAILED}: {failure.detail}")
            else:
                write_json(captions_file, {"source": "captions", "lang": track[0], "lines": lines})
                record.events.emit("captions_saved", track=track[0], lines=len(lines))
                record.replace_gaps("captions", [])
                return None
    media = fetch.media(job, record.scratch, words.download_format(fetch.page_site(found)))
    record.events.emit("media_saved", file=media.name, bytes=media.stat().st_size)
    return media


def _unheard(items: list[dict[str, Any]]) -> str | None:
    if not any(map(fetch.is_video, items)):
        return f"{NO_AUDIO}: a post with no video"
    if not (unheard := [n for n, item in enumerate(items, 1) if fetch.is_video(item) and not fetch.has_video(item)]):
        return None
    named = f"item{'s' if len(unheard) > 1 else ''} {', '.join(map(str, unheard))}"
    return f"{NO_AUDIO}: the videos of a carousel are not heard, only their covers read: {named}"


def _hear_item(job: Job, found: dict[str, Any], item: int, lang: str | None) -> None:
    record = job.record
    media = fetch.media(job, record.scratch, words.download_format(fetch.page_site(found)), item)
    record.events.emit("media_saved", file=media.name, bytes=media.stat().st_size)
    probed = words.probe(job, media, record.scratch)
    if probed.has_audio:
        words.transcribe(job, media, probed.duration, lang, item=item)
    else:
        record.add_gap(f"{NO_AUDIO}: the video of item {item}")


def _pipeline(job: Job, source: Source) -> None:
    record = job.record
    status = record.status()
    assert status is not None
    lang: str | None = status["lang"]

    job.check()
    record.scratch.mkdir(parents=True, exist_ok=True)
    record.chunks.mkdir(exist_ok=True)
    _cap_scratch(record)
    job.wait_for_headroom()

    rereading = status.get("reread")
    metadata: dict[str, Any] = rereading["metadata"] if rereading else {}
    found: dict[str, Any] = {}
    if source.kind == "file":
        file = Path(source.ref)
        printed = screen.printed(file)
        metadata = {
            **metadata,
            "title": file.stem,
            "path": source.ref,
            "bytes": file.stat().st_size,
            "source_type": "file",
        }
    else:
        with record.stage("fetch"):
            found = fetch.info(job, source.ref, record.scratch)
            if (said := found.get("duration")) is not None:
                words.refuse_too_long(job, said, "the link")
            metadata = {**metadata, **fetch.metadata(found)}
            if not rereading:
                write_json(record.metadata_file, metadata)
            if printed := screen.direct_printed(job, found):
                metadata["source_type"] = printed.kind

    metadata_text = " ".join(str(metadata.get(key) or "") for key in ("title", "description"))
    beside = screen.Beside(job, source, found, metadata_text)
    try:
        with record.stage("words"):
            if rereading:
                record.events.emit("words_kept")
                media = None
            elif (items := fetch.post_items(found)) is not None:
                for item in fetch.played(items):
                    _hear_item(job, found, item, lang)
                if unheard := _unheard(items):
                    record.add_gap(unheard)
                media = None
            elif printed:
                record.add_gap(f"{NO_AUDIO}: {NOT_SAID[printed.kind]}")
                media = None
            else:
                media = Path(source.ref) if source.kind == "file" else _captions_or_media(job, found, lang)
            if found.get(fetch.X_ARTICLE):
                record.add_gap(ARTICLE_CUT)
            if media:
                probed = words.probe(job, media, record.scratch)
                metadata.setdefault("duration", probed.duration)
                if probed.has_audio:
                    words.transcribe(job, media, probed.duration, lang, beside.language_known)
                else:
                    record.add_gap(NO_AUDIO)

        with record.stage("screen"):
            metadata["screen"] = screen.stage(job, source, found, metadata_text, beside, printed=printed)
    finally:
        beside.call_off()

    with record.stage("record"):
        lines = words.write(record, metadata)
        shutil.rmtree(record.scratch)
        record.events.emit(
            "record_written",
            lines=lines,
            transcript_bytes=record.transcript_file.stat().st_size,
            screen_bytes=record.screen_file.stat().st_size,
        )
        record.update(state="done", progress=None, **({"reread": None} if rereading else {}))
