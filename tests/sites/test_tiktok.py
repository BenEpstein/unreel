import json
import time
from contextlib import nullcontext
from pathlib import Path

import pytest
from yt_dlp import YoutubeDL

from unreel import fetch, job
from unreel.fetch import classify
from unreel.model import words
from unreel.model.guard import Job, Result
from unreel.settings import Settings
from unreel.source import canonical_url
from unreel.store import Failure, Record

POST = "https://www.tiktok.com/@_/video/7676868860749827342"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.tiktok.com/@nasa/video/7676868860749827342",
        "https://www.tiktok.com/@nasa/video/7676868860749827342?is_from_webapp=1&sender_device=pc",
        "https://www.tiktok.com/@nasa/video/7676868860749827342/?_r=1&_t=ZS-8abc",
        "https://m.tiktok.com/v/7676868860749827342.html",
        "https://tiktok.com/@/video/7676868860749827342",
        "https://www.tiktok.com/share/video/7676868860749827342/",
        "https://www.tiktok.com/embed/7676868860749827342",
        "https://www.tiktok.com/embed/v2/7676868860749827342",
        "https://www.tiktokv.com/share/video/7676868860749827342",
        POST,
    ],
)
def test_every_form_of_a_post_is_one_link(url):
    assert canonical_url(url) == POST


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://www.tiktok.com/@nasa?is_from_webapp=1&sender_device=pc", "https://www.tiktok.com/@nasa"),
        ("https://vm.tiktok.com/ZMabc123/?_r=1", "https://vm.tiktok.com/ZMabc123/"),
        (
            "https://www.tiktok.com/@nasa/photo/7676868860749827342",
            "https://www.tiktok.com/@nasa/photo/7676868860749827342",
        ),
    ],
)
def test_a_link_that_names_no_video_keeps_its_own_form_without_tracking_words(url, canonical):
    assert canonical_url(url) == canonical


# The formats of a post as yt-dlp's TikTok reader lists them: the sound is its audio only format.
SOUND = {"format_id": "audio", "url": "https://a/sound.m4a", "ext": "m4a", "acodec": "aac", "vcodec": "none"}
VIDEOS = [
    {"format_id": "play", "url": "https://v/play.mp4", "ext": "mp4", "width": 576, "height": 1024},
    {"format_id": "h264_540p_1", "url": "https://v/h264.mp4", "ext": "mp4", "width": 576, "height": 1024},
]


def chosen(spec, formats):
    with YoutubeDL({"quiet": True}) as ydl:
        # yt-dlp marks the formats incomplete when none has both video and sound, as for a slideshow's sound alone.
        incomplete = all(f.get("vcodec") == "none" or f.get("acodec") == "none" for f in formats)
        context = {"formats": formats, "incomplete_formats": incomplete, "has_merged_format": False}
        return [picked["format_id"] for picked in ydl.build_format_selector(spec)(context)]


def test_the_words_are_heard_from_the_video_never_from_the_posts_sound(tmp_path, monkeypatch):
    record = Record(Settings(library=tmp_path / "library"), "abc")
    record.scratch.mkdir(parents=True)
    specs = []

    def run(self, cmd, log, **_):
        specs.append(cmd[cmd.index("-f") + 1])
        (record.scratch / "media.mp4").write_bytes(b"video")
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", run)
    choice = words.download_format(fetch.page_site({"webpage_url": POST}))
    fetch.media(Job(record, time.monotonic() + 60, -1), record.scratch, choice)
    (picked,) = chosen(specs[0], [SOUND, *VIDEOS])
    assert picked in {video["format_id"] for video in VIDEOS}
    assert chosen(specs[0], [SOUND]) == []
    assert chosen("bestaudio/best", [SOUND, *VIDEOS]) == ["audio"]


@pytest.mark.parametrize(
    "said, reason",
    [
        ("ERROR: [TikTok] 7676868860749827342: Your IP address is blocked from accessing this post", "blocked"),
        (
            "ERROR: [TikTok] 7676868860749827342: You do not have permission to view this post. Log into an "
            "account that has access",
            "restricted",
        ),
        ("ERROR: unable to download video data: HTTP Error 403: Forbidden", "fetch_error"),
    ],
)
def test_tiktoks_own_failure_words(said, reason):
    assert classify(said).reason == reason


COOKIE = "tt_chain_token=PAGE-COOKIE-VALUE"


