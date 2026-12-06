import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_home import MADE, SAID, Home

from unreel.fetch import FOLLOW_EXIT, classify, images, info, media, metadata
from unreel.machine import command
from unreel.model.guard import Job, Result
from unreel.settings import Settings
from unreel.source import canonical_url, is_instagram, source_for
from unreel.store import Failure, Record


@pytest.mark.parametrize(
    "url, canonical",
    [
        (
            "https://www.instagram.com/reel/CmadeUp0001/?stkn=made==",
            "https://www.instagram.com/reel/CmadeUp0001/",
        ),
        (
            "https://instagram.com/p/CmadeUp0002/?igsh=made==",
            "https://www.instagram.com/reel/CmadeUp0002/",
        ),
        ("https://www.instagram.com/someone/reel/CmadeUp0003/", "https://www.instagram.com/reel/CmadeUp0003/"),
        ("https://www.instagram.com/reels/audio/111/", "https://www.instagram.com/reels/audio/111/"),
        ("https://www.instagram.com/share/reel/BAabc123/", "https://www.instagram.com/share/reel/BAabc123/"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical


@pytest.mark.parametrize(
    "link",
    [
        "https://www.instagram.com/reel/CmadeUp0002/",
        "https://m.instagram.com/reels/CmadeUp0002/",
        "https://mobile.instagram.com/p/CmadeUp0002/",
        "https://music.instagram.com/tv/CmadeUp0002/",
        "https://instagram.com/p/CmadeUp0002/",
        "https://instagr.am/reel/CmadeUp0002/",
    ],
)
def test_one_instagram_post_gets_one_id_on_every_host(link):
    assert source_for(f"{link}?igsh=x").id == source_for("https://www.instagram.com/reel/CmadeUp0002/").id


@pytest.mark.parametrize(
    "host, path",
    [
        ("www.instagram.com", "/share/reel/BAabc123/"),
        ("m.instagram.com", "/share/BAabc123"),
        ("mobile.instagram.com", "/stories/someone/31/"),
        ("music.instagram.com", "/explore/x/"),
        ("instagram.com", "/share/reel/BAabc123/"),
        ("instagr.am", "/stories/someone/31/"),
    ],
)
def test_one_instagram_link_that_is_not_a_post_gets_one_id_on_every_host(host, path):
    assert canonical_url(f"https://{host}{path}") == f"https://www.instagram.com{path}"


@pytest.mark.parametrize(
    "host, path",
    [
        ("www.instagram.com", "/nasa/"),
        ("m.instagram.com", "/nasa"),
        ("mobile.instagram.com", "/nasa/reels/"),
        ("music.instagram.com", "/nasa/tagged/"),
        ("instagram.com", "/explore/locations/212988663/new-york/"),
        ("instagr.am", "/explore/tags/space/"),
    ],
)
def test_a_profile_or_place_link_is_refused_before_any_request(host, path):
    with pytest.raises(SystemExit, match="names no post, as a profile or a place does"):
        source_for(f"https://{host}{path}?igsh=x")


@pytest.mark.parametrize(
    "path", ["/reel/CmadeUp0002/", "/nasa/p/CmadeUp0002/", "/share/BAabc123/", "/share/reel/BAabc123/", "/stories/a/1/"]
)
def test_a_post_share_or_story_link_is_not_refused(path):
    assert source_for(f"https://www.instagram.com{path}").kind == "url"


@pytest.mark.parametrize(
    "url, paced",
    [
        ("https://www.instagram.com/reel/x/", True),
        ("https://instagram.com:443/reel/x/", True),
        ("https://m.instagram.com/share/x/", True),
        ("https://mobile.instagram.com/stories/a/1/", True),
        ("https://music.instagram.com/x/", True),
        ("https://instagr.am/p/x/", True),
        ("https://l.instagram.com/?u=x", True),
        ("https://www.instagram.com./reel/x/", True),
        ("https://x.com/instagram.com/status/1", False),
        ("https://notinstagram.com/reel/x/", False),
        ("https://instagram.com.example.com/reel/x/", False),
    ],
)
def test_is_instagram(url, paced):
    assert is_instagram(url) is paced


@pytest.mark.parametrize(
    "stderr, reason",
    [
        ("ERROR: [Instagram] x: Instagram sent an empty media response. Check if this post", "dead_or_blocked"),
        (
            "ERROR: [Instagram] x: redirected to the login page. You have exceeded the rate-limit",
            "blocked",
        ),
        ("ERROR: [Instagram] x: There is no video in this post", "no_video"),
        (
            "ERROR: [Instagram] x: Restricted Video: You must be 18 years old or over to see this video. "
            "This content is only available for registered users who follow this account",
            "restricted",
        ),
        ("ERROR: [youtube] x: Instagram sent an empty media response", "fetch_error"),
    ],
)
def test_classify_real_ytdlp_messages(stderr, reason):
    failure = classify(stderr)
    assert failure.reason == reason


REEL = "https://www.instagram.com/reel/saved/"
CONTROL = Settings().control_reel


@pytest.mark.parametrize(
    "url, link_says, control_says, judged, asked",
    [
        (REEL, "dead_or_blocked", None, "dead", [REEL, CONTROL]),
        (REEL, "dead_or_blocked", "dead_or_blocked", "blocked", [REEL, CONTROL]),
        (REEL, "dead_or_blocked", "stopped", "stopped", [REEL, CONTROL]),
        (REEL, "blocked", None, "restricted", [REEL, CONTROL]),
        (REEL, "blocked", "dead_or_blocked", "blocked", [REEL, CONTROL]),
        (REEL, "restricted", None, "restricted", [REEL]),
        ("https://x.com/i/status/1", "blocked", None, "blocked", ["https://x.com/i/status/1"]),
    ],
)
def test_the_control_reel_tells_a_block_from_the_links_own_fault(
    job, monkeypatch, url, link_says, control_says, judged, asked
):
    fetched = []

    def extract(job, fetched_url, log, **_):
        fetched.append(fetched_url)
        if fetched_url != CONTROL:
            raise Failure(link_says, "the link failed")
        if control_says:
            raise Failure(control_says, "the control failed")
        return {}

    monkeypatch.setattr("unreel.fetch._extract", extract)
    with pytest.raises(Failure) as caught:
        info(job, url, job.record.scratch)
    assert (caught.value.reason, fetched) == (judged, asked)


def on(site, hosts):
    return bool(hosts) and all(host == site or host.endswith(f".{site}") for host in hosts)


@pytest.mark.parametrize(
    "status, headers, body",
    [
        (200, {}, '<html><body><iframe src="https://www.instagram.com/p/Caaaaaaaaaa/embed/"></iframe></body></html>'),
        (302, {"Location": "https://www.instagram.com/reel/Caaaaaaaaaa"}, ""),
    ],
)
def test_a_link_that_leads_to_instagram_reaches_it_only_after_the_pace(page, status, headers, body):
    read = page(status, headers, body)
    assert read.read_links[1] == "https://www.instagram.com/reel/Caaaaaaaaaa/"
    first_wait, tried_before = read.paced[0]
    assert (first_wait > 14, tried_before) == (True, [])
    assert on("instagram.com", read.tried), read.tried


@pytest.mark.parametrize(
    "status, headers, body, site",
    [
        (
            200,
            {},
            '<html><body><iframe src="https://www.youtube.com/embed/aaaaaaaaaaa"></iframe></body></html>',
            "youtube.com",
        ),
        (200, {}, '<html><head><meta name="twitter:player" content="https://x.com/i/status/1"></head></html>', "x.com"),
        (302, {"Location": "https://www.youtube.com/watch?v=aaaaaaaaaaa"}, "", "youtube.com"),
    ],
)
def test_a_link_that_leads_to_youtube_or_x_is_read_there_with_no_pace(page, status, headers, body, site):
    read = page(status, headers, body)
    assert (on(site, read.tried), read.paced, len(read.read_links)) == (True, [], 1), read.tried


def test_a_page_with_several_videos_one_on_instagram_is_refused_before_instagram(page):
    body = (
        '<html><body><iframe src="https://www.youtube.com/embed/aaaaaaaaaaa"></iframe>'
        '<iframe src="https://www.instagram.com/p/Caaaaaaaaaa/embed/"></iframe></body></html>'
    )
    read = page(200, {}, body)
    assert (read.failure.reason, read.paced, len(read.read_links)) == ("unsupported", [], 1)
    assert not any("instagram" in host for host in read.tried), read.tried


def test_a_redirect_to_instagram_the_downloader_does_not_name_fails_as_leads_elsewhere(page, monkeypatch):
    from unreel import fetch

    monkeypatch.setattr(fetch, "YTDLP", [*fetch.YTDLP, "--compat-options", "prefer-legacy-http-handler"])
    redirect = {"Location": "https://www.instagram.com/reel/Caaaaaaaaaa/"}
    read = page(302, redirect, "")
    assert (read.failure.reason, read.tried, read.paced) == ("leads_elsewhere", [], [])
    assert "www.instagram.com" in read.failure.detail
    assert "send the Instagram link itself" in read.failure.detail


PAGE = "https://example.com/post"
EMBED = "https://www.instagram.com/p/Caaaaaaaaaa/embed/"
FOLLOWED = "https://www.instagram.com/reel/Caaaaaaaaaa/"


@pytest.fixture
def instagram(monkeypatch):
    clock = [1000.0]
    asked = []

    def run(self, cmd, log, **_):
        asked.append((cmd[-1], clock[0]))
        if cmd[-1] == PAGE:
            return Result(FOLLOW_EXIT, f"{EMBED}\n", "", 0)
        if cmd[-1] == CONTROL:
            return Result(0, "{}", "", 0)
        return Result(1, "", "ERROR: [Instagram] x: Instagram sent an empty media response", 0)

    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: clock.__setitem__(0, clock[0] + max(seconds, 0)))
    return SimpleNamespace(clock=clock, asked=asked)


def test_an_instagram_link_off_www_is_paced_and_judged_by_the_control_reel(job, instagram):
    link = "https://l.instagram.com/?u=x"
    with pytest.raises(Failure) as caught:
        info(job, link, job.record.scratch)
    assert (caught.value.reason, instagram.asked) == ("dead", [(link, 1015.0), (CONTROL, 1030.0)])


def test_a_page_that_embeds_a_reel_is_paced_and_judged_by_the_control_reel(job, instagram):
    with pytest.raises(Failure) as caught:
        info(job, PAGE, job.record.scratch)
    assert (caught.value.reason, instagram.asked) == ("dead", [(PAGE, 1000.0), (FOLLOWED, 1015.0), (CONTROL, 1030.0)])


def test_a_direct_reel_and_a_page_leading_to_a_reel_reach_instagram_15_s_apart(tmp_path, instagram):
    for library, link in (("live", REEL), ("test", PAGE)):
        record = Record(Settings(library=tmp_path / library), "abc")
        record.folder.mkdir(parents=True)
        record.scratch.mkdir(parents=True)
        with pytest.raises(Failure):
            info(Job(record, time.monotonic() + 60, -1), link, record.scratch)
        instagram.clock[0] += 3
    assert instagram.asked == [(REEL, 1015.0), (CONTROL, 1030.0), (PAGE, 1033.0), (FOLLOWED, 1045.0), (CONTROL, 1060.0)]


@pytest.mark.parametrize(
    "url, kept_off",
    [
        ("https://www.pinterest.com/pin/1/", True),
        (REEL, False),
        ("https://youtu.be/aaaaaaaaaaa", True),
        ("https://twitter.com/i/status/1", True),
    ],
)
def test_the_page_read_keeps_instagram_off_every_link_but_an_instagram_one(job, monkeypatch, url, kept_off):
    asked = []

    def run(self, cmd, log, **_):
        asked.append("--keep-instagram-off" in cmd)
        return Result(0, "{}", "", 0)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    info(job, url, job.record.scratch)
    assert asked == [kept_off]


def test_an_instagram_block_refuses_every_way_to_instagram_and_asks_no_control_reel(downloader):
    empty = Result(1, "", "ERROR: [Instagram] x: Instagram sent an empty media response", 0)
    downloader.answers.update({REEL: empty, CONTROL: empty, PAGE: Result(FOLLOW_EXIT, f"{EMBED}\n", "", 0)})
    with pytest.raises(Failure) as blocked:
        downloader.ask(1, REEL)
    assert blocked.value.reason == "blocked"
    for n, link in ((2, REEL), (3, PAGE)):
        with pytest.raises(Failure) as refused:
            downloader.ask(n, link)
        assert refused.value.detail.startswith(
            "instagram.com blocked this Mac at 01:12, so unreel leaves it alone until 02:12"
        )
    assert downloader.asked == [REEL, CONTROL, PAGE]


def test_a_reel_that_asks_for_a_login_while_the_control_reel_loads_leaves_instagram_open(downloader):
    downloader.answers[REEL] = Result(1, "", "ERROR: [Instagram] x: redirected to the login page. You have exceeded", 0)
    with pytest.raises(Failure) as judged:
        downloader.ask(1, REEL)
    assert judged.value.reason == "restricted"
    downloader.ask(2, FOLLOWED)
    assert downloader.asked == [REEL, CONTROL, FOLLOWED]


POST = "https://www.instagram.com/reel/Cmade/"
IMAGES = "https://scontent.cdninstagram.com"


def image(n, base=IMAGES):
    sizes = [(1080, 1350), (320, 400)]
    return {
        "pk": str(3_000_000_000_000_000_000 + n),
        "image_versions2": {"candidates": [{"url": f"{base}/{n}-{w}.jpg", "width": w, "height": h} for w, h in sizes]},
    }


def video(n, base=IMAGES):
    shown = [{"url": f"{base}/{n}.mp4", "type": 101, "width": 720, "height": 1280}]
    return {**image(n, base), "video_versions": shown, "video_duration": 12.5}


def made(*media):
    """What `--dump-single-json` prints for a post of these items, made by yt-dlp's own Instagram reader."""
    from yt_dlp import YoutubeDL

    owner = {
        "pk": "3000000000000000000",
        "caption": {"text": "a made caption"},
        "user": {"username": "maker", "pk": 7, "full_name": "A Maker"},
        "taken_at": 1_700_000_000,
        "like_count": 5,
    }
    product = {**owner, **media[0]} if len(media) == 1 else {**owner, "carousel_media": list(media)}
    with YoutubeDL({"ignore_no_formats_error": True, "quiet": True, "no_warnings": True}) as ydl:
        found = ydl.get_info_extractor("Instagram")._extract_product(product, video_id="Cmade", get_comments=False)
        found.update(extractor="Instagram", extractor_key="Instagram", webpage_url=POST, webpage_url_basename="Cmade")
        return json.loads(json.dumps(ydl.sanitize_info(ydl.process_ie_result(found, download=False))))


NO_VIDEO = "no audio track: a post with no video"


def read_post(home: Home, answer: dict[str, Any], screen_texts: list[str], gaps: list[str]) -> dict[str, Any]:
    home.replay([{"link": POST, "out": answer, "err": "", "code": 0}])
    home.make({**MADE, "screen": [(0.0, 100.0, text) for text in screen_texts]})
    return home.read(POST, gaps=gaps)


def test_a_post_whose_caption_has_hebrew_letters_is_picked_for_surya_and_with_hebrew_off_keeps_visions_text(home):
    hebrew_off = (
        "screen not read in Hebrew, the metadata has Hebrew letters and Hebrew is off: "
        f"run `{command()} setup --with-hebrew`, then --reread-screen"
    )
    found = made({**image(1), "caption": {"text": "\u05e9\u05dc\u05d5\u05dd"}})
    shown = read_post(home, found, ["Open daily"], [NO_VIDEO, hebrew_off])
    assert (shown["ocr"], shown["screen_text"]) == ("apple-vision", [{"item": 1, "text": "Open daily"}])


def test_each_item_of_a_carousel_keeps_its_own_text_and_picture_in_the_posts_order(home):
    texts = [f"Same header\nstep {n}" for n in range(1, 12)]
    shown = read_post(home, made(*(image(n) for n in range(1, 12))), texts, [NO_VIDEO])
    assert shown["metadata"]["source_type"] == "carousel"
    assert [p["item"] for p in shown["pictures"]] == list(range(1, 12))
    assert [Path(p["file"]).name for p in shown["pictures"]][9:] == ["item-10.jpg", "item-11.jpg"]
    assert shown["screen_text"] == [{"item": n, "text": text} for n, text in enumerate(texts, 1)]
    assert (shown["metadata"]["screen"]["frames_sampled"], shown["metadata"]["screen"]["every_s"]) == (11, None)


def test_an_item_that_is_a_video_with_no_format_is_read_by_its_cover_and_named_in_the_gap(home):
    unheard = "no audio track: the videos of a carousel are not heard, only their covers read: item 2"
    shown = read_post(home, made(image(1), {**image(2), "video_duration": 9.0}), ["menu", "cover"], [unheard])
    assert [row["item"] for row in shown["screen_text"]] == [1, 2]


def test_a_carousels_videos_are_heard_and_read_each_line_and_picture_at_its_item(home):
    home.replay([{"link": POST, "out": made(image(1), video(2), video(3)), "err": "", "code": 0}])
    home.make({**MADE, "screen": [(0.0, 3.0, "OPENING"), (3.0, 100.0, "CLOSING")]})
    shown = home.read(POST)
    assert [(line["item"], line["text"]) for line in shown["transcript"]] == [
        (2, SAID[0]),
        (2, SAID[1]),
        (3, SAID[0]),
        (3, SAID[1]),
    ]
    assert [(line["item"], line.get("start"), line["text"]) for line in shown["screen_text"]] == [
        (1, None, "OPENING"),
        (2, 0.0, "OPENING"),
        (2, 4.0, "CLOSING"),
        (3, 0.0, "OPENING"),
        (3, 4.0, "CLOSING"),
    ]
    assert [(p["item"], "from" in p) for p in shown["pictures"]][:2] == [(1, False), (2, True)]
    assert {p["item"] for p in shown["pictures"]} == {1, 2, 3}
    assert home.downloads() == ["media-2", "media-3", "images", "video-2", "video-3"]


def test_a_carousels_video_with_no_sound_is_read_and_named_in_a_gap(home):
    home.replay([{"link": POST, "out": made(image(1), video(2)), "err": "", "code": 0}])
    home.make({**MADE, "audio": False})
    shown = home.read(POST, gaps=["no audio track: the video of item 2"])
    assert shown["transcript"] == []
    assert [line["item"] for line in shown["screen_text"]] == [1, 2]


def test_only_the_asked_items_video_is_downloaded_from_the_saved_info(loopback, net):
    s = loopback
    s.pages["/2.mp4"] = (200, {}, b"the video of item 2")
    (s.scratch / "info.json").write_text(json.dumps(made(image(1, s.base), video(2, s.base), video(3, s.base))))
    saved = media(s.job, s.scratch, ["-f", "best"], 2)
    assert (saved.name, saved.read_bytes()) == ("media-2.mp4", b"the video of item 2")
    assert (s.asked, net.tried()) == (["/2.mp4"], [])


def test_an_items_video_is_downloaded_in_the_format_asked_not_the_one_yt_dlp_picked_for_its_read(loopback, monkeypatch):
    s = loopback
    s.pages["/2.mp4"] = (200, {}, b"the video of item 2")
    found = made(image(1, s.base), video(2, s.base))
    found["entries"][1]["requested_formats"] = [{"format_id": "hls", "url": f"{s.base}/gone.m3u8", "protocol": "https"}]
    read = Job.run
    monkeypatch.setattr(
        Job,
        "run",
        lambda job, cmd, *a, **k: (
            Result(0, json.dumps(found), "", 0) if "--dump-single-json" in cmd else read(job, cmd, *a, **k)
        ),
    )
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    info(s.job, POST, s.scratch)
    assert media(s.job, s.scratch, ["-f", "best"], 2).read_bytes() == b"the video of item 2"
    assert s.asked == ["/2.mp4"]


def test_a_reel_whose_video_has_no_format_still_fails_as_no_video(job, monkeypatch):
    broken = made({**image(1), "video_duration": 9.0})
    monkeypatch.setattr(Job, "run", lambda self, cmd, log, **_: Result(0, json.dumps(broken), "", 0))
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    with pytest.raises(Failure) as caught:
        info(job, POST, job.record.scratch)
    assert caught.value.reason == "no_video"


@pytest.mark.parametrize(
    "url, switched",
    [(POST, True), ("https://x.com/i/status/1", True), ("https://www.youtube.com/watch?v=aaaaaaaaaaa", False)],
)
def test_only_a_posts_site_reads_a_link_with_no_video_as_no_error(job, monkeypatch, url, switched):
    asked = []

    def run(self, cmd, log, **_):
        asked.append("--ignore-no-formats-error" in cmd)
        return Result(0, json.dumps({"formats": [{"vcodec": "h264"}]}), "", 0)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    info(job, url, job.record.scratch)
    assert asked == [switched]


def test_each_items_largest_image_is_saved_in_the_posts_order(loopback, net):
    s = loopback
    for n in range(1, 4):
        s.pages[f"/{n}-1080.jpg"] = (200, {}, f"image {n}".encode())
    (s.scratch / "info.json").write_text(json.dumps(made(image(1, s.base), image(2, s.base), image(3, s.base))))
    (s.scratch / "image-2.jpg").write_bytes(b"left cut short by an earlier attempt")
    saved = images(s.job, s.scratch, 3)
    assert [file.read_bytes() for file in saved] == [b"image 1", b"image 2", b"image 3"]
    assert sorted(s.asked) == ["/1-1080.jpg", "/2-1080.jpg", "/3-1080.jpg"]
    assert net.tried() == []


@pytest.mark.parametrize("refused", ["missing", "cut short", "largest size missing"])
def test_an_image_that_does_not_download_whole_fails_the_fetch_and_the_retry_reads_the_post_again(loopback, refused):
    s = loopback
    s.pages["/1-1080.jpg"] = (200, {}, b"image 1")
    if refused == "cut short":
        for size in ("/2-1080.jpg", "/2-320.jpg"):
            s.pages[size] = (200, {"Content-Length": "1000"}, b"half of image 2")
    if refused == "largest size missing":
        s.pages["/2-320.jpg"] = (200, {}, b"a small image 2")
    (s.scratch / "info.json").write_text(json.dumps(made(image(1, s.base), image(2, s.base))))
    with pytest.raises(Failure) as caught:
        images(s.job, s.scratch, 2)
    assert caught.value.reason == "fetch_error"
    assert list(s.scratch.glob("image-*")) == []
    assert not (s.scratch / "info.json").exists()


def test_a_saved_info_that_fails_to_load_never_reads_its_link_again(loopback, net):
    s = loopback
    # A clean load drops a playlist's entries, and yt-dlp then falls back to reading the link.
    found = {**made(image(1, s.base), image(2, s.base)), "webpage_url": f"{s.base}/the-post"}
    (s.scratch / "info.json").write_text(json.dumps(found))
    with pytest.raises(Failure):
        media(s.job, s.scratch, [])
    assert (s.asked, net.tried()) == ([], [])


def unsized(n, base):
    """An image as Instagram's logged-out answer gives it: its links name their size, and carry no width."""
    links = [f"{base}/{n}.jpg?stp=dst-jpg_e35_s{side}x{side}_tt6" for side in (1080, 640, 320, 150)]
    return {"pk": str(3_000_000_000_000_000_000 + n), "image_versions2": {"candidates": [{"url": u} for u in links]}}


def test_logged_out_each_items_largest_image_is_picked_by_the_size_its_link_names(loopback, monkeypatch):
    s = loopback
    for side in (1080, 640, 320, 150):
        s.pages[f"/1.jpg?stp=dst-jpg_e35_s{side}x{side}_tt6"] = (200, {}, f"{side} px".encode())
    found = made(unsized(1, s.base))
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    run = Job.run
    monkeypatch.setattr(
        Job,
        "run",
        lambda self, cmd, log, **kw: (
            Result(0, json.dumps(found), "", 0) if "--dump-single-json" in cmd else run(self, cmd, log, **kw)
        ),
    )
    info(s.job, POST, s.scratch)
    assert [file.read_bytes() for file in images(s.job, s.scratch, 1)] == [b"1080 px"]


def test_an_item_whose_links_name_no_size_fails_the_fetch(job, monkeypatch):
    nameless = made(
        {"pk": "3", "image_versions2": {"candidates": [{"url": "https://scontent.cdninstagram.com/1.jpg"}]}}
    )
    monkeypatch.setattr(Job, "run", lambda self, cmd, log, **_: Result(0, json.dumps(nameless), "", 0))
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    with pytest.raises(Failure) as caught:
        info(job, POST, job.record.scratch)
    assert caught.value.reason == "fetch_error"


class RealInstagramReader:
    """yt-dlp's own Instagram reader and YoutubeDL, in process, fed a made answer of Instagram's in place of the web."""

    def __init__(self, monkeypatch, answers):
        from yt_dlp.extractor.instagram import InstagramIE

        self.answers = answers
        monkeypatch.setattr(InstagramIE, "_real_initialize", lambda ie: setattr(ie, "_lsd_token", "made"))
        monkeypatch.setattr(InstagramIE, "_can_impersonate", True)
        monkeypatch.setattr(InstagramIE, "_download_json", self.download_json)
        monkeypatch.setattr(InstagramIE, "_download_webpage_handle", self.no_page)
        self.reading = ""

    def download_json(self, ie, url, *args, **kwargs):
        if "get_ruling_for_content" in url:
            return {}
        product = self.answers[self.reading]
        return {"data": {"xig_polaris_media": {"if_not_gated_logged_out": product} if product else {}}}

    def no_page(self, ie, url, *args, **kwargs):
        return "<html></html>", SimpleNamespace(url=url)

    def run(self, cmd, log, **_):
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError

        self.reading = str(cmd[-1])
        params = {"quiet": True, "no_warnings": True, "ignore_no_formats_error": "--ignore-no-formats-error" in cmd}
        with YoutubeDL(params) as ydl:
            try:
                found = ydl.extract_info(self.reading, download=False)
            except DownloadError as error:
                return Result(1, "", f"{error}\n", 0)
            return Result(0, json.dumps(ydl.sanitize_info(found)), "", 0)


def test_a_control_reel_that_answers_with_no_video_is_a_block_not_a_dead_reel(job, monkeypatch):
    still = {"pk": "3000000000000000000", "user": {"username": "maker", "pk": 7}, **image(1)}
    reader = RealInstagramReader(monkeypatch, {REEL: None, CONTROL: still})
    monkeypatch.setattr(Job, "run", reader.run)
    monkeypatch.setattr(Job, "sleep", lambda self, seconds: None)
    with pytest.raises(Failure) as caught:
        info(job, REEL, job.record.scratch)
    assert caught.value.reason == "blocked"


def test_a_longer_instagram_gap_paces_every_request_by_it(downloader):
    downloader.ask(1, REEL, instagram_gap_s=40)
    downloader.ask(2, REEL, instagram_gap_s=40)
    assert downloader.clock[0] == downloader.began + 2 * 40


@pytest.mark.parametrize(
    "media, source_type",
    [
        ((video(1),), "video"),
        ((image(1),), "image post"),
        ((image(1), image(2)), "carousel"),
        ((image(1), video(2)), "carousel"),
        (({"pk": "3"},), "image post"),
    ],
)
def test_the_source_type_of_an_instagram_link_is_read_from_what_yt_dlps_reader_gives(media, source_type):
    assert metadata(made(*media))["source_type"] == source_type
