import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from importlib import metadata
from itertools import groupby
from pathlib import Path
from time import sleep
from typing import Any, get_args

from . import audit, door_setup, funnel, job, machine, stats
from . import settings as settings_module
from .events import EventLog, emit_without_record, last
from .model import pins, words
from .model.guard import GB
from .model.screen import is_item, is_timed, item_of, place, start_of
from .settings import Settings
from .setup import choose, not_ready, setup
from .source import canonical_url, is_url, source_for, without_login
from .stats_help import STATS_HELP
from .store import (
    Record,
    State,
    admit,
    held,
    not_forgotten,
    read_jsonl,
    records,
    refuse_change,
    suspect_notes,
    try_lock,
)
from .uninstall import uninstall
from .update import update

LANGS = ["he", "en"]
STATUS_HELP = """\
Fields:
  worker          running while a job holds the turn. idle otherwise, also while setup holds it
  job             the running job: library, checkout, since, pid, id, stage, progress, source. null when idle
  runs            a benchmark run that holds the Mac
  waiting         the jobs waiting for the turn, in the order they came in: library, id, checkout, since
  free_disk_gb    free disk under the library
  last_heartbeat  when a job last reported, `at`, and `age_s`. A job reports every 30 s, so a large age during a job
                  means it died. null before any job
  door            off, or the door's `address`, its Serve `route` (ours, free, held by another route, or unknown and
                  why), `funnel_socket`, true while it listens for the Funnel node, `launch_agent`, loaded, not loaded,
                  or the other or gone plist launchd loaded it from, and the `program` it runs with `program_found`.
                  `setup --tailscale` turns it on, `--no-tailscale` turns it all off
  funnel          off, or the Funnel node, unreel's own tailnet node that lets the door in from the internet: its
                  `address`, `launch_agent`, `running`, false once it stopped for a person to act (its log says
                  why), `from`, the networks it lets in, `open_to_all` when one of them is every address, and
                  `built`, false when it runs an older build. `setup --tailscale --funnel` turns it on and starts it
                  again, `--no-funnel` turns it off
  cloud_clients   the cloud clients with a token for the door through Funnel. `unreel token <client>` makes one
  hebrew          on, or off and the command that turns it on
  missing         each file setup installs that is not there, or the Vision OCR tool when it is out of date, as
                  `tool`, and `install`, the command that installs it. Empty when setup is done
  records         records by state
  suspect         how many finished records a plain rule marked: `unreel list --suspect`
  flags           how many flags: `unreel flag --list`
  failures        failed records by reason, the most first
  version         a release as 0.1.0. An install from git or a checkout as 0.1.0+1a2b3c4d5e6f, the commit after the
                  +, and a checkout with changes ends in .dirty
  yt_dlp_version  the yt-dlp this install runs. `unreel update` brings the newest, and
                  refuses on an install from git, which keeps the version it was installed with
  paths           `command`, the unreel that runs: the link on PATH when it leads to this install, else the
                  install's own script. `settings`, `home` (the tools folder), `library`
"""
COMMANDS = [
    "show",
    "list",
    "log",
    "status",
    "stats",
    "settings",
    "flag",
    "forget",
    "stop",
    "setup",
    "update",
    "uninstall",
    "mcp",
    "token",
]
LOG_FILTERS = {
    "since": "--since",
    "via": "--via",
    "device": "--device",
    "only_command": "--command",
    "record": "--record",
    "errors": "--errors",
    "last": "--last",
}
FILTERS_OF: dict[audit.Log, tuple[str, ...]] = {
    "audit": tuple(LOG_FILTERS),
    "library": ("since", "last"),
    "door": ("last",),
    "funnel": ("last",),
}
LAST_ACTIONS = 50
WORKER_LOG_CHARS = 4000
AUDITED: dict[str, tuple[str, ...]] = {
    "read": ("source", "lang", "wait", "reread_screen", "device"),
    "show": ("source", "wait"),
    "list": ("state", "suspect", "last"),
    "log": ("source", "of", *LOG_FILTERS),
    "status": (),
    "stats": ("since", "by"),
    "settings": ("action", "name", "value"),
    "flag": ("source", "at", "list"),
    "forget": ("source", "all"),
    "stop": (),
    "setup": (
        "with_hebrew",
        "speech_model",
        "hebrew_speech_model",
        "screen_model",
        "hebrew_screen_model",
        "tailscale",
        "funnel",
        "turn_fd",
    ),
    "update": (),
    "uninstall": ("with_library",),
    "mcp": ("http", "launchd"),
    "token": ("name", "cancel"),
    "_work": ("id", "device"),
}


