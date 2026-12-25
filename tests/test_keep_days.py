import fcntl
import json
import os
import time
from pathlib import Path

import pytest
from fake_home import MADE

from unreel import cli, job
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import DAY_S, Record, forget_unread, is_locked, read_jsonl, try_lock

LINK = "https://example.com/talk"


def made(settings: Settings, id: str, read_days_ago: float | None, state: str = "done") -> Record:
    record = Record(settings, id)
    record.pictures.mkdir(parents=True)
    (record.pictures / "000000000.jpg").write_bytes(b"jpg")
    record.chunks.mkdir()
    record.transcript_file.write_text(json.dumps({"start": 0.0, "end": 1.0, "text": "the orange kettle"}) + "\n")
    record.screen_file.write_text("")
    record.metadata_file.write_text(json.dumps({"title": "a talk"}))
    error = {"reason": "dead", "detail": "x"} if state == "failed" else None
    record.update(
        state=state,
        stage="record",
        progress=None,
        attempts=2,
        lang="en",
        gaps=["suspect: few words"],
        error=error,
        source={"kind": "url", "ref": f"https://example.com/{id}"},
        screen={"frames_sampled": 1},
    )
    record.events.emit("record_written", lines=1)
    with record.settings.flags_file.open("a") as flags:
        flags.write(json.dumps({"id": id, "event": "flag", "at": None, "note": "wrong"}) + "\n")
    if read_days_ago is not None:
        record.read_stamp.touch()
        at = time.time() - read_days_ago * DAY_S
        os.utime(record.read_stamp, (at, at))
    return record


def test_a_record_not_read_for_keep_days_keeps_only_its_history_and_loses_its_flags(tmp_path, monkeypatch):
    now = float(int(time.time()))
    monkeypatch.setattr(time, "time", lambda: now)
    settings = Settings(library=tmp_path, keep_days=3)
    gone = made(settings, "gone", 3 + 1 / DAY_S, "failed")
    kept = made(settings, "kept", 3)
    before = made(settings, "before", None)
    busy = made(settings, "busy", 4)
    (tmp_path / "no-status").mkdir()
    lock = try_lock(busy.lock_file)
    assert lock is not None

    assert forget_unread(settings) == ["gone"]
    assert forget_unread(settings) == []

    assert sorted(path.name for path in gone.folder.iterdir()) == [".lock", ".read", "log.jsonl", "status.json"]
    status = gone.status()
    assert status is not None
    assert {key: value for key, value in status.items() if key != "updated"} == {
        "id": "gone",
        "state": "forgotten",
        "stage": "record",
        "progress": None,
        "attempts": 2,
        "lang": "en",
        "gaps": [],
        "error": {"reason": "dead", "detail": "x"},
        "source": {"kind": "url", "ref": "https://example.com/gone"},
    }
    assert [(row["event"], row.get("by")) for row in read_jsonl(gone.events.record_file)] == [
        ("record_written", None),
        ("forgotten", "keep_days"),
    ]
    assert [row["id"] for row in read_jsonl(settings.flags_file)] == ["kept", "before", "busy"]
    for record in (kept, before, busy):
        assert (record.status() or {})["state"] == "done"
        assert record.transcript_file.exists() and record.pictures.exists()
    assert before.read_stamp.exists()
    assert not is_locked(gone.lock_file)


@pytest.fixture(params=["write_jsonl", "shutil.rmtree"], ids=["at_the_flags", "at_the_pictures"])
def cut_short(tmp_path, monkeypatch, request):
    def killed(*_: object) -> None:
        raise KeyboardInterrupt

    record = made(Settings(library=tmp_path / "library", keep_days=3), source_for(LINK).id, 0)
    with monkeypatch.context() as cut, pytest.raises(KeyboardInterrupt):
        cut.setattr(f"unreel.store.{request.param}", killed)
        record.forget("forget")
    return record


def test_a_forget_cut_short_is_finished_by_the_next_one(cut_short):
    settings = cut_short.settings
    assert forget_unread(settings) == [cut_short.id]
    assert sorted(path.name for path in cut_short.folder.iterdir()) == [".lock", ".read", "log.jsonl", "status.json"]
    assert read_jsonl(settings.flags_file) == []
    assert forget_unread(settings) == []


def test_a_new_read_after_a_forget_cut_short_starts_with_none_of_the_old_text(cut_short, monkeypatch):
    monkeypatch.setattr(cli, "_start_worker", lambda *_: None)
    cli.request(cut_short.settings, LINK, "he")
    status = cut_short.status()
    assert (status["state"], status["lang"]) == ("running", "he")
    assert sorted(path.name for path in cut_short.folder.iterdir()) == [".lock", ".read", "log.jsonl", "status.json"]
    assert read_jsonl(cut_short.settings.flags_file) == []


