import json
import os
from functools import partial
from typing import Any, get_args

import pytest

from unreel import cli
from unreel.settings import Settings
from unreel.source import Source
from unreel.store import REASONS, Failure, Reason, Record, admit, read_json, suspect_notes, try_lock, write_json

SOURCE = Source("abc", "url", "https://example.com/v")


def stored(state, attempts=1, reason="fetch_error", lang=None):
    error = {"reason": reason, "detail": "x"} if state == "failed" else None
    return {
        "id": "abc",
        "state": state,
        "stage": "words",
        "error": error,
        "attempts": attempts,
        "lang": lang,
        "gaps": [],
        "source": {"kind": "url", "ref": "https://example.com/old"},
    }


def admitted(previous: dict[str, Any] | None, source: Source, lang: str | None) -> tuple[str, dict[str, Any]]:
    label, status = admit(previous, source, lang)
    assert status is not None
    return label, status


@pytest.mark.parametrize(
    "previous, lang, label, fields",
    [
        pytest.param(
            None,
            "he",
            "new",
            {"state": "running", "attempts": 1, "lang": "he"},
            id="new_source_starts_on_attempt_one",
        ),
        pytest.param(stored("done"), None, "already_done", None, id="done_is_left_alone"),
        pytest.param(
            stored("failed", attempts=9, reason="dead"),
            None,
            "retry",
            {"state": "running", "attempts": 10, "error": None, "source": {"kind": "url", "ref": SOURCE.ref}},
            id="a_failure_of_any_reason_is_read_again_and_counts_an_attempt",
        ),
        pytest.param(stored("running"), None, "crashed", None, id="running_without_a_worker_crashed"),
        pytest.param(
            stored("forgotten", attempts=3, lang="he"),
            "en",
            "new",
            {"state": "running", "attempts": 1, "lang": "en"},
            id="forgotten_is_read_as_new_in_any_language",
        ),
    ],
)
def test_admit_names_what_it_does_with_each_state(previous, lang, label, fields):
    got, status = admit(previous, SOURCE, lang)
    assert got == label
    assert (None if status is None else {name: status[name] for name in fields}) == fields


def test_rerun_keeps_the_language():
    assert admitted(stored("failed", lang="he"), SOURCE, None)[1]["lang"] == "he"
    assert admitted(stored("failed", lang="he"), SOURCE, "he")[1]["lang"] == "he"


def heard(*langs):
    return {"transcript": {"langs": list(langs)}}


@pytest.mark.parametrize(
    "lang, metadata",
    [
        ("en", heard("en")),
        ("en", heard("en-orig")),
        ("he", heard("iw")),
        ("en", {}),
        (None, heard("en")),
    ],
)
def test_a_done_record_heard_as_the_language_asked_is_already_done(lang, metadata):
    assert admit(stored("done"), SOURCE, lang, metadata=metadata) == ("already_done", None)


@pytest.mark.parametrize(
    "previous, metadata",
    [
        (stored("done"), heard("en", "he")),
        (stored("failed"), heard("en")),
        (stored("running"), heard("en")),
    ],
)
def test_a_language_after_a_detected_one_is_refused_unless_done_and_heard_as_it(previous, metadata):
    with pytest.raises(SystemExit, match="abc was started with no lang, to detect its language"):
        admit(previous, SOURCE, "en", metadata=metadata)


def test_a_record_started_with_a_language_is_refused_another_even_when_heard_as_it():
    with pytest.raises(SystemExit, match="started with lang he"):
        admit(stored("done", lang="he"), SOURCE, "en", metadata=heard("en"))


THE_SOURCES_OWN = {
    "dead",
    "leads_elsewhere",
    "no_video",
    "private_address",
    "restricted",
    "too_large",
    "unreadable_media",
    "unsupported",
}
THE_SITES_ANSWER = {
    "blocked",
    "dead",
    "dead_or_blocked",
    "fetch_error",
    "leads_elsewhere",
    "no_video",
    "private_address",
    "restricted",
    "too_large",
    "unsupported",
}


@pytest.mark.parametrize("reason", sorted(get_args(Reason)))
def test_a_failure_says_its_reason_keeps_its_attempt_and_drops_the_scratch_only_when_it_is_the_sources_own(
    tmp_path, reason
):
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir()
    record.scratch.mkdir(parents=True)
    (record.scratch / "media.m4a").write_bytes(b"audio")
    record.update(state="running", attempts=3)
    status = record.fail(Failure(reason, "x"))
    assert (status["state"], status["error"], status["attempts"]) == ("failed", {"reason": reason, "detail": "x"}, 3)
    assert record.scratch.exists() is (reason not in THE_SOURCES_OWN)
    assert REASONS[reason].fetch_answer is (reason in THE_SITES_ANSWER)