def request(
    settings: Settings,
    arg: str,
    lang: str | None,
    reread_screen: bool = False,
    device: str | None = None,
) -> Record:
    shown = without_login(arg)
    call = audit.current_call()
    try:
        shown = canonical_url(arg) if "://" in arg else arg
        if device is not None and not is_url(arg):
            raise SystemExit(f"refused {arg}: a read over the door, from {device}, takes a link, never a file")
        source = source_for(arg)
    except SystemExit as error:
        emit_without_record(
            settings.library_log, "request", source=shown, decision="refused", detail=str(error), call=call
        )
        raise
    audit.note(record=source.id)
    record = Record(settings, source.id)
    record.folder.mkdir(parents=True, exist_ok=True)
    while (lock := try_lock(record.lock_file)) is None:
        if (running := record.status()) is not None and running["state"] == "running":
            with _refused(record, shown, lang, call):
                refuse_change(running, lang, record.metadata())
            record.events.emit("request", source=shown, decision="already_running", call=call)
            return record
        sleep(0.05)
    try:
        previous = record.status()
        with machine.admitting():
            with _refused(record, shown, lang, call):
                label, status = admit(previous, source, lang, reread_screen, record.metadata())
                if status:
                    _refuse_past_caps(settings, shown, device)
            record.events.emit(
                "request",
                source=shown,
                lang=lang,
                decision=label,
                attempt=status and status["attempts"],
                previous_error=previous and previous["error"],
                call=call,
            )
            if status:
                if previous and previous["state"] == "forgotten":
                    record.delete_content()
                record.update(**status)
                _start_worker(record, lock, device)
            elif label == "crashed":
                record.crash()
    finally:
        os.close(lock)
    return record


@contextmanager
def _refused(record: Record, shown: str, lang: str | None, call: str | None) -> Iterator[None]:
    try:
        yield
    except SystemExit as error:
        record.events.emit("request", source=shown, lang=lang, decision="refused", detail=str(error), call=call)
        raise


def _refuse_past_caps(settings: Settings, shown: str, device: str | None) -> None:
    waiting = machine.alive_runs("waiting")
    if len(waiting) >= settings.max_waiting:
        raise SystemExit(
            f"refused {shown}: {len(waiting)} jobs wait their turn and max_waiting is {settings.max_waiting}. "
            "Send it again later"
        )
    if device is None:
        return
    # A worker of an install from before the door announces no device.
    theirs = sum(run.get("device") == device for run in waiting)
    if theirs >= settings.max_waiting_per_device:
        raise SystemExit(
            f"refused {shown}: {theirs} jobs from {device} wait their turn and max_waiting_per_device "
            f"is {settings.max_waiting_per_device}. Send it again later"
        )


def get(
    settings: Settings,
    arg: str,
    lang: str | None,
    wait: float,
    reread_screen: bool = False,
    device: str | None = None,
) -> int:
    record = request(settings, arg, lang, reread_screen, device)
    record.read_stamp.touch()
    view = _view_after_wait(record, wait)
    _print(view)
    return _ended(view)


def _view_after_wait(record: Record, wait: float) -> dict[str, Any]:
    deadline = time.monotonic() + wait
    while (view := record.view())["state"] == "running" and time.monotonic() < deadline:
        sleep(0.1)
    return view


def _ended(status: dict[str, Any]) -> int:
    audit.note(state=status["state"], reason=status["error"] and status["error"]["reason"])
    return 1 if status["state"] == "failed" else 0


