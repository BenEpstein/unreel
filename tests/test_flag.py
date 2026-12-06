import json
from datetime import datetime, timedelta

import pytest

from unreel import cli
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import Record


@pytest.fixture
def settings(tmp_path):
    settings = Settings(library=tmp_path / "library")
    record = Record(settings, "abc")
    record.folder.mkdir(parents=True)
    record.update(state="done", gaps=[])
    return settings


def without_time(rows):
    return [{key: value for key, value in row.items() if key != "ts"} for row in rows]


def test_a_flag_lands_in_the_list_and_in_the_record_log(settings):
    cli.flag(settings, "abc", 75.0, "says Claude code, the screen shows Claude Code")
    cli.flag(settings, "abc", None, "the whole transcript is in the wrong language")
    stored = [
        {"id": "abc", "event": "flag", "at": 75.0, "note": "says Claude code, the screen shows Claude Code"},
        {"id": "abc", "event": "flag", "at": None, "note": "the whole transcript is in the wrong language"},
    ]
    assert without_time(cli.flags(settings)) == stored
    item_log = Record(settings, "abc").events.record_file.read_text().splitlines()
    assert without_time(json.loads(line) for line in item_log) == stored
    assert cli.status(settings)["flags"] == 2


@pytest.mark.parametrize("id", ["nope", "abc/", "../library/abc", "{outside}"])
def test_a_flag_on_anything_but_a_record_of_this_library_is_refused(settings, tmp_path, id):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "status.json").write_text('{"state": "done"}')
    with pytest.raises(SystemExit, match="no record"):
        cli.flag(settings, id.format(outside=outside), 1.0, "wrong")
    assert cli.flags(settings) == []
    assert not (outside / "log.jsonl").exists()


@pytest.mark.parametrize("text, expected", [("75", 75.0), ("75.5", 75.5), ("1:15", 75.0), ("1:02:03", 3723.0)])
def test_a_time_is_seconds_or_a_clock_reading(text, expected):
    assert cli.seconds(text) == expected


@pytest.mark.parametrize("text", ["soon", "-5", "1:2:3:4", "", "nan", "inf"])
def test_a_time_that_is_not_one_is_refused(text):
    with pytest.raises(ValueError):
        cli.seconds(text)


def test_the_command_line_flags_and_lists(settings, run_cli, capsys):
    assert run_cli(settings, "flag", "abc", "--at", "1:15", "--note", " wrong name ") == 0
    capsys.readouterr()
    assert run_cli(settings, "flag", "--list") == 0
    (row,) = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert (row["id"], row["at"], row["note"]) == ("abc", 75.0, "wrong name")
    for extra in (["abc"], ["--note", "x"], ["--at", "3"]):
        with pytest.raises(SystemExit, match="--list takes no"):
            run_cli(settings, "flag", "--list", *extra)


@pytest.mark.parametrize("args", [["abc"], ["abc", "--note", "  "], ["--note", "wrong"]])
def test_the_command_line_refuses_a_flag_without_an_id_or_a_note(settings, run_cli, args):
    with pytest.raises(SystemExit, match="flag needs a link or id and --note"):
        run_cli(settings, "flag", *args)
    assert cli.flags(settings) == []


def test_the_command_line_lists_by_state_and_prints_one_record_log(settings, run_cli, capsys, monkeypatch):
    failed = Record(settings, "bad")
    failed.folder.mkdir()
    error = {"reason": "dead", "detail": "gone"}
    failed.update(
        state="failed", stage="fetch", error=error, gaps=[], source={"kind": "url", "ref": "https://a.test/v"}
    )
    failed.events.emit("request", decision="new")
    failed.worker_log.write_text("Traceback (most recent call last):\nValueError: boom\n")
    assert run_cli(settings, "list", "--state", "failed") == 0
    assert [json.loads(line)["id"] for line in capsys.readouterr().out.splitlines()] == ["bad"]
    monkeypatch.setattr(cli, "WORKER_LOG_CHARS", len("ValueError: boom\n"))
    assert run_cli(settings, "log", "bad") == 0
    *events, worker = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["decision"] for event in events] == ["new"]
    assert datetime.fromisoformat(worker.pop("ts")) > datetime.now().astimezone() - timedelta(minutes=1)
    assert worker == {"id": "bad", "event": "worker_log", "text": "ValueError: boom\n"}
    with pytest.raises(SystemExit, match="no log for nope"):
        run_cli(settings, "log", "nope")


@pytest.mark.parametrize("id", ["../outside", "{outside}", ".."])
def test_the_command_line_prints_no_log_from_outside_the_library(settings, run_cli, capsys, tmp_path, id):
    outside = tmp_path / "outside"
    outside.mkdir()
    for folder in (outside, tmp_path):
        (folder / "log.jsonl").write_text('{"id": "secret"}\n')
    with pytest.raises(SystemExit, match="no log for"):
        run_cli(settings, "log", id.format(outside=outside))
    assert capsys.readouterr().out == ""


def test_flag_and_log_find_a_record_by_its_link_as_show_does(settings, run_cli, capsys):
    link = "https://www.instagram.com/reel/ABC123/"
    record = Record(settings, source_for(link).id)
    record.folder.mkdir()
    record.update(state="done", gaps=[])
    record.events.emit("request", decision="new")
    record.worker_log.touch()
    assert run_cli(settings, "flag", link + "?igsh=xyz", "--note", "wrong name") == 0
    assert json.loads(capsys.readouterr().out)["flagged"] == record.id
    assert run_cli(settings, "log", link) == 0
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(event["id"], event["event"]) for event in logged] == [(record.id, "request"), (record.id, "flag")]
    with pytest.raises(SystemExit, match=r"no log for https://example\.com/never-saved"):
        run_cli(settings, "log", "https://example.com/never-saved")


def test_log_prints_a_refused_request_that_left_no_status(settings, run_cli, capsys):
    refused = Record(settings, "new")
    refused.folder.mkdir()
    refused.events.emit("request", decision="refused")
    assert run_cli(settings, "log", "new") == 0
    assert [json.loads(line)["decision"] for line in capsys.readouterr().out.splitlines()] == ["refused"]
    with pytest.raises(SystemExit, match="no record new"):
        run_cli(settings, "flag", "new", "--note", "wrong")
