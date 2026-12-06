import json

import pytest

from unreel import cli
from unreel.model.suspect import cut_loops
from unreel.settings import Settings
from unreel.store import Record, read_json

LOOP = "So you can ask the tutor, and he " + "checks " * 11 + "checks. Great, then he joins the group."
ONCE = "So you can ask the tutor, and he checks. Great, then he joins the group."
MARK = 'suspect: 12 s: "checks", 1 word, came 12 times in a row in one line. The transcript keeps 1, 11 were cut'


def texts(file):
    return [json.loads(line)["text"] for line in file.read_text().splitlines()]


def gaps(record):
    status = record.status()
    assert status is not None
    return status["gaps"]


def test_a_job_writes_one_copy_of_a_loop_and_marks_the_cut(home):
    talk = home.talk([(1.0, 9.0, "Do you have two more minutes? Sure."), (12.0, 29.0, LOOP)])
    shown = home.read(talk, "--lang", "en", gaps=[MARK])
    assert [line["text"] for line in shown["transcript"]] == ["Do you have two more minutes? Sure.", ONCE]
    heard = read_json(Record(home.settings, shown["id"]).chunks / "0000.json")
    assert heard["lines"][1]["text"] == LOOP


def test_setup_cuts_a_finished_record_and_the_words_come_back_without_the_rule(tmp_path, monkeypatch, run_cli, capsys):
    settings = Settings(library=tmp_path)
    record = Record(settings, "abc")
    record.chunks.mkdir(parents=True)
    heard = [{"start": 12.0, "end": 29.0, "text": LOOP}]
    chunk = {"index": 0, "start": 0.0, "end": 30.0, "source": "whisper", "lang": "en", "lines": heard}
    (record.chunks / "0000.json").write_text(json.dumps(chunk))
    record.transcript_file.write_text(json.dumps(heard[0]) + "\n")
    record.metadata_file.write_text(json.dumps({"title": "tutor"}))
    record.update(state="done", stage="record", lang=None, gaps=[], error=None, source={"kind": "url", "ref": "abc"})

    monkeypatch.setattr(cli, "setup", lambda settings, turn, with_funnel, **_: [])
    assert run_cli(settings, "setup") == 0
    assert json.loads(capsys.readouterr().out)["recheck"]["repaired"] == 1
    assert texts(record.transcript_file) == [ONCE]
    assert gaps(record) == [MARK]
    assert cli.recheck(settings)["repaired"] == 0

    monkeypatch.setattr("unreel.model.suspect.REPEATS", 1000)
    assert cli.recheck(settings)["repaired"] == 1
    assert texts(record.transcript_file) == [LOOP]
    assert gaps(record) == []


@pytest.mark.parametrize(
    "text, kept",
    [
        pytest.param("We said " + "thank you, " * 10 + "and left.", "We said thank you, and left.", id="two words"),
        pytest.param("ありがとう。" * 12 + "またね", "ありがとう。またね", id="a script with no spaces"),
        pytest.param("no " * 8 + "no, stop.", "no " * 8 + "no, stop.", id="a word said 9 times stays"),
        pytest.param("  Sure.\t", "  Sure.\t", id="a passage with no loop keeps every character"),
    ],
)
def test_a_loop_keeps_its_last_copy(text, kept):
    assert cut_loops(text)[0] == kept


def test_the_same_line_in_separate_passages_stays(home):
    talk = home.talk([(float(i), i + 0.9, "Thank you.") for i in range(12)])
    shown = home.read(talk, "--lang", "en", gaps=['suspect: 0 to 13 s: "thank you" comes 12 times in a row'])
    assert [line["text"] for line in shown["transcript"]] == ["Thank you."] * 12


def test_a_duplicate_line_that_loops_is_dropped(home):
    copy = "So you can ask the tutor, and he " + "checks " * 30
    passage = "So you can ask the tutor, and he checks it. Great, then he joins the group and writes to you."
    shown = home.read(home.talk([(10.0, 10.1, copy), (10.0, 25.0, passage)]), "--lang", "en")
    assert [line["text"] for line in shown["transcript"]] == [passage]
    assert len(home.log(shown["id"], "duplicate_dropped")) == 1