def _start_worker(record: Record, record_lock: int, device: str | None) -> None:
    by = [] if device is None else [f"--device={device}"]
    with record.worker_log.open("ab") as log:
        worker = subprocess.Popen(
            [sys.executable, "-P", "-m", "unreel", "_work", record.id, *by],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            pass_fds=(record_lock,),
            env=audit.child_environment(),
        )
    # The cap counts the workers that announced themselves, so the next request waits until this one has.
    while worker.poll() is None and not any(
        run["id"] == record.id and run["library"] == str(record.settings.library)
        for run in machine.alive_runs("waiting", "job")
    ):
        sleep(0.05)


def listing(settings: Settings, state: str | None, suspect_only: bool, last: int | None = None) -> list[dict[str, Any]]:
    rows = []
    for record in records(settings):
        status = record.fail_if_worker_died()
        if not status or state not in (None, status["state"]):
            continue
        notes = suspect_notes(status)
        if notes or not suspect_only:
            rows.append(
                {
                    "id": record.id,
                    "state": status["state"],
                    "stage": status["stage"],
                    "error": status["error"],
                    "source": status["source"]["ref"],
                    "title": record.metadata().get("title"),
                    "suspect": notes,
                    "updated": status["updated"],
                }
            )
    if last is None:
        return rows
    return sorted(rows, key=lambda row: datetime.fromisoformat(row["updated"]), reverse=True)[:last]


def recheck(settings: Settings) -> dict[str, Any]:
    checked = changed = marked = busy = repaired = 0
    rules: Counter[str] = Counter()
    for record in records(settings):
        unlocked = record.status()
        if not unlocked or unlocked["state"] != "done":
            continue
        before = suspect_notes(unlocked)
        lock = try_lock(record.lock_file)
        if lock is None:
            busy += 1
            continue
        try:
            rewritten, found = words.recheck(record)
        finally:
            os.close(lock)
        repaired += rewritten
        checked += 1
        changed += [mark.note for mark in found] != before
        marked += bool(found)
        rules.update({mark.rule for mark in found})
    return {
        "checked": checked,
        "busy": busy,
        "repaired": repaired,
        "suspect": marked,
        "changed": changed,
        "rules": dict(rules.most_common()),
    }


def count(text: str) -> int:
    if (n := int(text)) < 1:
        raise ValueError(text)
    return n


def seconds(text: str) -> float:
    parts = [float(part) for part in text.split(":")]
    if len(parts) > 3 or not all(0 <= part < math.inf for part in parts):
        raise ValueError(text)
    total = 0.0
    for part in parts:
        total = total * 60 + part
    return total


def _record(settings: Settings, arg: str) -> Record | None:
    id = source_for(arg).id if is_url(arg) else arg
    return Record(settings, id) if Path(id).name == id and not id.startswith(".") else None


def flag(settings: Settings, arg: str, at: float | None, note: str) -> dict[str, Any]:
    if (record := _record(settings, arg)) is None or record.status() is None:
        raise SystemExit(f"no record {arg} in {settings.library}")
    audit.note(record=record.id)
    row = {"at": at, "note": note}
    with held(settings.flags_lock):
        status = record.status()
        assert status is not None
        if status["state"] == "forgotten":
            raise SystemExit(f"{record.id} is forgotten: read its link again to flag what it says")
        EventLog(record.id, record.events.record_file, settings.flags_file).emit("flag", **row)
    return {"flagged": record.id, **row}


def show(settings: Settings, arg: str, wait: float = 0) -> dict[str, Any]:
    if (record := _record(settings, arg)) is None or (status := record.status()) is None:
        raise SystemExit(f"no record {arg} in {settings.library}")
    audit.note(record=record.id)
    record.read_stamp.touch()
    view = _view_after_wait(record, wait)
    return {
        **view,
        "source": status["source"],
        "lang": status["lang"],
        "suspect": suspect_notes(view),
        "transcript": read_jsonl(record.transcript_file) if record.transcript_file.exists() else None,
        **_screen(record),
        "pictures": _pictures(record),
    }


