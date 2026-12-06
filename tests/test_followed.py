import contextlib
import socket
from types import SimpleNamespace

import pytest

from unreel import fetch
from unreel.source import source_for

LOOKED_UP = object()
READ = object()
REEL = "https://www.instagram.com/reel/Caaaaaaaaaa/"
REFUSED = [
    ("https://www.reddit.com/r/a/comments/b/c/", "reddit.com"),
    ("https://www.linkedin.com/posts/someone_activity-1", "linkedin.com"),
    ("https://www.instagram.com/someone/", "instagram.com"),
    ("https://www.youtube.com/playlist?list=PLaaaaaaaaaa", "youtube.com"),
]


def refusal(link):
    with pytest.raises(SystemExit) as sent:
        source_for(link)
    return str(sent.value)


def reached(site, tried):
    return [host for host in tried if host == site or host.endswith(f".{site}")]


@pytest.mark.parametrize("link, site", REFUSED)
def test_a_redirect_to_a_link_refused_when_sent_is_refused_the_same_way_before_any_request_to_it(page, link, site):
    read = page(302, {"Location": link}, "")
    assert (read.failure.reason, read.failure.detail) == ("unsupported", refusal(link))
    assert (reached(site, read.tried), read.paced, len(read.read_links)) == ([], [], 1)


@pytest.mark.parametrize("link, site", REFUSED)
def test_a_page_that_leads_to_a_link_refused_when_sent_is_refused_the_same_way_before_any_request_to_it(
    page, link, site
):
    read = page(200, {}, f'<html><head><meta name="twitter:player" content="{link}"></head></html>')
    assert (read.failure.reason, read.failure.detail) == ("unsupported", refusal(link))
    assert (reached(site, read.tried), read.paced, len(read.read_links)) == ([], [], 1)


@pytest.fixture
def hooked(monkeypatch):
    """yt-dlp's hooks, installed in this process over a host lookup that always answers, and taken off after."""
    from yt_dlp import YoutubeDL
    from yt_dlp.networking._requests import RequestsSession

    monkeypatch.setattr(YoutubeDL, "extract_info", lambda ydl, url, *args, **kwargs: READ)
    monkeypatch.setattr(RequestsSession, "rebuild_method", RequestsSession.rebuild_method)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: LOOKED_UP)

    def redirect(came_from, to):
        prepared = SimpleNamespace(method="POST", url=to)
        RequestsSession.rebuild_method(None, prepared, SimpleNamespace(status_code=303, url=came_from))
        return prepared

    def install(keep_instagram_off):
        fetch._refuse_followed_links(keep_instagram_off)
        return redirect

    return install


@pytest.mark.parametrize(
    "came_from, to, keep_instagram_off",
    [
        ("https://www.instagram.com/reel/Caaaaaaaaaa/", "https://www.instagram.com/challenge/", False),
        ("http://site.test/post", "https://www.youtube.com/watch?v=aaaaaaaaaaa", True),
    ],
)
def test_a_redirect_inside_one_site_or_to_a_link_unreel_reads_goes_on(hooked, came_from, to, keep_instagram_off):
    assert hooked(keep_instagram_off)(came_from, to).method == "GET"


@pytest.mark.parametrize(
    "to, keep_instagram_off",
    [
        ("https://www.instagram.com/challenge/", False),
        ("https://www.youtube.com/x/../@someone", False),
        ("https://www.instagram.com/someone/", True),
    ],
)
def test_a_redirect_that_leaves_its_site_meets_the_refusals_at_the_link_it_reaches(hooked, to, keep_instagram_off):
    with pytest.raises(SystemExit) as refused:
        hooked(keep_instagram_off)("http://site.test/post", to)
    assert refused.value.code == fetch.REFUSED_EXIT


def test_an_instagram_post_a_link_leads_to_is_followed(hooked):
    with pytest.raises(fetch.LeadsToInstagram):
        hooked(True)("http://site.test/post", REEL)


@pytest.mark.parametrize("keep_instagram_off, looks_up", [(True, False), (False, True)])
def test_only_a_read_that_keeps_instagram_off_refuses_to_look_instagram_up(hooked, keep_instagram_off, looks_up):
    hooked(keep_instagram_off)
    with pytest.raises(OSError) if not looks_up else contextlib.nullcontext():
        assert socket.getaddrinfo("i.instagram.com", 443) is LOOKED_UP


def ends(read):
    try:
        return read()
    except SystemExit as stop:
        return stop.code
    except fetch.LeadsToInstagram:
        return fetch.FOLLOW_EXIT


@pytest.mark.parametrize(
    "keep_instagram_off, link, extra_info, end",
    [
        (False, "https://www.reddit.com/r/a/comments/b/c/", {}, fetch.REFUSED_EXIT),
        (True, "https://www.instagram.com/someone/", {}, fetch.REFUSED_EXIT),
        (True, REEL, {}, fetch.FOLLOW_EXIT),
        (True, REEL, {"extra_info": {"playlist_index": 1}}, fetch.SEVERAL_EXIT),
        (True, "https://www.youtube.com/watch?v=aaaaaaaaaaa", {"extra_info": {"playlist_index": 1}}, READ),
        (False, REEL, {"extra_info": {"playlist_index": 1}}, READ),
    ],
)
def test_a_link_a_page_leads_to_is_refused_followed_on_instagram_or_read(
    hooked, keep_instagram_off, link, extra_info, end
):
    from yt_dlp import YoutubeDL

    hooked(keep_instagram_off)
    assert ends(lambda: YoutubeDL.extract_info(None, link, **extra_info)) == end
