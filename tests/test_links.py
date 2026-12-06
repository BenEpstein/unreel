import json
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import tool
from PIL import Image

import links
from links import KINDS, NO_EXAMPLE, Kind, Seen, differences, picked, seen, site_of, write
from unreel.model.guard import Job, Result
from unreel.settings import Settings
from unreel.sites import SITES
from unreel.store import Failure, Record

REEL = Kind("https://www.instagram.com/reel/x/", "video", "the end of the caption", length_s=30.0)


def test_a_link_that_gives_back_what_its_kind_must_differs_in_nothing():
    assert differences(REEL, Seen("video", "A caption, to THE END of the caption!", (), 30.9, True, False, True)) == []


def test_each_difference_from_its_kind_is_named():
    got = differences(REEL, Seen("carousel", "a caption cut at 280", ("video", "image"), 31.5, False, True, True))
    assert got == [
        "a carousel, not a video",
        "its text lacks 'the end of the caption': 'a caption cut at 280'",
        "items ['video', 'image'], not []",
        "31.5 s long, not 30.0 s",
        "no sound",
        "captions",
    ]


def test_every_site_has_a_link_kind_or_says_why_it_has_none():
    with_a_kind = {site_of(kind) for kind in KINDS.values()}
    assert [site.hosts[0] for site in SITES if (site in with_a_kind) == (site in NO_EXAMPLE)] == []


def test_every_kind_that_is_read_names_words_of_its_text():
    assert [name for name, kind in KINDS.items() if not kind.says and not kind.fails] == []


def test_a_site_is_named_by_any_of_its_hosts():
    assert picked([], "twitch.tv") == ["twitch"]


def test_a_recording_that_names_the_cdn_edge_that_served_this_mac_is_refused():
    answer = {"out": {"formats": [{"url": "https://video-tlv3-1.xx.fbcdn.net/v/t42/clip.mp4"}]}}
    with pytest.raises(SystemExit, match="tlv3-1"):
        write("planted", {"link": "https://www.facebook.com/watch/?v=1", "answers": [answer]})


PROBED = {
    "format": {"format_name": "mov", "duration": "5.0"},
    "streams": [{"codec_type": "audio", "disposition": {"attached_pic": 0}}],
}
DIRECT_IMAGE = {"direct": True, "ext": "png", "webpage_url": "https://example.com/card.png", "title": "card"}
IMAGE_POST = {"webpage_url": "https://www.instagram.com/p/AAAAAAAAAAA/", "description": "a caption"}
VIDEO = {"webpage_url": "https://www.youtube.com/watch?v=AAAAAAAAAAA", "title": "a talk", "duration": 5.0}


def a_card(out: Path) -> None:
    Image.new("RGB", (8, 8)).save(out, format="PNG")


def a_report(out: Path) -> None:
    tool.pdf(out, [["a report of its own text"]])


@pytest.mark.parametrize(
    "found, serve, want",
    [
        (DIRECT_IMAGE, a_card, Seen("image", "card", (), None, None, False, True)),
        (
            {
                **DIRECT_IMAGE,
                "ext": "unknown_video",
                "webpage_url": "https://example.com/report.pdf",
                "title": "report",
            },
            a_report,
            Seen("pdf", "report", (), None, None, False, True),
        ),
        (
            {**IMAGE_POST, "thumbnails": [{"url": "https://a.example/1", "width": 1080}]},
            a_card,
            Seen("image post", "a caption", ("image",), None, None, False, True),
        ),
        ({**VIDEO, "formats": [{"vcodec": "avc1"}]}, a_card, Seen("video", "a talk", (), 5.0, True, False, True)),
    ],
    ids=["direct_image", "direct_pdf", "image_post", "video"],
)
def test_what_a_save_downloads_before_its_models_names_its_source_type_and_picture(
    tmp_path, monkeypatch, found, serve, want
):
    record = Record(Settings(library=tmp_path / "library", tools=tmp_path / "tools"), "abc")
    record.scratch.mkdir(parents=True)
    (record.scratch / "info.json").write_text(json.dumps(found))

    def tools(job, cmd, log, *args, **kwargs):
        if "-o" not in cmd:
            return Result(0, json.dumps(PROBED), "", 0)
        out = Path(str(cmd[cmd.index("-o") + 1]).replace("%(playlist_index|1)s", "1") % {"ext": "png"})
        serve(out)
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", tools)
    assert seen(Job(record, time.monotonic() + 60, -1), found, False) == want


def test_a_hand_run_keeps_only_a_passing_kind_s_recording_and_shows_what_a_wrong_read_saw(monkeypatch, capsys):
    image, text = KINDS["image"], KINDS["x-text"]
    answers = {
        image.link: Seen("image", image.says, (), None, None, False, True),
        text.link: Seen("video", text.says, text.items, text.length_s, text.sound, text.captions, text.picture),
        KINDS["x-video"].link: Failure("fetch_error", "a crash"),
    }
    monkeypatch.setattr(links, "checked", lambda want: (answers[want.link], {}))
    kept: list[str] = []
    monkeypatch.setattr(links, "write", lambda name, recording: kept.append(name))
    assert links.check(["image", "x-text", "x-video"], record=True) == 2
    assert links.check(["image"], record=False) == 0
    said = [line.split()[:2] for line in capsys.readouterr().out.splitlines()]
    assert kept == ["image"]
    assert said[-1] == ["no", "site"]
    assert said[:6] == [
        ["ok", "image"],
        ["FAIL", "x-text"],
        ["a", "video,"],
        ["seen:", "Seen(source_type='video',"],
        ["FAIL", "x-video"],
        ["fetch_error:", "a"],
    ]


def test_a_failed_kind_names_a_link_by_its_host_only(monkeypatch, capsys):
    detail = "the video at https://video.twimg.com/ext_tw_video/1/pu/vid/720x1280/a.mp4?tag=12 is empty"
    monkeypatch.setattr(links, "checked", lambda want: (Failure("fetch_error", detail), {}))
    links.check(["x-video"], record=False, as_json=True)
    assert json.loads(capsys.readouterr().out)["seen"] == "fetch_error: the video at video.twimg.com is empty"


def test_a_mac_with_no_headroom_for_a_kind_is_a_failure_of_that_kind_not_of_the_check(monkeypatch):
    @contextmanager
    def no_headroom(record, kind):
        raise Failure("no_headroom", "memory stayed low")
        yield

    monkeypatch.setattr(links, "holding_the_turn", no_headroom)
    got, recording = links.checked(KINDS["x-video"])
    assert isinstance(got, Failure)
    assert (got.reason, got.detail, recording["answers"]) == ("no_headroom", "memory stayed low", [])