def fake_tiktok(asked):
    """The downloader as yt-dlp runs it: it writes its cookie jar to the --cookies file when it ends."""

    def run(self, cmd, log, **_):
        asked.append([str(part) for part in cmd])
        if "--cookies" in cmd:
            cmd[cmd.index("--cookies") + 1].write_text(f"# Netscape HTTP Cookie File\n{COOKIE}\n")
        if "--dump-single-json" in cmd:
            found = {"webpage_url": POST, "duration": 9, "formats": [{"url": "https://v/1", "cookies": COOKIE}]}
            return Result(0, json.dumps(found), "", 0)
        if "--write-subs" in cmd:
            said = {"events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "hello"}]}]}
            (log.parent / "captions.en.json3").write_text(json.dumps(said))
            return Result(0, "", "", 0)
        (log.parent / "media.mp4").write_bytes(b"video")
        return Result(0, "", "", 0)

    return run


def test_the_page_read_keeps_its_cookie_for_every_later_step_and_another_site_keeps_none(tmp_path, monkeypatch):
    asked: list[list[str]] = []
    monkeypatch.setattr(Job, "run", fake_tiktok(asked))
    for n, link in enumerate([POST, "https://www.youtube.com/watch?v=madeUpVid01"]):
        record = Record(Settings(library=tmp_path / "library"), f"r{n}")
        record.folder.mkdir(parents=True)
        record.scratch.mkdir(parents=True)
        running = Job(record, time.monotonic() + 60, -1)
        found = fetch.info(running, link, record.scratch)
        fetch.captions(running, record.scratch, ("en", False))
        fetch.media(running, record.scratch, words.download_format(fetch.page_site(found)))
    cookie = str(tmp_path / "library" / ".scratch" / "r0" / fetch.PAGE_COOKIE)
    tiktok, other = asked[:3], asked[3:]
    assert [step[step.index("--cookies") + 1] for step in tiktok] == [cookie] * 3
    assert not any("--cookies" in step for step in other)
    assert COOKIE not in (tmp_path / "library" / ".scratch" / "r0" / "info.json").read_text()


def stopped(record):
    raise Failure("stopped", "`unreel stop` ended it")


def failed(record):
    raise Failure("fetch_error", "HTTP Error 403: Forbidden")


def crashed(record):
    raise RuntimeError("a bug")


def passed(record):
    return None


@pytest.mark.parametrize("ends", [passed, failed, stopped, crashed])
def test_the_cookie_is_gone_when_the_job_ends_however_it_ends_and_never_reaches_a_kept_file(
    tmp_path, monkeypatch, ends
):
    settings = Settings(library=tmp_path / "library")
    record = Record(settings, "abc")
    record.folder.mkdir(parents=True)
    record.update(state="running", stage="queued", progress=None, attempts=1, source={"kind": "url", "ref": POST})
    monkeypatch.setattr(Job, "run", fake_tiktok([]))
    left: list[str] = []

    def pipeline(running, source):
        record.scratch.mkdir(parents=True)
        fetch.info(running, source.ref, record.scratch)
        left.extend(path.name for path in record.scratch.iterdir())
        ends(record)

    monkeypatch.setattr(job, "_pipeline", pipeline)
    with pytest.raises(RuntimeError) if ends is crashed else nullcontext():
        job.work(settings, "abc")
    assert fetch.PAGE_COOKIE in left
    assert not (record.scratch / fetch.PAGE_COOKIE).exists()
    assert not (record.scratch / "info.json").exists()
    holding = [path for path in tmp_path.rglob("*") if path.is_file() and b"PAGE-COOKIE-VALUE" in path.read_bytes()]
    assert holding == []


def test_the_next_job_of_the_library_forgets_the_cookie_of_a_job_killed_outright(tmp_path, monkeypatch):
    settings = Settings(library=tmp_path / "library")
    killed = Record(settings, "killed")
    killed.scratch.mkdir(parents=True)
    (killed.scratch / fetch.PAGE_COOKIE).write_text(COOKIE)
    (killed.scratch / "info.json").write_text("{}")
    (killed.scratch / "media.mp4").write_bytes(b"kept for its retry")
    record = Record(settings, "abc")
    record.folder.mkdir(parents=True)
    record.update(state="running", stage="queued", progress=None, attempts=1, source={"kind": "url", "ref": POST})
    seen: list[Path] = []
    monkeypatch.setattr(job, "_pipeline", lambda running, source: seen.extend(killed.scratch.iterdir()))
    job.work(settings, "abc")
    assert [path.name for path in seen] == ["media.mp4"]
