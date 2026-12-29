import json

import pytest

from unreel.cli import show
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import held, write_jsonl

REEL = "https://www.instagram.com/reel/ABC123/"


def library(tmp_path, id, state, **files):
    folder = tmp_path / id
    folder.mkdir(parents=True)
    status = {
        "id": id,
        "state": state,
        "stage": "record" if state == "done" else "words",
        "progress": None,
        "error": {"reason": "dead", "detail": "gone"} if state == "failed" else None,
        "attempts": 1,
        "source": {"kind": "url", "ref": REEL},
        "lang": "he",
        "gaps": ["screen not read: no video", "suspect: one line repeats"],
    }
    (folder / "status.json").write_text(json.dumps(status))
    for name, rows in files.items():
        write_jsonl(folder / f"{name}.jsonl", rows)
    return Settings(library=tmp_path)


def test_a_finished_record_holds_its_lines_metadata_and_gaps(tmp_path):
    said = [{"start": 0.0, "end": 2.0, "text": "שלום"}, {"start": 2.0, "end": 3.5, "text": "again"}]
    settings = library(tmp_path, "abc", "done", transcript=said, screen=[{"start": 4.0, "text": "/plugin install"}])
    (tmp_path / "abc" / "metadata.json").write_text(json.dumps({"title": "a reel", "duration": 3.5}))
    shown = show(settings, "abc")
    assert (shown["state"], shown["lang"], shown["source"]["ref"]) == ("done", "he", REEL)
    assert shown["metadata"] == {"title": "a reel", "duration": 3.5}
    assert shown["transcript"] == said
    assert shown["screen_text"] == [{"start": 4.0, "text": "/plugin install"}]
    assert shown["gaps"] == ["screen not read: no video", "suspect: one line repeats"]
    assert shown["suspect"] == ["one line repeats"]


@pytest.mark.parametrize(
    "state, read, expected",
    [
        pytest.param(
            "running",
            lambda shown: (shown["state"], shown["error"], shown["transcript"], shown["screen_text"]),
            ("running", None, None, None),
            id="a_running_record_answers_with_its_state_before_its_lines_exist",
        ),
        pytest.param(
            "failed",
            lambda shown: (shown["state"], shown["error"]["reason"], shown["transcript"]),
            ("failed", "dead", None),
            id="a_failed_record_answers_with_its_reason",
        ),
    ],
)
def test_a_record_not_done_answers_with_its_state(tmp_path, state, read, expected):
    settings = library(tmp_path, "abc", state)
    with held(tmp_path / "abc" / ".lock"):
        assert read(show(settings, "abc")) == expected


def test_a_silent_reel_has_an_empty_transcript_not_a_missing_one(tmp_path):
    shown = show(library(tmp_path, "abc", "done", transcript=[], screen=[]), "abc")
    assert (shown["transcript"], shown["ocr"], shown["screen_text"]) == ([], None, [])


def test_a_link_finds_the_record_it_made(tmp_path):
    settings = library(tmp_path, source_for(REEL).id, "done", transcript=[{"start": 0.0, "end": 1.0, "text": "hi"}])
    assert show(settings, REEL + "?igsh=xyz")["transcript"] == [{"start": 0.0, "end": 1.0, "text": "hi"}]


@pytest.mark.parametrize("arg", ["nope", "../lib/abc", "https://example.com/never-saved"])
def test_an_unknown_link_or_id_is_refused(tmp_path, run_cli, arg):
    settings = library(tmp_path / "lib", "abc", "done")
    with pytest.raises(SystemExit, match="no record"):
        run_cli(settings, "show", arg)


@pytest.mark.parametrize(
    "kept, listed",
    [
        pytest.param(
            ("000065000.jpg", "000004033.jpg"),
            [(0.0, 4.033, "000004033.jpg"), (4.033, 65.0, "000065000.jpg")],
            id="each_kept_frame_says_from_the_frame_before_to_its_own_time_and_its_path_in_the_record",
        ),
        pytest.param(None, [], id="a_record_with_no_kept_frames_lists_none"),
    ],
)
def test_the_kept_frames_are_listed_with_the_time_they_stand_for_and_path(tmp_path, kept, listed):
    settings = library(tmp_path, "abc", "done", transcript=[], screen=[])
    frames = tmp_path / "abc" / "pictures"
    if kept is not None:
        frames.mkdir()
        for name in kept:
            (frames / name).write_bytes(b"jpg")
    assert show(settings, "abc")["pictures"] == [
        {"from": begin, "to": end, "file": f"pictures/{name}"} for begin, end, name in listed
    ]


def test_a_posts_pictures_are_listed_in_item_order_a_still_as_its_item_and_a_video_as_its_slides(tmp_path):
    settings = library(tmp_path, "abc", "done", transcript=[], screen=[])
    frames = tmp_path / "abc" / "pictures"
    frames.mkdir()
    for name in ("item-10.jpg", "item-2-000004000.jpg", "item-1.jpg", "item-2-000001500.jpg"):
        (frames / name).write_bytes(b"jpg")
    assert show(settings, "abc")["pictures"] == [
        {"item": 1, "file": "pictures/item-1.jpg"},
        {"item": 2, "from": 0.0, "to": 1.5, "file": "pictures/item-2-000001500.jpg"},
        {"item": 2, "from": 1.5, "to": 4.0, "file": "pictures/item-2-000004000.jpg"},
        {"item": 10, "file": "pictures/item-10.jpg"},
    ]


def test_the_ocr_most_lines_share_is_named_once_and_a_line_of_another_names_its_own(tmp_path):
    vision = {"start": 1.0, "text": "Revenue", "ocr": "apple-vision"}
    lines = [
        vision,
        {"start": 2.0, "text": "הכנסות", "ocr": "surya-2.5"},
        {"start": 3.0, "text": "רווח", "ocr": "surya-2.5"},
    ]
    shown = show(library(tmp_path, "abc", "done", screen=lines), "abc")
    assert shown["ocr"] == "surya-2.5"
    assert shown["screen_text"] == [vision, {"start": 2.0, "text": "הכנסות"}, {"start": 3.0, "text": "רווח"}]
