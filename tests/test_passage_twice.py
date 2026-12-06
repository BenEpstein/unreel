import json

import pytest

from unreel import cli
from unreel.model.words import drop_duplicates
from unreel.settings import Settings
from unreel.store import Record

OPENING = "Good morning everyone, today I want to tell you about my grandmother's bread."
COPY = (
    "She baked it every Friday before sunrise, and the whole street could smell it. The secret was a slow dough "
    "that rested overnight in a cold kitchen, and she never measured the flo"
)
PASSAGE = (
    "She baked it every Friday before dawn, and the whole street could smell it. The secret was a slow dough "
    "that rested overnight in a cold kitchen, and she never measured the flour, she just knew it by hand."
)
CLOSING = "When I tried it myself the first time, it came out flat as a plate, so I called my mother and we laughed."
HEARD = [
    {"start": 0.15, "end": 3.59, "text": OPENING},
    {"start": 4.17, "end": 4.27, "text": COPY},
    {"start": 4.17, "end": 34.18, "text": PASSAGE},
    {"start": 34.18, "end": 59.38, "text": CLOSING},
]
ONCE = [
    {"start": 0.15, "end": 3.59, "text": OPENING},
    {"start": 4.17, "end": 34.18, "text": PASSAGE},
    {"start": 34.18, "end": 59.38, "text": CLOSING},
]


def transcript(record):
    return [json.loads(line) for line in record.transcript_file.read_text().splitlines()]


def test_a_job_writes_the_line_once_and_logs_the_duplicate_whisper_cpp_wrote(home):
    shown = home.read(home.talk([(line["start"], line["end"], line["text"]) for line in HEARD]), "--lang", "en")
    assert shown["transcript"] == ONCE
    (dropped,) = home.log(shown["id"], "duplicate_dropped")
    assert (dropped["start"], dropped["end"], dropped["words"], dropped["text"]) == (4.17, 4.27, 33, COPY)


def test_recheck_repairs_a_finished_record_once(tmp_path, events):
    settings = Settings(library=tmp_path)
    record = Record(settings, "abc")
    record.chunks.mkdir(parents=True)
    heard = [HEARD[0], {**HEARD[1], "text": COPY + "�"}, *HEARD[2:]]
    chunk = {"index": 0, "start": 0.0, "end": 60.0, "source": "whisper", "lang": "he", "lines": heard}
    chunk["garbled_chars"] = 1
    (record.chunks / "0000.json").write_text(json.dumps(chunk))
    record.transcript_file.write_text("".join(json.dumps(seg) + "\n" for seg in heard))
    record.metadata_file.write_text(json.dumps({"title": "bread", "transcript": {"lines": 4}}))
    gaps = ["1 characters came out of Whisper as broken UTF-8"]
    record.update(state="done", stage="record", lang=None, gaps=gaps, error=None, source={"kind": "url", "ref": "abc"})

    assert cli.recheck(settings)["repaired"] == 1
    assert transcript(record) == ONCE
    assert record.metadata() == {
        "title": "bread",
        "transcript": {"source": "whisper", "langs": ["he"], "lines": 3, "chunks": 1},
    }
    status = record.status()
    assert status is not None
    assert status["gaps"] == []
    assert cli.recheck(settings)["repaired"] == 0
    assert len(events(record, "duplicate_dropped")) == 1


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(
            [{"start": 4.17, "end": 13.0, "text": COPY}, {"start": 13.0, "end": 22.0, "text": COPY}],
            id="a speaker who says the same passage twice",
        ),
        pytest.param(
            [{"start": 4.17, "end": 4.27, "text": COPY}, {"start": 4.17, "end": 34.18, "text": CLOSING}],
            id="a segment too short for its words, followed by other words",
        ),
        pytest.param(
            [{"start": 4.17, "end": 4.27, "text": COPY}, {"start": 4.27, "end": 34.18, "text": PASSAGE}],
            id="the same words again, right after a segment too short for them",
        ),
    ],
)
def test_only_a_duplicate_of_the_audio_the_next_line_covers_is_dropped(tmp_path, lines):
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir()
    assert drop_duplicates(record, lines) == lines
    assert not record.events.record_file.exists()
