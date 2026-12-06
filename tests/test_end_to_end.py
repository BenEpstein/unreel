"""The real `unreel` command end to end, once per link kind on its recording and once for a file."""

import json
from itertools import groupby

import pytest
import tool
import ytdlp
from fake_home import GENERAL, MADE, SAID, SHOWN, WAIT_S

from links import KINDS, Kind
from unreel.store import fold


def test_a_file_is_heard_in_the_language_it_is_given(home, tmp_path):
    talk = tmp_path / "talk.mp4"
    talk.write_text(json.dumps(MADE))
    shown = home.read(str(talk), "--lang", "en")
    assert shown["metadata"]["source_type"] == "file"
    assert [line["text"] for line in shown["transcript"]] == SAID
    assert {line["text"] for line in shown["screen_text"]} == {SHOWN}
    assert home.models_asked() == [{"model": GENERAL, "lang": "en"}]


def test_an_image_file_is_read_as_one_picture_and_stays_where_it_was(home, tmp_path):
    card = tmp_path / "card.jpg"
    tool.frame(card, SHOWN)
    handed = card.read_bytes()
    shown = home.read(str(card), gaps=["no audio track: an image"])
    assert shown["metadata"]["source_type"] == "file"
    assert shown["transcript"] == []
    assert [(line["item"], line["text"]) for line in shown["screen_text"]] == [(1, SHOWN)]
    assert [picture["item"] for picture in shown["pictures"]] == [1]
    assert home.models_asked() == []
    assert card.read_bytes() == handed


def test_a_pdf_file_is_read_from_its_own_text_page_by_page(home, tmp_path):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [[SHOWN, SHOWN], ["the second page of the paper"]])
    shown = home.read(str(paper), gaps=["no audio track: a PDF"])
    assert shown["metadata"]["source_type"] == "file"
    assert shown["transcript"] == []
    assert [(line["item"], line["text"]) for line in shown["screen_text"]] == [
        (1, SHOWN),
        (2, "the second page of the paper"),
    ]
    assert shown["pictures"] == []
    assert home.models_asked() == []


def test_every_kind_of_link_has_its_recording():
    assert sorted(file.stem for file in ytdlp.RECORDINGS.glob("*.json")) == sorted(KINDS)


@pytest.mark.parametrize("name", sorted(KINDS))
def test_a_recorded_link_gives_back_what_its_kind_must(home, name):
    want: Kind = KINDS[name]
    recording = ytdlp.recording(name)
    home.replay(recording["answers"])
    home.make({**MADE, "video": want.picture, "audio": want.sound})
    if want.fails:
        got = home.unreel(recording["link"], "--wait", str(WAIT_S), code=1)
        assert (got["state"], got["error"]["reason"]) == ("failed", want.fails)
        assert home.unread() == []
        return
    shown = home.read(recording["link"], gaps=list(want.gaps))
    assert home.unread() == []
    assert not (home.settings.scratch / shown["id"]).exists()
    assert shown["metadata"]["source_type"] == want.source_type
    assert fold(want.says) in fold(shown["metadata"].get("description") or shown["metadata"]["title"])
    heard = want.source_type == "video" and want.sound
    played = [n for n, item in enumerate(want.items, start=1) if item == "video"]
    assert [line["text"] for line in shown["transcript"]] == SAID * (heard + len(played))
    assert [line.get("item") for line in shown["transcript"]] == [None] * len(SAID) * heard + [
        n for n in played for _ in SAID
    ]
    whisper = (heard and not want.captions) + len(played)
    assert home.models_asked() == [{"model": GENERAL, "lang": "auto"}] * whisper
    assert {line["text"] for line in shown["screen_text"]} == ({SHOWN} if want.picture else set())
    words = ["captions" if want.captions else "media"] if want.source_type in ("video", "image", "pdf") else []
    screen = ["video"] if want.source_type == "video" and want.picture else []
    post = [*(f"media-{n}" for n in played), "images", *(f"video-{n}" for n in played)]
    assert home.downloads() == (post if want.items else [*words, *screen])
    items = [1] if want.source_type in ("image", "pdf") else list(range(1, len(want.items) + 1))
    if items:
        assert [line["item"] for line in shown["screen_text"]] == items
        # A PDF page with its own text is read from it, and keeps no picture.
        kept = [picture["item"] for picture in shown["pictures"]]
        assert [item for item, _ in groupby(kept)] == ([] if want.source_type == "pdf" else items)
        stills = [n for n in items if n not in played]
        assert [kept.count(n) for n in stills] == [0 if want.source_type == "pdf" else 1] * len(stills)
        assert all(("from" in picture) == (picture["item"] in played) for picture in shown["pictures"])


SCENES = [
    "red apple orchard",
    "blue river bridge",
    "green forest trail",
    "orange desert dune",
    "purple mountain peak",
    "navy harbour crane",
    "olive garden gate",
    "teal ocean wave",
    "maroon brick tower",
    "gray city street",
]
END_CARD = "FINAL TABLE\nPress 3 sets 10 reps\nRaise 4 sets 15 reps\nFlyes 3 sets 12 reps"


def test_every_scene_of_a_video_and_its_end_card_has_a_picture_taken_while_it_shows(home, tmp_path):
    shows = [
        *((4.0 * n, 4.0 * n + 4, scene) for n, scene in enumerate(SCENES)),
        (40.0, 42.0, "brown wooden cabin"),
        (42.0, 43.5, END_CARD),
    ]
    video = tmp_path / "scenes.mp4"
    video.write_text(json.dumps({**MADE, "duration": 43.5, "audio": False, "said": [], "screen": shows}))
    shown = home.read(str(video), gaps=["no audio track"])
    pictures = [(picture["from"], picture["to"]) for picture in shown["pictures"]]
    assert [any(start <= to < end for _, to in pictures) for start, end, _ in shows] == [True] * len(shows)
    assert pictures[-1] == (40.0, 42.0)