def test_forever_forgets_nothing_however_old(tmp_path):
    settings = Settings(library=tmp_path, keep_days="forever")
    record = made(settings, "old", 10_000)
    assert forget_unread(settings) == []
    assert (record.status() or {})["state"] == "done"


def test_a_job_forgets_what_was_not_read_for_keep_days_before_its_own_work(tmp_path, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools", keep_days=1)
    old = made(settings, "old", 2)
    record = Record(settings, "abc")
    record.folder.mkdir()
    record.update(state="running", stage="queued", progress=None, attempts=1, source={"kind": "file", "ref": "/a.m4a"})
    seen = []
    monkeypatch.setattr(job, "_pipeline", lambda *_: seen.append((old.status() or {})["state"]))
    job.work(settings, "abc")
    assert seen == ["forgotten"]


def test_forget_takes_one_record_or_all_and_names_one_a_job_holds(tmp_path, run_cli, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    one, other, busy = (made(settings, id, 0) for id in ("one", "other", "busy"))
    settings.flags_file.unlink()
    with pytest.raises(SystemExit, match="no record nope in "):
        run_cli(settings, "forget", "nope")
    for forgot in (["one"], []):
        assert run_cli(settings, "forget", "one") == 0
        assert json.loads(capsys.readouterr().out) == {"forgot": forgot}
    assert run_cli(settings, "log", "one") == 0
    logged = [json.loads(line).get("event") for line in capsys.readouterr().out.splitlines()]
    assert (logged.count("record_written"), logged.count("forgotten")) == (1, 1)
    assert not is_locked(one.lock_file)
    with pytest.raises(SystemExit, match="one is forgotten: read its link again"):
        run_cli(settings, "flag", "one", "--note", "wrong")
    lock = try_lock(busy.lock_file)
    assert lock is not None
    with pytest.raises(SystemExit, match="forgot 1, but not busy: a job holds each"):
        run_cli(settings, "forget", "--all")
    assert [(record.status() or {})["state"] for record in (one, other, busy)] == ["forgotten", "forgotten", "done"]


def test_a_read_waits_while_a_forget_holds_the_record_then_reads_it_again(tmp_path, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    record = made(settings, source_for(LINK).id, 0)
    lock = try_lock(record.lock_file)
    assert lock is not None
    monkeypatch.setattr(cli, "sleep", lambda _: os.close(lock))
    cli.request(settings, LINK, None)
    assert not is_locked(record.lock_file)
    [request] = [row for row in read_jsonl(record.events.record_file) if row["event"] == "request"]
    assert request["decision"] == "already_done"


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda settings, record: cli.flag(settings, record.id, None, "wrong"), id="flag"),
        pytest.param(lambda settings, record: record.forget("forget"), id="forget"),
    ],
)
def test_a_flag_and_a_forget_wait_for_each_other_on_the_flags(tmp_path, monkeypatch, call):
    settings = Settings(library=tmp_path)
    record = made(settings, "one", 0)
    lock = try_lock(settings.flags_lock)
    assert lock is not None
    flock = fcntl.flock

    def released_once_asked(fd, how):
        if how == fcntl.LOCK_EX:
            with pytest.raises(BlockingIOError):
                flock(fd, how | fcntl.LOCK_NB)
            os.close(lock)
        flock(fd, how)

    monkeypatch.setattr(fcntl, "flock", released_once_asked)
    call(settings, record)
    assert not is_locked(settings.flags_lock)


def test_a_record_forgotten_by_the_next_job_is_read_again_from_its_link(home, tmp_path):
    home.set(keep_days=1)
    old, new = tmp_path / "old.m4a", tmp_path / "new.m4a"
    old.write_text(json.dumps(MADE))
    new.write_text(json.dumps({**MADE, "duration": 7.0}))
    first = home.read(str(old))
    at = time.time() - 2 * DAY_S
    os.utime(Path(first["folder"]) / ".read", (at, at))
    home.read(str(new))
    shown = home.unreel("show", first["id"])
    assert (shown["state"], shown["metadata"], shown["transcript"], shown["pictures"]) == ("forgotten", {}, None, [])
    again = home.read(str(old))
    assert (again["transcript"], again["screen_text"]) == (first["transcript"], first["screen_text"])


@pytest.mark.parametrize(
    "argv, reads",
    [
        ((LINK, "--wait", "0"), True),
        (("show", LINK), True),
        (("list",), False),
        (("log", LINK), False),
        (("flag", LINK, "--note", "wrong"), False),
    ],
)
def test_only_a_read_or_a_show_reads_a_record(tmp_path, run_cli, capsys, argv, reads):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    record = made(settings, source_for(LINK).id, None)
    assert run_cli(settings, *argv) == 0
    assert record.read_stamp.exists() == reads
