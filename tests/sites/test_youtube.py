import pytest

from unreel.fetch import classify
from unreel.model.guard import Result
from unreel.source import canonical_url, source_for
from unreel.store import Failure

# Every form YouTube itself writes for one video, from its share sheet, its embed code, its mobile site and its players.
ONE_VIDEO = [
    "https://www.youtube.com/watch?v=madeUpVid01",
    "https://youtube.com/watch?v=madeUpVid01&si=made",
    "https://www.youtube.com/watch?app=desktop&v=madeUpVid01&feature=share",
    "https://youtu.be/madeUpVid01?si=abc",
    "https://youtu.be/madeUpVid01?t=5",
    "https://youtu.be/madeUpVid01/",
    "https://youtu.be/madeUpVid01&feature=youtu.be",
    "https://www.youtube.com/watch_popup?v=madeUpVid01",
    "https://www.youtube.com/watch/?v=madeUpVid01",
    "https://www.youtube.com/watch?v=madeUpVid01&t=5s",
    "https://www.youtube.com/watch?v=madeUpVid01#t=5",
    "https://www.youtube.com/watch?v=madeUpVid01&list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA&index=1",
    "https://www.youtube.com/shorts/madeUpVid01",
    "https://youtube.com/shorts/madeUpVid01?feature=share",
    "https://www.youtube.com/live/madeUpVid01?si=abc",
    "https://www.youtube.com/embed/madeUpVid01?start=5",
    "https://www.youtube-nocookie.com/embed/madeUpVid01",
    "https://www.youtube.com/v/madeUpVid01",
    "https://www.youtube.com/v/madeUpVid01&hl=en",
    "https://www.youtube.com/shorts/madeUpVid01&feature=share",
    "https://www.youtube.com/e/madeUpVid01",
    "https://m.youtube.com/watch?v=madeUpVid01",
    "https://music.youtube.com/watch?v=madeUpVid01",
]


@pytest.mark.parametrize("url", ONE_VIDEO)
def test_every_form_of_one_video_is_its_watch_link(url):
    assert canonical_url(url) == "https://www.youtube.com/watch?v=madeUpVid01"


def test_every_form_of_one_video_gets_the_id_its_record_is_stored_under():
    stored_under = "c4c0fde46cefed44"
    assert {source_for(url).id for url in ONE_VIDEO} == {stored_under}


# Each names many videos, or none: yt-dlp reads every video of a playlist or channel before unreel can refuse it.
MANY_VIDEOS = [
    "https://www.youtube.com/playlist?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "https://www.youtube.com/watch?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "https://www.youtube.com/embed/videoseries?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "https://music.youtube.com/playlist?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "https://www.youtube.com/@NASA",
    "https://www.youtube.com/@NASA/shorts",
    "https://www.youtube.com/channel/UCLA_DiR1FfKNvjuUpBHmylQ",
    "https://www.youtube.com/user/NASAtelevision",
    "https://www.youtube.com/results?search_query=nasa",
    "https://www.youtube.com/feed/trending",
    "https://www.youtube.com/embed/live_stream?channel=UCAAAAAAAAAAAAAAAAAAAAAA",
]


@pytest.mark.parametrize("url", MANY_VIDEOS)
def test_a_link_of_no_one_video_is_refused_and_says_to_send_each_videos_own_link(url):
    with pytest.raises(SystemExit, match=r"names no one video.*Send each video's own link"):
        source_for(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/post/UgkxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "https://www.youtube.com/channel/UCAAAAAAAAAAAAAAAAAAAAAA/community?lb=UgkxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "https://www.youtube.com/@NASA/community?lb=UgkxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    ],
)
def test_a_post_is_refused_since_ytdlp_has_no_reader_for_one(url):
    with pytest.raises(SystemExit, match="cannot read a YouTube post"):
        source_for(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/clip/UgkxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "https://www.youtube.com/attribution_link?a=x&u=%2Fwatch%3Fv%3DmadeUpVid01",
        "https://www.youtube.com/watch?v=short",
    ],
)
def test_a_link_of_another_form_is_left_to_ytdlp_as_its_own_link(url):
    assert source_for(url).kind == "url"


@pytest.mark.parametrize(
    "stderr, reason",
    [
        (
            "ERROR: [youtube] x: Video unavailable. This content isn't available, try again later. The current "
            "session has been rate-limited by YouTube for up to an hour.",
            "blocked",
        ),
        (
            "ERROR: [youtube] x: This video is unavailable. YouTube is requiring a captcha challenge before playback",
            "blocked",
        ),
        (
            "ERROR: [youtube] x: Sign in to confirm you’re not a bot. This helps protect our community.",
            "blocked",
        ),
    ],
)
def test_classify_real_ytdlp_messages(stderr, reason):
    failure = classify(stderr)
    assert failure.reason == reason


YOUTUBE = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
ANOTHER_YOUTUBE = "https://www.youtube.com/watch?v=bbbbbbbbbbb"
X_POST = "https://x.com/i/status/1"
NOT_A_BOT = "ERROR: [youtube] aaaaaaaaaaa: Sign in to confirm you’re not a bot. This helps protect our community."


def test_a_site_that_blocks_the_mac_is_left_alone_for_a_while_and_other_sites_are_not(downloader):
    downloader.answers[YOUTUBE] = downloader.answers[ANOTHER_YOUTUBE] = Result(1, "", NOT_A_BOT, 0)
    with pytest.raises(Failure) as blocked:
        downloader.ask(1, YOUTUBE)
    assert blocked.value.reason == "blocked"
    downloader.clock[0] += 13 * 60
    with pytest.raises(Failure) as refused:
        downloader.ask(2, ANOTHER_YOUTUBE)
    assert (refused.value.reason, refused.value.detail) == (
        "blocked",
        "youtube.com blocked this Mac at 01:12, so unreel leaves it alone until 02:12, 47 min from now. "
        "Send the link again after that",
    )
    downloader.ask(3, X_POST)
    downloader.clock[0] = downloader.began + 3600
    with pytest.raises(Failure):
        downloader.ask(4, ANOTHER_YOUTUBE)
    assert downloader.asked == [YOUTUBE, X_POST, ANOTHER_YOUTUBE]


def test_a_shorter_site_block_asks_the_site_again_sooner(downloader):
    downloader.answers[YOUTUBE] = Result(1, "", NOT_A_BOT, 0)
    with pytest.raises(Failure):
        downloader.ask(1, YOUTUBE, site_block_s=600)
    downloader.clock[0] += 600
    downloader.ask(2, ANOTHER_YOUTUBE, site_block_s=600)
    assert downloader.asked == [YOUTUBE, ANOTHER_YOUTUBE]
