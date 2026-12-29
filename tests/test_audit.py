import argparse
import fcntl
import json
import os
import sys
import threading
from datetime import datetime, timedelta
from typing import Any

import anyio
import pytest
from fake_command import Command
from fake_home import MADE, Home
from mcp import Client
from mcp.types import Implementation

from unreel import audit, cli, door_setup, funnel, job, mcp
from unreel.settings import Settings
from unreel.store import Failure, Record, read_jsonl


def audit_lines(home: Home) -> list[dict[str, Any]]:
    return [json.loads(line) for line in home._run(("log", "--last=1000"), 0).stdout.splitlines()]


def test_a_read_its_job_and_its_record_log_name_one_another(home, tmp_path):
    talk = tmp_path / "talk.m4a"
    talk.write_text(json.dumps(MADE))
    id = home.read(str(talk))["id"]
    lines = {line["command"]: line for line in audit_lines(home)}
    read, work, show = lines["read"], lines["_work"], lines["show"]
    assert {key: read[key] for key in ("via", "record", "outcome", "exit", "error", "under")} == {
        "via": "cli",
        "record": id,
        "outcome": "answered",
        "exit": 0,
        "error": None,
        "under": None,
    }
    assert read["args"]["source"] == str(talk)
    assert read["result"] == {"state": "done", "reason": None}
    assert (work["record"], work["under"], work["result"]["state"]) == (id, read["call"], "done")
    assert show["record"] == id
    assert [row["call"] for row in home.log(id, "request")] == [read["call"]]