@pytest.fixture
def started(monkeypatch):
    started = []
    monkeypatch.setattr(cli, "_start_worker", lambda record, lock, device: started.append(record.id))
    monkeypatch.setattr(cli, "source_for", lambda arg: SOURCE)
    return started


def sent(tmp_path, previous):
    record = Record(Settings(library=tmp_path), SOURCE.id)
    record.folder.mkdir(exist_ok=True)
    record.update(**previous)
    status = cli.request(record.settings, SOURCE.ref, None).status()
    assert status is not None
    return status


def test_a_send_that_finds_the_worker_dead_says_crashed_and_the_next_send_reads_it_again(tmp_path, started):
    (tmp_path / SOURCE.id).mkdir()
    (tmp_path / SOURCE.id / "worker.log").write_text("ModuleNotFoundError: No module named 'yt_dlp'\n")
    status = sent(tmp_path, stored("running", attempts=3))
    assert (status["state"], status["error"], status["attempts"], started) == (
        "failed",
        {
            "reason": "crashed",
            "detail": "the worker died. worker.log ends with: ModuleNotFoundError: No module named 'yt_dlp'",
        },
        3,
        [],
    )
    status = sent(tmp_path, {})
    assert (status["state"], status["error"], status["attempts"], started) == ("running", None, 4, [SOURCE.id])


def test_a_check_for_a_dead_worker_keeps_the_end_a_worker_wrote_just_before_it_let_its_record_go(tmp_path, monkeypatch):
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir()
    record.update(**stored("running"), progress=None)

    def lock_once_the_worker_ends(path):
        record.update(state="done")
        return try_lock(path)

    monkeypatch.setattr("unreel.store.try_lock", lock_once_the_worker_ends)
    assert record.view()["state"] == "done"


def test_a_reread_that_fails_puts_back_the_metadata_the_record_had(tmp_path):
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir()
    before = {"screen": {"ocr": "apple-vision"}, "gaps": [], "metadata": {"title": "before the reread"}}
    record.update(state="running", stage="record", progress=None, attempts=1, gaps=[], reread=before)
    write_json(record.metadata_file, {"title": "written by the reread"})
    record.fail(Failure("memory", "x"))
    assert read_json(record.metadata_file) == {"title": "before the reread"}


@pytest.mark.parametrize("worker_leaves, code", [("done", 0), ("failed", 1), ("running", 0)])
def test_get_prints_the_state_and_exits_1_only_on_a_failure(
    tmp_path, monkeypatch, capsys, request, worker_leaves, code
):
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"audio")

    def worker(record, lock, device):
        if worker_leaves == "done":
            record.update(state="done")
        elif worker_leaves == "failed":
            record.fail(Failure("dead", "gone"))
        else:
            request.addfinalizer(partial(os.close, os.dup(lock)))

    monkeypatch.setattr(cli, "_start_worker", worker)
    assert cli.get(Settings(library=tmp_path / "library"), str(audio), None, 0) == code
    assert json.loads(capsys.readouterr().out)["state"] == worker_leaves


def test_get_waits_for_a_result_inside_its_wait(tmp_path, monkeypatch, capsys, request):
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"audio")
    started = []

    def worker(record, lock, device):
        request.addfinalizer(partial(os.close, os.dup(lock)))
        started.append(record)

    monkeypatch.setattr(cli, "_start_worker", worker)
    monkeypatch.setattr("unreel.cli.sleep", lambda _seconds: started[0].update(state="done"))
    assert cli.get(Settings(library=tmp_path / "library"), str(audio), None, 60) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "done"


def test_a_record_keeps_each_gap_once_and_puts_a_replaced_kind_last(tmp_path):
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir()
    record.update(gaps=["suspect: 0 to 30 s: an old mark", "no audio track"])
    record.add_gap("no speech found")
    record.add_gap("no speech found")
    record.replace_gaps("suspect", ["suspect: 30 to 60 s: a new mark"])
    status = record.status()
    assert status is not None
    assert status["gaps"] == ["no audio track", "no speech found", "suspect: 30 to 60 s: a new mark"]
    assert suspect_notes(status) == ["30 to 60 s: a new mark"]