def _screen(record: Record) -> dict[str, Any]:
    if not record.screen_file.exists():
        return {"ocr": None, "screen_text": None}
    lines = read_jsonl(record.screen_file)
    ocr = Counter(line.get("ocr") for line in lines).most_common(1)[0][0] if lines else None
    named = [line if line.get("ocr") != ocr else {k: v for k, v in line.items() if k != "ocr"} for line in lines]
    return {"ocr": ocr, "screen_text": named}


def _pictures(record: Record) -> list[dict[str, Any]]:
    kept = [picture.relative_to(record.folder) for picture in sorted(record.pictures.glob("*.jpg"))]
    if not any(map(is_item, kept)):
        return _spans(kept)
    pictures: list[dict[str, Any]] = []
    for item, group in groupby(sorted(kept, key=place), key=item_of):
        frames = list(group)
        spans = _spans(frames) if is_timed(frames[0]) else [{"file": str(frames[0])}]
        pictures += [{"item": item, **span} for span in spans]
    return pictures


def _spans(kept: list[Path]) -> list[dict[str, Any]]:
    ends = [start_of(picture) for picture in kept]
    return [
        {"from": begin, "to": end, "file": str(picture)}
        for begin, end, picture in zip([0.0, *ends], ends, kept, strict=False)
    ]


def forget(settings: Settings, arg: str | None) -> list[str]:
    if arg is None:
        chosen = list(not_forgotten(settings))
    elif (one := _record(settings, arg)) is None or one.status() is None:
        raise SystemExit(f"no record {arg} in {settings.library}")
    else:
        audit.note(record=one.id)
        chosen = [one]
    said = {record.id: record.forget("forget") for record in chosen}
    forgot = [id for id, what in said.items() if what == "forgot"]
    if busy := [id for id, what in said.items() if what == "busy"]:
        raise SystemExit(f"forgot {len(forgot)}, but not {', '.join(busy)}: a job holds each. Send it again later")
    return forgot


def flags(settings: Settings) -> list[dict[str, Any]]:
    if not settings.flags_file.exists():
        return []
    return read_jsonl(settings.flags_file)


def worker_status(settings: Settings) -> dict[str, Any]:
    settings.library.mkdir(parents=True, exist_ok=True)
    turn = next(iter(machine.alive_runs("job")), None)
    current = (turn and Record(replace(settings, library=Path(turn["library"])), turn["id"]).status()) or {}
    return {
        "worker": "running" if turn else "idle",
        "job": turn
        and {key: value for key, value in turn.items() if key != "kind"}
        | {key: current.get(key) for key in ("stage", "progress", "source")},
        "runs": machine.alive_runs("benchmark"),
        "waiting": [
            {key: job[key] for key in ("library", "id", "checkout", "since")} for job in machine.alive_runs("waiting")
        ],
        "free_disk_gb": round(shutil.disk_usage(settings.library).free / GB, 1),
    }


def status(settings: Settings) -> dict[str, Any]:
    states: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    marked = 0
    for record in records(settings):
        if stored := record.fail_if_worker_died():
            states[stored["state"]] += 1
            marked += bool(suspect_notes(stored))
            if stored["state"] == "failed":
                failures[stored["error"]["reason"]] += 1
    worker = worker_status(settings)
    reporting = replace(settings, library=Path(worker["job"]["library"])) if worker["job"] else settings
    beat = last(reporting.library_log, "heartbeat")
    command = machine.command()
    return {
        **worker,
        "last_heartbeat": beat
        and {
            "at": beat["ts"],
            "age_s": round((datetime.now().astimezone() - datetime.fromisoformat(beat["ts"])).total_seconds()),
        },
        "door": door_setup.state(),
        "funnel": funnel.state(settings),
        "cloud_clients": door_setup.clients(),
        "hebrew": "on" if settings.with_hebrew else f"off: run `{command} setup --with-hebrew` to read Hebrew",
        "missing": [{"tool": str(tool), "install": f"{command} setup"} for tool in not_ready(settings)],
        "records": dict(states),
        "suspect": marked,
        "flags": len(flags(settings)),
        "failures": dict(failures.most_common()),
        "version": machine.version(),
        "yt_dlp_version": metadata.version("yt-dlp"),
        "paths": {
            "command": str(command),
            "settings": str(settings_module.file()),
            "home": str(settings.tools),
            "library": str(settings.library),
        },
    }