def test_a_refused_command_leaves_its_words_and_a_crash_its_error(run_cli, tmp_path, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    with pytest.raises(SystemExit, match="no record x"):
        run_cli(settings, "show", "x" * 600)

    def broken(settings):
        raise ValueError("boom")

    monkeypatch.setattr(cli, "status", broken)
    with pytest.raises(ValueError):
        run_cli(settings, "status")
    refused, crashed = read_jsonl(audit.log_file(settings))
    assert (refused["command"], refused["outcome"], refused["exit"]) == ("show", "refused", 1)
    assert refused["error"] == f"no record {'x' * 600} in {settings.library}"[:500]
    assert (crashed["command"], crashed["outcome"], crashed["exit"], crashed["error"]) == (
        "status",
        "failed",
        1,
        "ValueError('boom')",
    )


def test_a_link_is_kept_without_its_login_and_a_note_or_a_token_never(home, run_cli, tmp_path):
    talk = tmp_path / "talk.m4a"
    talk.write_text(json.dumps(MADE))
    id = home.read(str(talk))["id"]
    home._run(("flag", id, "--note", "the kettle is green"), 0)
    token = json.loads(home._run(("token", "claude-ai"), 0).stdout)["x-api-key"]
    home._run(("https://someone:hunter2@example.com/v.mp4?v=1&utm_source=feed", "--wait", "0"), 1)
    kept = audit.log_file(home.settings).read_text()
    for private in ("green", token, "hunter2", "utm_source"):
        assert private not in kept
    flag, made, link = audit_lines(home)[-3:]
    assert (flag["args"], flag["record"]) == ({"source": id, "at": None, "list": False}, id)
    assert made["args"] == {"name": "claude-ai", "cancel": False}
    assert link["args"]["source"] == "https://example.com/v.mp4?v=1"


def test_log_without_a_record_reads_the_audit_log_by_its_filters(run_cli, tmp_path, monkeypatch, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    with monkeypatch.context() as earlier:
        earlier.setattr(audit, "now", lambda: (datetime.now().astimezone() - timedelta(hours=3)).isoformat())
        run_cli(settings, "settings")
    run_cli(settings, "status")
    with pytest.raises(SystemExit):
        run_cli(settings, "show", "nope")
    capsys.readouterr()

    def logged(*filters: str) -> list[str]:
        run_cli(settings, "log", *filters)
        return [json.loads(line)["command"] for line in capsys.readouterr().out.splitlines()]

    assert logged() == ["settings", "status", "show"]
    assert logged("--since", "1h") == ["status", "show", "log"]
    assert logged("--errors") == ["show"]
    assert logged("--command", "status") == ["status"]
    assert logged("--via", "mcp") == []
    assert logged("--last", "2") == ["log", "log"]
    for given in ("--errors", "--last=5", "--of=door"):
        with pytest.raises(SystemExit, match="log <link or id> prints the record log"):
            run_cli(settings, "log", "nope", given)


def test_log_of_the_library_door_or_funnel_reads_its_last_lines_by_the_filters_that_fit(
    run_cli, tmp_path, capsys, monkeypatch
):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    settings.library.mkdir()
    settings.tools.mkdir()
    at = datetime.now().astimezone()

    class Now(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "Now":
            return cls.fromisoformat(at.isoformat())

    monkeypatch.setattr(cli, "datetime", Now)
    rows = [
        (at - timedelta(hours=3), None, "guard"),
        (at, "talk", "heartbeat"),
        (at - timedelta(hours=1), None, "request"),
        (at, None, "search"),
    ]
    lines = [
        json.dumps({"ts": ts.isoformat(), "id": id, "event": event, "said": "a\u2028b\x85c"}, ensure_ascii=False)
        for ts, id, event in rows
    ]
    settings.library_log.write_text("\n".join(lines) + "\n")
    door_setup.log_file(settings).write_text("one\ntwo\nthree\n")

    def logged(*filters: str) -> list[str]:
        run_cli(settings, "log", *filters)
        out: str = capsys.readouterr().out
        return out.removesuffix("\n").split("\n")

    assert [json.loads(line)["event"] for line in logged("--of", "library")] == ["guard", "request", "search"]
    assert [json.loads(line)["event"] for line in logged("--of", "library", "--since", "1h")] == ["request", "search"]
    assert [json.loads(line)["event"] for line in logged("--of", "library", "--last", "1")] == ["search"]
    assert logged("--of", "door", "--last", "2") == ["two", "three"]
    with pytest.raises(SystemExit, match="the door log takes --last, never --since, --errors"):
        run_cli(settings, "log", "--of", "door", "--since", "1h", "--errors")
    with pytest.raises(SystemExit, match=f"no funnel log at {funnel.log_file(settings)}"):
        run_cli(settings, "log", "--of", "funnel")


def test_a_line_that_cannot_be_written_leaves_the_command_its_own_outcome_and_says_so(run_cli, tmp_path, capsys):
    library = tmp_path / "library"
    library.write_text("a file where the library would be")
    assert run_cli(Settings(library=library, tools=tmp_path / "tools"), "settings") == 0
    said = capsys.readouterr()
    assert json.loads(said.out)["settings"]["library"]["value"] == str(library)
    assert said.err.startswith("unreel: the audit line of settings was not written: ")


def test_the_audit_log_keeps_the_newest_lines_in_two_files_at_most(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "ROTATE_AT_BYTES", 200)
    file = tmp_path / "audit.jsonl"
    for n in range(40):
        audit.write(file, {"n": n, "pad": "x" * 30})
    assert sorted(path.name for path in tmp_path.iterdir()) == ["audit.1.jsonl", "audit.jsonl"]
    kept = [row["n"] for row in audit._rows(file)]
    assert kept == list(range(40 - len(kept), 40))
    line = len(json.dumps({"n": 10, "pad": "x" * 30})) + 1
    assert sum(path.stat().st_size for path in tmp_path.iterdir()) <= 2 * (200 + line)


def test_a_line_at_the_size_limit_stays_and_the_next_moves_the_file_to_the_older(tmp_path, monkeypatch):
    file = tmp_path / "audit.jsonl"
    line = len(json.dumps({"n": 0})) + 1
    monkeypatch.setattr(audit, "ROTATE_AT_BYTES", 2 * line)
    audit.write(file, {"n": 0})
    audit.write(file, {"n": 1})
    assert not audit.older(file).exists()
    audit.write(file, {"n": 2})
    assert (read_jsonl(audit.older(file)), file.exists()) == ([{"n": 0}, {"n": 1}, {"n": 2}], False)


def test_a_writer_whose_file_another_already_rotated_keeps_the_older(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "ROTATE_AT_BYTES", 200)
    file = tmp_path / "audit.jsonl"
    while not audit.older(file).exists():
        audit.write(file, {"pad": "x" * 30})
    rotated = audit.older(file).stat().st_ino
    older = audit.older(file).read_text()
    audit._rotate_unless_rotated(file, rotated)
    audit.write(file, {"pad": "y"})
    audit._rotate_unless_rotated(file, rotated)
    assert (audit.older(file).read_text(), read_jsonl(file)) == (older, [{"pad": "y"}])


PRIVATE = {"note"}


def test_a_commands_line_keeps_each_of_its_arguments_but_a_flags_note():
    [commands] = [action for action in cli.parser()._actions if isinstance(action, argparse._SubParsersAction)]
    assert set(cli.AUDITED) == {*commands.choices, "read"}
    for name, kept in cli.AUDITED.items():
        given = dests(cli._read_parser() if name == "read" else commands.choices[name]) - {"help", "command"}
        assert set(kept) == given - PRIVATE, name


def dests(parser: argparse.ArgumentParser) -> set[str]:
    found = set()
    for action in parser._actions:
        found.add(action.dest)
        if isinstance(action, argparse._SubParsersAction):
            found |= {dest for sub in action.choices.values() for dest in dests(sub)}
    return found


def test_an_mcp_calls_line_keeps_each_of_its_arguments_but_a_flags_note():
    async def go():
        async with Client(mcp.server) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: set(tool.input_schema["properties"]) for tool in anyio.run(go)}
    for name, given in tools.items():
        assert set(mcp.audited(name)) == given - PRIVATE, name


def test_a_link_is_kept_as_the_library_log_keeps_it():
    given = {
        "source": "https://someone:hunter2@example.com/v.mp4?v=1&utm_source=feed",
        "id": "https://someone:hunter2@[bad",
        "name": "/talks/why?utm_source=1.m4a",
        "lang": "he",
        "at": 3.5,
        "note": "never",
    }
    assert audit.kept(given, ("source", "id", "name", "lang", "at")) == {
        "source": "https://example.com/v.mp4?v=1",
        "id": "https://[bad",
        "name": "/talks/why?utm_source=1.m4a",
        "lang": "he",
        "at": 3.5,
    }


def done_record(settings: Settings, id: str) -> Record:
    record = Record(settings, id)
    record.folder.mkdir(parents=True)
    record.transcript_file.write_text(json.dumps({"start": 0.0, "end": 1.0, "text": "the orange kettle"}) + "\n")
    record.metadata_file.write_text(json.dumps({"title": "a talk"}))
    record.update(
        state="done",
        stage="record",
        progress=None,
        attempts=1,
        lang="en",
        gaps=[],
        error=None,
        source={"kind": "url", "ref": id},
    )
    return record


def test_each_command_notes_the_record_it_was_about_and_a_short_result(run_cli, tmp_path, monkeypatch, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    done_record(settings, "talk")
    monkeypatch.setattr(cli, "setup", lambda settings, turn, with_funnel, **_: [])
    monkeypatch.setattr(job, "stop", lambda settings: [{"kind": "job", "library": "x", "id": "talk"}])
    commands = [
        ("show", "talk"),
        ("flag", "talk", "--note", "wrong"),
        ("log", "talk"),
        ("list",),
        ("stop",),
        ("setup",),
        ("log", "--command", "show"),
        ("forget", "talk"),
    ]
    printed = {}
    for argv in commands:
        assert run_cli(settings, *argv) == 0
        printed[argv[0]] = capsys.readouterr().out
    lines = read_jsonl(audit.log_file(settings))
    assert [(line["command"], line["record"], line["result"]) for line in lines] == [
        ("show", "talk", {}),
        ("flag", "talk", {}),
        ("log", "talk", {}),
        ("list", None, {"rows": 1}),
        ("stop", None, {"ended": 1}),
        ("setup", None, json.loads(printed["setup"])),
        ("log", None, {"rows": 1}),
        ("forget", "talk", {"forgot": 1}),
    ]
    assert audit.current_call() is None


def test_a_job_that_failed_is_a_failed_action_with_its_record_and_reason(run_cli, tmp_path, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    record = done_record(settings, "talk")
    monkeypatch.setattr(job, "work", lambda settings, id, device: record.fail(Failure("dead", "gone")))
    assert run_cli(settings, "_work", "talk") == 1
    [line] = read_jsonl(audit.log_file(settings))
    assert (line["command"], line["record"], line["outcome"], line["exit"]) == ("_work", "talk", "failed", 1)
    assert line["result"] == {"state": "failed", "reason": "dead"}


def test_a_settings_change_keeps_old_and_new(run_cli, tmp_path, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    run_cli(settings, "settings", "set", "max_waiting", "7")
    [line] = read_jsonl(audit.log_file(settings))
    assert (line["args"], line["result"]) == (
        {"action": "set", "name": "max_waiting", "value": "7"},
        {"old": 20, "new": 7},
    )


@pytest.mark.parametrize(
    ("argv", "outcome", "error", "exit"),
    [((), "refused", "exit 2", 2), (("list", "--bogus"), "refused", "exit 2", 2), (("--help",), "answered", None, 0)],
)
def test_an_exit_of_the_arguments_parser_is_logged_with_its_code(run_cli, tmp_path, capsys, argv, outcome, error, exit):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    with pytest.raises(SystemExit):
        run_cli(settings, *argv)
    [line] = read_jsonl(audit.log_file(settings))
    assert (line["outcome"], line["error"], line["exit"]) == (outcome, error, exit)


def test_a_refused_read_names_its_action_in_the_library_log(run_cli, tmp_path):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    with pytest.raises(SystemExit):
        run_cli(settings, "https://someone:pw@example.com/v.mp4")
    [line] = read_jsonl(audit.log_file(settings))
    [request] = read_jsonl(settings.library_log)
    assert (request["event"], request["call"]) == ("request", line["call"])


def test_the_audit_log_is_read_by_each_filter(run_cli, tmp_path, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    file = audit.log_file(settings)
    at = datetime.now().astimezone() - timedelta(hours=2)
    rows: list[dict[str, Any]] = [
        {"ts": (at - timedelta(seconds=1)).isoformat(), "via": "cli", "device": None, "record": None, "n": 0},
        {"ts": at.isoformat(), "via": "door", "device": "phone", "record": "talk", "n": 1},
        {"ts": at.isoformat(), "via": "door", "device": "laptop", "record": None, "n": 2},
    ]
    for row in rows:
        audit.write(file, {"command": "show", "outcome": "answered", **row})
    wanted = audit.Filter(at, None, None, None, None, False)
    assert [row["n"] for row in audit.read(file, wanted, 10)] == [1, 2]
    for flag, value, kept in [("--device", "phone", [1]), ("--record", "talk", [1]), ("--via", "door", [1, 2])]:
        run_cli(settings, "log", flag, value)
        assert [json.loads(line).get("n") for line in capsys.readouterr().out.splitlines()] == kept


@pytest.fixture
def library(tmp_path, monkeypatch):
    settings = tmp_path / "settings.toml"
    settings.write_text(f'library = "{tmp_path / "library"}"\n')
    monkeypatch.setenv("UNREEL_SETTINGS", str(settings))
    return tmp_path / "library"


def test_an_mcp_call_has_its_line_and_the_command_it_runs_is_told_it_runs_under_it(tmp_path, monkeypatch, library):
    monkeypatch.setattr(mcp, "COMMAND", (sys.executable, str(tmp_path / "stub.py")))
    command = Command(tmp_path)
    command.answer(err="no record nope\n", code=1)

    async def go():
        async with Client(mcp.server, client_info=Implementation(name="claude-code", version="1")) as client:
            await client.call_tool("show", {"id": "nope", "from": 3})

    anyio.run(go)
    [line] = read_jsonl(library / "audit.jsonl")
    assert {key: line[key] for key in ("via", "device", "agent", "command", "args", "outcome", "error")} == {
        "via": "mcp",
        "device": None,
        "agent": "claude-code",
        "command": "show",
        "args": {"id": "nope", "from": 3},
        "outcome": "refused",
        "error": "no record nope",
    }
    assert command.callers() == [{"via": "mcp", "device": None, "agent": "claude-code", "under": line["call"]}]


def test_an_mcp_call_the_sdk_refuses_is_logged_without_the_values_it_refused(tmp_path, monkeypatch, library):
    monkeypatch.setattr(mcp, "COMMAND", (sys.executable, str(tmp_path / "stub.py")))
    Command(tmp_path)

    async def go():
        async with Client(mcp.server) as client:
            await client.call_tool("flag", {"id": "x", "notes": "the secret kettle"})

    anyio.run(go)
    [line] = read_jsonl(library / "audit.jsonl")
    assert (line["command"], line["outcome"], line["error"]) == ("flag", "failed", "note: Field required")


def test_an_mcp_call_cancelled_while_it_runs_is_logged_as_failed(monkeypatch, library):
    async def never_ends(*args, **kwargs):
        await anyio.sleep_forever()

    monkeypatch.setattr(mcp, "unreel", never_ends)

    async def go():
        with anyio.move_on_after(0.1):
            await mcp.server.call_tool("status", {})

    anyio.run(go)
    [line] = read_jsonl(library / "audit.jsonl")
    assert (line["command"], line["outcome"]) == ("status", "failed")
    assert line["error"].startswith("CancelledError(")


def test_the_caller_an_unreel_is_told_is_on_its_line(run_cli, tmp_path, monkeypatch, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    told = {"via": "door", "device": "phone", "agent": "claude-ai", "under": "a1b2c3d4"}
    monkeypatch.setenv(audit.CALLER, json.dumps(told))
    run_cli(settings, "status")
    [line] = read_jsonl(audit.log_file(settings))
    assert {key: line[key] for key in told} == told


def test_a_read_names_the_record_it_made(run_cli, tmp_path, monkeypatch, capsys, hold):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    monkeypatch.setattr(cli, "_start_worker", lambda record, lock, device: hold(lock))
    run_cli(settings, "https://youtu.be/abcdefghijk", "--wait", "0")
    [made] = [folder.name for folder in settings.library.iterdir() if folder.is_dir()]
    [line] = read_jsonl(audit.log_file(settings))
    assert (line["record"], line["result"]["state"]) == (made, "running")


def test_an_mcp_call_leaves_no_action_behind_once_it_ends(tmp_path, monkeypatch, library):
    monkeypatch.setattr(mcp, "COMMAND", (sys.executable, str(tmp_path / "stub.py")))
    Command(tmp_path).answer("{}")

    async def go():
        await mcp.server.call_tool("status", {})
        return audit.current_call()

    assert anyio.run(go) is None


def test_a_rotation_waits_while_another_holds_the_library_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "ROTATE_AT_BYTES", 10)
    file = tmp_path / "audit.jsonl"
    held = os.open(tmp_path, os.O_RDONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    writer = threading.Thread(target=audit.write, args=(file, {"pad": "x" * 30}))
    writer.start()
    writer.join(0.3)
    assert writer.is_alive() and not audit.older(file).exists()
    os.close(held)
    writer.join(10)
    assert audit.older(file).exists()
