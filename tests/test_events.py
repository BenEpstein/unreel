import json
import time

import pytest

from unreel.cli import request
from unreel.events import EventLog, last
from unreel.job import _captions_or_media
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import Failure, Record, read_json


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def record(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.settings.HEARTBEAT_S", 0)
    record = Record(Settings(library=tmp_path, with_hebrew=True), "abc")
    record.folder.mkdir()
    return record


def test_heartbeat_goes_to_the_library_log_only(record):
    record.update(state="running", stage="words", progress="4/20")
    Job(record, time.monotonic() + 60, -1).check()
    beat = rows(record.settings.library_log)[-1]
    assert (beat["event"], beat["stage"], beat["progress"]) == ("heartbeat", "words", "4/20")
    assert not record.events.record_file.exists()


def test_failed_stage_logs_its_outcome_and_duration(record):
    record.update(state="running")
    with pytest.raises(Failure), record.stage("fetch"):
        raise Failure("dead", "gone")
    start, end = rows(record.events.record_file)
    assert (start["event"], end["event"], end["stage"], end["outcome"]) == (
        "stage_start",
        "stage_end",
        "fetch",
        "failed",
    )
    assert end["duration_s"] >= 0


def test_a_stage_names_itself_in_the_status_while_it_runs(record):
    record.update(state="running", stage="words", progress="3/4")
    with record.stage("screen"):
        status = record.status()
    assert (status["stage"], status["progress"]) == ("screen", None)


def test_failure_event_names_the_reason(record):
    record.update(state="running", attempts=1, stage="words", progress="3/20")
    record.fail(Failure("whisper_error", "exit 1"))
    event = rows(record.events.record_file)[-1]
    assert (event["event"], event["reason"], event["stage"], event["progress"]) == (
        "failure",
        "whisper_error",
        "words",
        "3/20",
    )


def test_long_failure_detail_is_cut(record):
    record.update(state="running", attempts=1)
    assert len(record.fail(Failure("fetch_error", "x" * 20000))["error"]["detail"]) == 500


def test_garbled_whisper_text_becomes_a_gap(home):
    talk = home.talk([(0.5, 2.5, "the orange kettle M\ufffd\ufffd sings"), (3.0, 5.0, "and the blue elephants dance")])
    home.read(talk, "--lang", "en", gaps=["2 characters came out of Whisper as broken UTF-8"])


def test_last_finds_the_newest_line_of_one_event(tmp_path):
    log = EventLog("abc", tmp_path / "item.jsonl", tmp_path / "library.jsonl")
    log.heartbeat(n=1)
    log.heartbeat(n=2)
    log.emit("request", source='"event": "heartbeat"')
    newest = last(tmp_path / "library.jsonl", "heartbeat")
    assert newest is not None
    assert newest["n"] == 2
    assert last(tmp_path / "library.jsonl", "worker_end") is None
    assert last(tmp_path / "missing.jsonl", "heartbeat") is None


def test_time_limit_logs_the_measured_time_and_the_limit(record):
    record.update(state="running")
    with pytest.raises(Failure, match="timeout"):
        Job(record, time.monotonic() - 5, -1).check()
    event = rows(record.events.record_file)[-1]
    assert (event["rule"], event["measured_s"], event["limit_s"]) == ("time_limit", 3605, 3600)


def test_no_caption_track_logs_what_was_wanted_and_what_the_site_has(record, monkeypatch):
    record.update(state="running")
    record.chunks.mkdir()
    monkeypatch.setattr("unreel.job.fetch.media", lambda job, work, choice: record.settings.library)
    site = {"language": "en", "subtitles": {"fr": []}, "automatic_captions": {"de": [], "es": []}}
    _captions_or_media(Job(record, time.monotonic() + 60, -1), site, None)
    choice = rows(record.events.record_file)[0]
    assert (choice["track"], choice["wanted"], choice["manual_tracks"], choice["automatic_tracks"]) == (
        None,
        "en",
        ["fr"],
        2,
    )


def test_a_request_in_another_language_is_logged_as_refused(record):
    link = "https://example.com/v"
    item = Record(record.settings, source_for(link).id)
    item.folder.mkdir()
    item.update(state="done", lang="he", attempts=1, error=None, gaps=[])
    with pytest.raises(SystemExit, match="started with lang he"):
        request(record.settings, link, "en")
    row = rows(item.events.record_file)[-1]
    assert (row["decision"], row["lang"]) == ("refused", "en")


def test_captions_that_fail_fall_through_to_whisper_and_leave_a_gap(record, monkeypatch):
    record.update(state="running", gaps=[])
    record.chunks.mkdir()
    audio = record.settings.library / "audio.m4a"
    audio.write_bytes(b"audio")

    def fails(*_):
        raise Failure("captions_failed", "HTTP Error 429")

    monkeypatch.setattr("unreel.job.fetch.captions", fails)
    monkeypatch.setattr("unreel.job.fetch.media", lambda job, work, choice: audio)
    found = {"language": "en", "subtitles": {"en": []}}
    assert _captions_or_media(Job(record, time.monotonic() + 60, -1), found, None) == audio
    assert record.status()["gaps"] == ["captions exist but did not download, used Whisper: HTTP Error 429"]


def test_site_captions_become_the_transcript_and_no_audio_is_downloaded(record, monkeypatch):
    record.update(state="running", gaps=[])
    record.chunks.mkdir()
    segments = [{"start": 0.0, "end": 1.0, "text": "hello"}]
    monkeypatch.setattr("unreel.job.fetch.captions", lambda *_: segments)
    monkeypatch.setattr("unreel.job.fetch.media", lambda *_: pytest.fail("downloaded the audio"))
    found = {"language": "en", "subtitles": {"en": []}}
    assert _captions_or_media(Job(record, time.monotonic() + 60, -1), found, None) is None
    assert read_json(record.chunks / "captions.json") == {"source": "captions", "lang": "en", "lines": segments}


@pytest.mark.parametrize(
    "link, logged",
    [
        ("https://someone:hunter2@Example.org/v.mp4", "https://example.org/v.mp4"),
        (" https://someone:hunter2@example.org/v.mp4", "https://example.org/v.mp4"),
        ("ftp://someone:hunter2@example.org/v.mp4", "ftp://example.org/v.mp4"),
    ],
)
def test_a_link_with_a_user_name_and_password_is_refused_and_the_password_is_stored_nowhere(record, link, logged):
    with pytest.raises(SystemExit, match="user name or password"):
        request(record.settings, link, None)
    assert rows(record.settings.library_log)[-1]["source"] == logged
    stored = [file for file in record.settings.library.rglob("*") if file.is_file() and b"hunter2" in file.read_bytes()]
    assert stored == []


def test_the_library_log_keeps_the_cleaned_link_not_the_one_given(record, monkeypatch):
    monkeypatch.setattr("unreel.cli._start_worker", lambda *_: None)
    request(record.settings, "https://Example.com/v?id=7&igsh=SHARER", None)
    assert rows(record.settings.library_log)[-1]["source"] == "https://example.com/v?id=7"