def log_lines(settings: Settings, args: argparse.Namespace) -> list[str]:
    of: audit.Log = args.of or "audit"
    if off := [LOG_FILTERS[name] for name in LOG_FILTERS if vars(args)[name] and name not in FILTERS_OF[of]]:
        fits = ", ".join(LOG_FILTERS[name] for name in FILTERS_OF[of])
        raise SystemExit(f"the {of} log takes {fits}, never {', '.join(off)}")
    last = args.last or LAST_ACTIONS
    start = datetime.now().astimezone() - args.since if args.since else None
    match of:
        case "audit":
            wanted = audit.Filter(start, args.via, args.device, args.only_command, args.record, args.errors)
            rows = audit.read(audit.log_file(settings), wanted, last)
            return [json.dumps(row, ensure_ascii=False) for row in rows]
        case "library":
            rows = [row for row in read_jsonl(_log_file(settings.library_log, of)) if _of_no_record(row, start)]
            return [json.dumps(row, ensure_ascii=False) for row in rows[-last:]]
        case "door" | "funnel":
            file = door_setup.log_file(settings) if of == "door" else funnel.log_file(settings)
            return _log_file(file, of).read_text(errors="replace").splitlines()[-last:]


def _log_file(file: Path, of: audit.Log) -> Path:
    if not file.exists():
        raise SystemExit(f"no {of} log at {file}")
    return file


def _of_no_record(row: dict[str, Any], start: datetime | None) -> bool:
    return row["id"] is None and (start is None or datetime.fromisoformat(row["ts"]) >= start)


def _print(value: dict[str, Any], indent: int | None = 1) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=indent))


def _read_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="unreel",
        usage="unreel '<link or file>' [--lang {he,en}] [--wait S] [--reread-screen]",
        description="Read a link or a file into a record: the words said and the text on screen. "
        "Run it again to see where it is, or to read a failure again.",
    )
    p.add_argument("source", help="a link or a media file. Pass a file named like a command as ./<name>")
    p.add_argument("--lang", choices=LANGS, help="the spoken language, when you know it")
    p.add_argument(
        "--wait", type=float, default=60, help="seconds to wait for the result before printing `running` (default 60)"
    )
    p.add_argument(
        "--reread-screen",
        action="store_true",
        help="read a finished record's screen again from a new download. The transcript stays",
    )
    p.add_argument("--device", help=argparse.SUPPRESS)
    return p


def main() -> int:
    action = audit.Action(audit.parent())
    held = audit.CURRENT.set(action)
    try:
        code = _run(action)
    except SystemExit as stop:
        action.end_by_exit(stop)
        raise
    except BaseException as error:
        action.end("failed", repr(error), 1)
        raise
    finally:
        audit.CURRENT.reset(held)
    action.end("answered" if code == 0 else "failed", None, code)
    return code


def parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unreel",
        usage=f"unreel '<link or file>' [options]\n       unreel {{{','.join(COMMANDS)}}} ...",
        description="Turn a link or a media file into a record of plain files. "
        "`unreel '<link or file>' --help` lists the options of a read.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar=f"{{{','.join(COMMANDS)}}}")
    p = sub.add_parser("show", help="one record as one JSON: state, metadata, transcript, screen text, gaps")
    p.add_argument("source", help="the link or the record id")
    p.add_argument(
        "--wait", type=float, default=0, help="seconds to wait for a running record to end before printing (default 0)"
    )
    p = sub.add_parser("list", help="one line per record")
    p.add_argument("--state", choices=get_args(State))
    p.add_argument("--suspect", action="store_true", help="only records with a suspect mark")
    p.add_argument("--last", type=count, metavar="N", help="only the N records that changed last, newest first")
    p = sub.add_parser(
        "log",
        help="one record's log and its worker's, one JSON object per line. With no record, the audit log: each "
        "action, who ran it and how it ended, or with --of the library, door or Funnel log",
    )
    p.add_argument("source", nargs="?", help="the link or the record id")
    p.add_argument(
        "--of",
        choices=get_args(audit.Log),
        help="which log: audit (the default), library (its events of no record, such as a guard's kill or a refused "
        "read), door or funnel. The audit and library logs are JSON lines, the door and Funnel logs their programs' "
        "own text",
    )
    p.add_argument("--since", type=stats.span, help="only the lines of the last 12h, 7d or 2w: audit and library")
    p.add_argument("--via", choices=get_args(audit.Via), help="only the actions that came this way")
    p.add_argument("--device", help="only the actions of this device, or of a cloud client as funnel:<name>")
    p.add_argument("--command", dest="only_command", help="only this command or MCP tool, such as read or settings_set")
    p.add_argument("--record", help="only the actions on this record id")
    p.add_argument("--errors", action="store_true", help="only the actions refused or failed")
    p.add_argument("--last", type=count, metavar="N", help=f"the last N lines (default {LAST_ACTIONS})")
    sub.add_parser(
        "status",
        help="what runs and waits, the last heartbeat, records by state, failures by reason",
        epilog=STATUS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p = sub.add_parser(
        "stats",
        help="speed, failures and trends from the library log, as one JSON object. Changes nothing",
        description="Read the library log: is today normal, what changed over weeks.",
        epilog=STATS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--since", type=stats.span, default="1d", help="the window for `now`: 12h, 7d, 2w (default 1d)")
    p.add_argument("--by", choices=get_args(stats.Period), default="week", help="the period of `trend` (default week)")
    p = sub.add_parser(
        "settings",
        help="every setting with its value, default, bounds, meaning and source, and what is fixed on purpose, as "
        "one JSON object. `settings set <name> <value>` saves one",
        epilog=settings_module.described(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = p.add_subparsers(dest="action")
    p = actions.add_parser(
        "set", help="check a value against its bounds, save it in the settings file, print old and new"
    )
    p.add_argument("name")
    p.add_argument("value")
    p = sub.add_parser("flag", help="say a record's transcript or screen text is wrong. `--list` prints every flag")
    p.add_argument("source", nargs="?", help="the link or the record id")
    p.add_argument("--at", type=seconds, help="where it is wrong: seconds, m:ss or h:mm:ss")
    p.add_argument("--note", help="what is wrong")
    p.add_argument("--list", action="store_true", help="print every flag, one JSON object per line")
    p = sub.add_parser(
        "forget",
        help="delete a record's text, pictures, metadata and flags now, as keep_days does, and keep its history. "
        "Read its link again to read it again. Only on this Mac, never through the door",
    )
    one_or_all = p.add_mutually_exclusive_group(required=True)
    one_or_all.add_argument("source", nargs="?", help="the link or the record id")
    one_or_all.add_argument("--all", action="store_true", help="forget every record")
    sub.add_parser(
        "stop",
        help="end this library's running and waiting jobs, and its benchmark run, and wait until they end. "
        "The next read starts as usual",
    )
    p = sub.add_parser(
        "setup",
        help="download the tools and the models, then apply the transcript rules to every finished "
        "record again. Safe to run twice",
    )
    p.add_argument(
        "--with-hebrew",
        action="store_true",
        help="also fetch the Hebrew speech model and the Hebrew OCR, and save with_hebrew = true in the settings",
    )
    for role in pins.ROLES:
        vision = f", {pins.VISION}" if role == "screen" else ""
        p.add_argument(
            pins.flag(role),
            metavar="MODEL",
            help=f"switch {pins.setting(role)}: a Hugging Face file as owner/repo/file, @revision optional, the full "
            f"path of a model file on this Mac{vision}, or `default`. Fetched, pinned and its header checked first. "
            "Refused while a job runs or waits",
        )
    p.add_argument(
        "--tailscale",
        action=argparse.BooleanOptionalAction,
        help="--tailscale also turns the door on: a LaunchAgent that starts `mcp --http` on the first request, "
        "and a Tailscale Serve route on port 8443. --no-tailscale turns it off. Without either, the door stays as is",
    )
    p.add_argument(
        "--funnel",
        action=argparse.BooleanOptionalAction,
        help="with --tailscale, also download, sign in and start the Funnel node, unreel's own tailnet node, always "
        f"on, at https://{funnel.HOSTNAME}.<your-tailnet>.ts.net/mcp through Tailscale Funnel. It lets a cloud client "
        "with a token, see `unreel token`, reach the door from the internet. --no-funnel signs it out and leaves the "
        "door. Without either, the Funnel node stays as is",
    )
    p.add_argument("--turn-fd", type=int, help=argparse.SUPPRESS)
    sub.add_parser(
        "update",
        help="install the newest unreel release and the newest yt-dlp, then run setup. Refused while a job runs",
    )
    p = sub.add_parser(
        "uninstall",
        help="turn the door and the Funnel node off, remove the tools, models and settings, and print where the "
        "library stays, then remove the command when `uv tool install` made it. Refused while a job runs",
    )
    p.add_argument("--with-library", action="store_true", help="also delete the library, every record in it")
    p = sub.add_parser(
        "mcp",
        help="an MCP server over stdio for an agent: each MCP tool runs one of the commands above. "
        "Ends when its client closes stdin",
    )
    p.add_argument(
        "--http",
        action="store_true",
        help="the door instead: the same MCP tools over HTTP on 127.0.0.1, for Tailscale Serve. It lets in only this "
        "Mac owner's own tailnet login, or through Funnel a cloud client's token, and reads links only",
    )
    p.add_argument("--launchd", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser(
        "token",
        help="make a cloud client's token for the door through Funnel, printed once: unreel keeps only its hash. "
        "`--cancel` cancels it",
    )
    p.add_argument("name", help="the client, such as claude-ai: up to 32 lowercase letters, digits and -")
    p.add_argument("--cancel", action="store_true", help="cancel the client's token: the door refuses it from now on")
    p = sub.add_parser("_work")
    p.add_argument("id")
    p.add_argument("--device")
    return parser


def _print_record_log(settings: Settings, args: argparse.Namespace) -> None:
    if args.of or any(vars(args)[name] for name in LOG_FILTERS):
        raise SystemExit(
            f"log <link or id> prints the record log. --of and {', '.join(LOG_FILTERS.values())} "
            "read the other logs: give them without a link or id"
        )
    if (record := _record(settings, args.source)) is None or not record.events.record_file.exists():
        raise SystemExit(f"no log for {args.source} in {settings.library}")
    audit.note(record=record.id)
    print(record.events.record_file.read_text(), end="")
    if record.worker_log.exists() and (wrote := record.worker_log.read_text(errors="replace")):
        at = datetime.fromtimestamp(record.worker_log.stat().st_mtime).astimezone()
        row = {"ts": at.isoformat(timespec="milliseconds"), "id": record.id, "event": "worker_log"}
        _print(row | {"text": wrote[-WORKER_LOG_CHARS:]}, indent=None)


def _setup_command(settings: Settings, args: argparse.Namespace) -> None:
    if args.funnel and not args.tailscale:
        raise SystemExit(
            "--funnel lets the door in from the internet, so it needs the door: setup --tailscale --funnel"
        )
    if args.tailscale is False or args.funnel is False:
        funnel.turn_off(settings, with_door=args.tailscale is False)
    with_funnel = bool(args.funnel) or funnel.runs_here(settings)
    net = door_setup.ready() if args.tailscale else None
    if with_funnel:
        door_setup.check_funnel_socket(settings)
    named = {role: value for role in pins.ROLES if (value := getattr(args, pins.setting(role))) is not None}
    for role in ("hebrew_speech", "hebrew_screen"):
        if role in named and not (args.with_hebrew or settings.with_hebrew):
            raise SystemExit(f"{pins.flag(role)} needs Hebrew on: add --with-hebrew")
    chosen = tuple(choose(settings, role, value) for role, value in named.items())
    for said in setup(settings, args.turn_fd, with_funnel=with_funnel, with_hebrew=args.with_hebrew, chosen=chosen):
        _print(said, indent=None)
    settings = settings_module.load()
    checked = recheck(settings)
    audit.note(recheck=checked)
    _print({"recheck": checked}, indent=None)
    if net:
        if args.funnel:
            funnel.sign_in(settings, net)
        door_setup.open_door(net, settings, with_funnel=with_funnel)
    if with_funnel:
        funnel.turn_on(settings)
    if net and with_funnel:
        print(f"funnel: at {funnel.address(net)}")


def _run(action: audit.Action) -> int:
    argv = sys.argv[1:]
    reading = bool(argv) and argv[0] not in [*COMMANDS, "_work", "-h", "--help"]
    args = _read_parser().parse_args(argv) if reading else parser().parse_args(argv)
    if reading:
        args.command = "read"
    action.command = args.command
    action.args = audit.kept(vars(args), AUDITED[args.command])
    if args.command == "mcp":
        # The MCP SDK takes 0.4 s to import, which every other command would pay.
        from . import door
        from .mcp import server

        if args.http:
            door.serve(server, args.launchd)
        else:
            server.run()
        return 0
    if args.command == "settings" and args.action:
        said = settings_module.set_value(args.name, args.value)
        audit.note(old=said["old"], new=said["new"])
        _print(said)
        return 0
    if args.command == "settings":
        _print(settings_module.show())
        return 0
    settings = settings_module.load()
    action.file = audit.log_file(settings)
    machine.FOLDER.mkdir(parents=True, exist_ok=True)

    match args.command:
        case "read":
            return get(settings, args.source, args.lang, args.wait, args.reread_screen, args.device)
        case "show":
            _print(show(settings, args.source, args.wait))
        case "_work":
            audit.note(record=args.id)
            job.work(settings, args.id, args.device)
            ended = Record(settings, args.id).status()
            assert ended is not None
            return _ended(ended)
        case "forget":
            forgot = forget(settings, args.source)
            audit.note(forgot=len(forgot))
            _print({"forgot": forgot}, indent=None)
        case "list":
            rows = listing(settings, args.state, args.suspect, args.last)
            audit.note(rows=len(rows))
            for row in rows:
                _print(row, indent=None)
        case "flag" if args.list:
            if args.source or args.note or args.at is not None:
                raise SystemExit("--list takes no link or id, --at or --note")
            for row in flags(settings):
                _print(row, indent=None)
        case "flag":
            note = (args.note or "").strip()
            if not args.source or not note:
                raise SystemExit("flag needs a link or id and --note, or --list alone")
            _print(flag(settings, args.source, args.at, note), indent=None)
        case "log" if args.source is None:
            lines = log_lines(settings, args)
            audit.note(rows=len(lines))
            for line in lines:
                print(line)
        case "log":
            _print_record_log(settings, args)
        case "setup":
            _setup_command(settings, args)
        case "status":
            _print(status(settings))
        case "update":
            return update()
        case "uninstall":
            uninstall(settings, args.with_library)
            action.logged = not args.with_library
        case "stats":
            _print(stats.report(settings, args.since, args.by), indent=None)
        case "stop":
            stopped = job.stop(settings)
            audit.note(ended=len(stopped))
            _print({"ended": stopped, **worker_status(settings)}, indent=None)
        case "token" if args.cancel:
            door_setup.cancel_token(args.name)
            _print({"client": args.name, "cancelled": True}, indent=None)
        case "token":
            _print({"client": args.name, door_setup.API_KEY: door_setup.make_token(args.name)}, indent=None)
    return 0
