import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import SplitResult, parse_qsl

if TYPE_CHECKING:
    from .store import Reason


def bare(hostname: str) -> str:
    return re.sub(r"^(www|m|mobile|music)\.", "", hostname.rstrip("."))


def _none(parts: SplitResult) -> None:
    return None


@dataclass(frozen=True)
class Site:
    hosts: tuple[str, ...]
    post: Callable[[SplitResult], str | None] = _none
    home: str | None = None
    tracking: tuple[str, ...] = ()
    reader: str = ""
    errors: tuple[tuple[str, "Reason"], ...] = ()
    posts: bool = False
    text_posts: bool = False
    refused: Callable[[SplitResult], str | None] = _none
    words_from_video: bool = False
    page_cookie: bool = False
    subdomains: bool = False


def _instagram(parts: SplitResult) -> str | None:
    if not parts.path.startswith("/share/") and (
        m := re.search(r"/(?:p|tv|reels?)/(?!audio/)([A-Za-z0-9_-]+)", parts.path)
    ):
        return f"https://www.instagram.com/reel/{m[1]}/"
    return None


def _instagram_refused(parts: SplitResult) -> str | None:
    if re.fullmatch(r"/explore/.*|/[^/]+(?:/reels|/tagged)?/?", parts.path):
        return (
            "the Instagram link names no post, as a profile or a place does, and unreel reads one post a link. "
            "Send the post's own link"
        )
    return None


INSTAGRAM = Site(
    ("instagram.com", "instagr.am"),
    _instagram,
    home="www.instagram.com",
    reader="Instagram",
    errors=(
        (r"exceeded the rate-limit|redirected to the login page", "blocked"),
        (r"Restricted Video", "restricted"),
        (r"Instagram sent an empty media response", "dead_or_blocked"),
        (r"There is no video in this post", "no_video"),
    ),
    posts=True,
    refused=_instagram_refused,
)


X_NO_POST = "X has no post at this link"


def _x(parts: SplitResult) -> str | None:
    if m := re.search(r"/status(?:es)?/(\d+)", parts.path):
        return f"https://x.com/i/status/{m[1]}"
    return None


X = Site(
    ("x.com", "twitter.com"),
    _x,
    reader="twitter",
    errors=(
        (r"No video could be found in this tweet", "no_video"),
        (X_NO_POST, "dead"),
    ),
    posts=True,
    text_posts=True,
)


def _youtube(parts: SplitResult) -> str | None:
    video = ""
    if bare(parts.hostname or "") == "youtu.be":
        video = parts.path.lstrip("/")
    elif parts.path.rstrip("/") in ("/watch", "/watch_popup"):
        video = dict(parse_qsl(parts.query)).get("v", "")
    elif m := re.match(r"/(?:shorts|live|embed|v|e)/(?!videoseries\b|live_stream\b)(.*)", parts.path):
        video = m[1]
    # Old share and embed codes run the id into the next word, as in `/v/<id>&hl=en`.
    if m := re.match(r"[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-])", video):
        return f"https://www.youtube.com/watch?v={m[0]}"
    return None


def _youtube_refused(parts: SplitResult) -> str | None:
    query = dict(parse_qsl(parts.query))
    if _youtube(parts):
        return None
    if parts.path.startswith("/post/") or "lb" in query:
        return "unreel cannot read a YouTube post: yt-dlp has no reader for one. Send the link of a video in it"
    # yt-dlp reads every video of a playlist or a channel before unreel sees that the link holds more than one.
    if "list" in query or re.match(
        r"/(?:playlist|@|channel/|c/|user/|results|feed/|hashtag/|embed/(?:videoseries|live_stream)\b)", parts.path
    ):
        return (
            "the YouTube link names no one video, as a playlist, a channel or a search does, and unreel reads one "
            "video a link. Send each video's own link"
        )
    return None


YOUTUBE = Site(
    ("youtube.com", "youtube-nocookie.com", "youtu.be"),
    _youtube,
    reader="youtube",
    errors=(
        (
            r"has been rate-limited by YouTube|requiring a captcha challenge|Sign in to confirm you.re not a bot",
            "blocked",
        ),
    ),
    refused=_youtube_refused,
)


def _facebook(parts: SplitResult) -> str | None:
    video = dict(parse_qsl(parts.query)).get("v", "") if re.fullmatch(r"/watch/?|/video\.php", parts.path) else ""
    if m := re.fullmatch(r"/(?:reel|[^/]+/videos(?:/[^/]+)?)/(\d+)/?", parts.path):
        video = m[1]
    return f"https://www.facebook.com/watch/?v={video}" if video.isdigit() else None


FACEBOOK = Site(("facebook.com", "web.facebook.com"), _facebook, home="www.facebook.com", tracking=("mibextid",))


LINKEDIN = Site(
    ("linkedin.com",),
    tracking=("trk",),
    subdomains=True,
    refused=lambda parts: "unreel does not read LinkedIn: its terms forbid reading it by machine",
)
REDDIT = Site(
    ("reddit.com", "redditmedia.com", "redd.it"),
    subdomains=True,
    tracking=("share_id",),
    refused=lambda parts: "unreel does not read Reddit: since May 2026 it shows a post only to a reader logged in",
)


def _threads(parts: SplitResult) -> str | None:
    if m := re.fullmatch(r"/(@[^/]+)/post/([\w-]+)(?:/media)?/?", parts.path):
        return f"https://www.threads.com/{m[1]}/post/{m[2]}"
    return None


THREADS = Site(("threads.com", "threads.net"), _threads)


def _twitch(parts: SplitResult) -> str | None:
    clips = bare(parts.hostname or "") == "clips.twitch.tv"
    if m := re.fullmatch(r"/(?!embed/?$)([^/]+)/?" if clips else r"(?:/[^/]+)?/clip/([^/]+)/?", parts.path):
        return f"https://clips.twitch.tv/{m[1]}"
    if not clips and (m := re.fullmatch(r"/(?:videos|[^/]+/v(?:ideo)?)/(\d+)/?", parts.path)):
        return f"https://www.twitch.tv/videos/{m[1]}"
    return None


TWITCH = Site(("twitch.tv", "clips.twitch.tv"), _twitch)


def _dailymotion(parts: SplitResult) -> str | None:
    short = bare(parts.hostname or "") == "dai.ly"
    if m := re.fullmatch(r"/([^/?_&#]+)/?" if short else r"/(?:embed/)?video/([^/?_&#]+)[^/]*/?", parts.path):
        return f"https://www.dailymotion.com/video/{m[1]}"
    return None


DAILYMOTION = Site(("dailymotion.com", "touch.dailymotion.com", "dai.ly"), _dailymotion)


def _ted(parts: SplitResult) -> str | None:
    if m := re.fullmatch(r"/talks(?:/lang/[^/]+)?/([\w-]+)/?", parts.path):
        return f"https://www.ted.com/talks/{m[1]}"
    return None


TED = Site(("ted.com", "embed.ted.com", "embed-ssl.ted.com"), _ted)


def _loom(parts: SplitResult) -> str | None:
    if m := re.fullmatch(r"/(?:share|embed)/([\da-f]{32})/?", parts.path):
        return f"https://www.loom.com/share/{m[1]}"
    return None


LOOM = Site(("loom.com",), _loom)


def _telegram(parts: SplitResult) -> str | None:
    # A `comment` names a reply in the post's discussion group, not the post.
    if "comment" not in dict(parse_qsl(parts.query, keep_blank_values=True)) and (
        m := re.fullmatch(r"/(?:s/)?([A-Za-z0-9_]+)/(\d+)/?", parts.path)
    ):
        return f"https://t.me/{m[1].lower()}/{m[2]}"
    return None


TELEGRAM = Site(("t.me", "telegram.me"), _telegram)


def _tiktok(parts: SplitResult) -> str | None:
    if m := re.fullmatch(r"/(?:@[^/]*/video|share/video|embed(?:/v2)?|v)/(\d+)(?:\.html)?/?", parts.path):
        return f"https://www.tiktok.com/@_/video/{m[1]}"
    return None


# TikTok's audio only format is the post's sound, which can be a song laid over the speech. Its video download
# answers 403 without the anonymous cookie the page read was given.
TIKTOK = Site(
    ("tiktok.com", "vm.tiktok.com", "vt.tiktok.com", "tiktokv.com"),
    _tiktok,
    tracking=("is_from_webapp", "sender_device", "_r", "_t"),
    reader="TikTok",
    errors=(
        (r"Your IP address is blocked from accessing this post", "blocked"),
        (r"You do not have permission to view this post", "restricted"),
    ),
    words_from_video=True,
    page_cookie=True,
)
RUMBLE = Site(("rumble.com",), tracking=("mref",))
SOUNDCLOUD = Site(("soundcloud.com",), home="soundcloud.com")
DROPBOX = Site(("dropbox.com",), home="www.dropbox.com", tracking=("dl",))

SITES = (
    INSTAGRAM,
    X,
    YOUTUBE,
    FACEBOOK,
    LINKEDIN,
    REDDIT,
    THREADS,
    TWITCH,
    DAILYMOTION,
    TED,
    LOOM,
    TELEGRAM,
    TIKTOK,
    RUMBLE,
    SOUNDCLOUD,
    DROPBOX,
)
NO_SITE = Site(())


def site_for(hostname: str) -> Site:
    host = bare(hostname)
    return next(
        (
            site
            for site in SITES
            if host in site.hosts or (site.subdomains and host.endswith(tuple(f".{h}" for h in site.hosts)))
        ),
        NO_SITE,
    )
