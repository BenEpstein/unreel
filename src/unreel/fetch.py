import bisect
import contextlib
import html
import json
import math
import re
import socket
import sys
import time
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import machine
from .addresses import NEEDS_AN_OUTSIDE_PROGRAM, PRIVATE_EXIT, refuse_private
from .model.guard import Job, Result
from .sites import SITES, X_NO_POST, Site, site_for
from .source import SourceType, canonical_url, is_instagram, is_instagram_host, refusal, site_of
from .store import REASONS, Failure, Reason, write_atomic, write_json

# --ignore-config keeps any user cookie config out. yt-dlp loads plugins from the home folder even with it, so
# --no-plugin-dirs keeps it to the code uv.lock pins. yt-dlp's fixups run ffmpeg and ffprobe on the download without
# words.KINDS, and unreel's own reads take a DASH m4a or an MPEG-TS stream named .mp4 as it comes. A proxy, the
# system's included, would look up the site's host itself, and ffmpeg as a downloader would too, past the check of
# every address in `addresses.refuse_private`.
YTDLP = [
    sys.executable,
    "-P",
    "-m",
    "unreel.fetch",
    "--ignore-config",
    "--no-plugin-dirs",
    "--fixup",
    "never",
    "--no-playlist",
    "--extractor-retries",
    "0",
    "--proxy",
    "",
    "--downloader",
    "native",
]

ERRORS: list[tuple[str, Reason]] = [
    (r"can't be seen by certain audiences|only available for registered users", "restricted"),
    (r"No video formats found", "no_video"),
    (r"Video unavailable|This video is unavailable|Private video|has been removed|account has been terminated", "dead"),
    (r"Unsupported URL", "unsupported"),
    (r"File is larger than max-filesize", "too_large"),
    (NEEDS_AN_OUTSIDE_PROGRAM, "unsupported"),
]
# Instagram answers a dead reel like a block, and sends a link that needs a login to the page a block sends to.
JUDGED_BY_THE_CONTROL_REEL: dict[Reason, tuple[Reason, str]] = {
    "dead_or_blocked": ("dead", "deleted or private"),
    "blocked": ("restricted", "asks for a login"),
}
KEEP_INSTAGRAM_OFF = "--keep-instagram-off"
# On a posts site a post with no video is no error, and yt-dlp then gives each item's image in `thumbnails`.
NO_VIDEO_IS_NO_ERROR = "--ignore-no-formats-error"
KEEP_ENTRIES = "--no-clean-info-json"
SEVERAL = ("playlist", "multi_video")
FOLLOW_EXIT = 86
SEVERAL_EXIT = 87
REFUSED_EXIT = 89
CANNOT_FOLLOW = "unreel cannot name the link to follow, send the Instagram link itself"
LEADS_ELSEWHERE = re.compile(rf"the link leads to Instagram at host \S+, {CANNOT_FOLLOW}")
# yt-dlp writes its cookie jar to this file when a step ends, and the next step of the job reads it back.
PAGE_COOKIE = "page-cookie.txt"

METADATA_KEYS = [
    "id",
    "extractor",
    "webpage_url",
    "title",
    "description",
    "uploader",
    "uploader_id",
    "channel",
    "timestamp",
    "upload_date",
    "duration",
    "language",
    "like_count",
    "comment_count",
    "view_count",
]


def classify(output: str) -> Failure:
    # yt-dlp puts a carriage return between `ERROR: ` and the message of a failed download.
    errors = [line for line in output.replace("\r", "").split("\n") if line.startswith("ERROR")]
    judged = "\n".join(errors) or output
    detail = errors[-1][:300] if errors else output.strip()[-300:]
    if elsewhere := LEADS_ELSEWHERE.search(judged):
        return Failure("leads_elsewhere", elsewhere[0])
    # yt-dlp echoes the link's own text into its errors, so a site's words count only on its own reader's lines.
    for site in SITES:
        for words, reason in site.errors:
            if re.search(rf"^ERROR: \[{re.escape(site.reader)}\] [\w-]+: .*(?:{words})", judged, re.MULTILINE):
                return Failure(reason, detail)
    for pattern, reason in ERRORS:
        if re.search(pattern, judged, re.MULTILINE):
            return Failure(reason, detail)
    return Failure("fetch_error", detail)


def _pace_instagram(job: Job) -> None:
    stamp = machine.instagram_stamp()
    last = float(stamp.read_text()) if stamp.exists() else time.time()
    job.sleep(last + job.settings.instagram_gap_s - time.time())
    write_atomic(stamp, str(time.time()))


def without_cookies(value: Any) -> Any:
    """yt-dlp's JSON carries the site's session cookies, and no cookie may be stored past its job."""
    if isinstance(value, dict):
        return {k: without_cookies(v) for k, v in value.items() if k.lower() not in ("cookies", "cookie")}
    if isinstance(value, list):
        return [without_cookies(v) for v in value]
    return value


class LeadsToInstagram(BaseException):
    def __init__(self, link: str) -> None:
        super().__init__(link)
        self.link = link


def _ytdlp(
    job: Job, cmd: list[str | Path], log: Path, watch: Callable[[], bool] | None = None, secret_out: bool = False
) -> Result:
    result = job.run([*YTDLP, *cmd], log, watch=watch, secret_out=secret_out)
    if result.code == PRIVATE_EXIT:
        raise Failure("private_address", result.err.strip().splitlines()[-1])
    if result.code == REFUSED_EXIT:
        raise Failure("unsupported", result.err.strip().splitlines()[-1])
    return result


def _site(url: str) -> Site:
    return site_for(urlsplit(url).hostname or "")


def _extract(job: Job, url: str, log: Path, *, reel: bool = False) -> dict[str, Any]:
    keep_off = []
    if is_instagram(url):
        _pace_instagram(job)
    else:
        keep_off = [KEEP_INSTAGRAM_OFF]
    site = _site(url)
    posts = [NO_VIDEO_IS_NO_ERROR] if site.posts and not reel else []
    cookie: list[str | Path] = ["--cookies", log.parent / PAGE_COOKIE] if site.page_cookie else []
    result = _ytdlp(
        job, [*keep_off, *posts, *cookie, "--skip-download", "--dump-single-json", url], log, secret_out=True
    )
    if result.code == FOLLOW_EXIT:
        raise LeadsToInstagram(canonical_url(result.out.strip()))
    if result.code == SEVERAL_EXIT:
        raise Failure("unsupported", "several videos in one link, one of them on Instagram, expected one video")
    if result.code != 0:
        raise classify(result.err)
    found: dict[str, Any] | None = without_cookies(json.loads(result.out))
    if found is None:
        raise Failure("no_video", f"yt-dlp's reader found nothing in the link: {result.err.strip()[-300:]}")
    return found


def info(job: Job, url: str, scratch: Path) -> dict[str, Any]:
    saved = scratch / "info.json"
    if saved.exists():
        stored: dict[str, Any] = json.loads(saved.read_text())
        return stored
    try:
        found = _read(job, url, scratch, "info")
    except LeadsToInstagram as leads:
        url = leads.link
        found = _read(job, url, scratch, "followed")
    items = post_items(found)
    if found.get("_type") in SEVERAL and items is None:
        raise Failure("unsupported", f"{len(found.get('entries') or [])} items in one link, expected one video")
    if items is None and _site(url).posts and is_video(found) and not found.get("formats"):
        raise Failure("no_video", "the video has no format to download")
    if found.get("is_live"):
        raise Failure(
            "unsupported",
            "a live stream has no end to save. "
            f"Once it is over, `{machine.command()} '<link>'` again reads the recording",
        )
    for n, item in enumerate(items or [], start=1):
        _size_from_link(n, item)
        # A load of the saved info downloads the formats yt-dlp picked when it read the link, whatever format is
        # asked, and KEEP_ENTRIES keeps them.
        item.pop("requested_formats", None)
    write_json(saved, found)
    job.record.events.emit("info", extractor=found.get("extractor"), duration=found.get("duration"))
    return found


def _blocks() -> dict[str, float]:
    stamp = machine.block_stamp()
    blocks: dict[str, float] = json.loads(stamp.read_text()) if stamp.exists() else {}
    return blocks


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def _read(job: Job, url: str, scratch: Path, log: str) -> dict[str, Any]:
    site = site_of(url)
    at = _blocks().get(site)
    if at is not None and (left := at + job.settings.site_block_s - time.time()) > 0:
        raise Failure(
            "blocked",
            f"{site} blocked this Mac at {_clock(at)}, so unreel leaves it alone until "
            f"{_clock(at + job.settings.site_block_s)}, {math.ceil(left / 60)} min from now. "
            "Send the link again after that",
        )
    try:
        return _judged(job, url, scratch, log)
    except Failure as failure:
        if failure.reason == "blocked":
            write_atomic(machine.block_stamp(), json.dumps({**_blocks(), site: time.time()}))
            job.record.events.emit("guard", rule="site_block", site=site, for_s=job.settings.site_block_s)
        raise


def _judged(job: Job, url: str, scratch: Path, log: str) -> dict[str, Any]:
    try:
        return _extract(job, url, scratch / log)
    except Failure as failure:
        if not (is_instagram(url) and failure.reason in JUDGED_BY_THE_CONTROL_REEL):
            raise
        try:
            # A control reel with no video does not load, as when it is read alone.
            _extract(job, job.settings.control_reel, scratch / "control", reel=True)
        except Failure as control:
            if not REASONS[control.reason].fetch_answer:
                raise
            job.record.events.emit("control_reel", ok=False, reason=control.reason, detail=control.detail)
            raise Failure("blocked", f"the control reel failed too: {control.detail}") from failure
        judged, said = JUDGED_BY_THE_CONTROL_REEL[failure.reason]
        job.record.events.emit("control_reel", ok=True, judged=judged)
        raise Failure(judged, f"{said}, the control reel still loads: {failure.detail}") from failure


def _page_cookie(scratch: Path) -> list[str | Path]:
    cookie = scratch / PAGE_COOKIE
    return ["--cookies", cookie] if cookie.exists() else []


def forget_page_cookie(scratch: Path) -> None:
    """The saved format links fail without the cookie, so the next attempt reads the page again."""
    if (cookie := scratch / PAGE_COOKIE).exists():
        (scratch / "info.json").unlink(missing_ok=True)
        cookie.unlink()


def forget_page_cookies(library_scratch: Path) -> None:
    for cookie in library_scratch.glob(f"*/{PAGE_COOKIE}"):
        forget_page_cookie(cookie.parent)


def is_video(item: dict[str, Any]) -> bool:
    """yt-dlp gives a video a length even when it finds no format to download."""
    return bool(item.get("formats")) or item.get("duration") is not None


def page_site(found: dict[str, Any]) -> Site:
    return _site(found.get("webpage_url") or "")


def source_type(found: dict[str, Any]) -> SourceType:
    site = page_site(found)
    if not site.posts:
        return "video"
    if found.get("_type") in SEVERAL:
        return "carousel"
    if is_video(found):
        return "video"
    return "text post" if site.text_posts and not found.get("thumbnails") else "image post"


def post_items(found: dict[str, Any]) -> list[dict[str, Any]] | None:
    """A post's items in its order, or None when the link is not a post."""
    items: dict[SourceType, list[dict[str, Any]]] = {
        "carousel": found.get("entries") or [],
        "image post": [found],
        "text post": [],
    }
    return items.get(source_type(found))


def metadata(found: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: found[key] for key in METADATA_KEYS if found.get(key) is not None},
        "source_type": source_type(found),
    }


def captions(job: Job, scratch: Path, track: tuple[str, bool]) -> list[dict[str, Any]]:
    key, automatic = track
    result = _ytdlp(
        job,
        [
            "--load-info-json",
            scratch / "info.json",
            *_page_cookie(scratch),
            "--skip-download",
            "--write-auto-subs" if automatic else "--write-subs",
            "--sub-langs",
            key,
            "--sub-format",
            "json3/vtt",
            "-o",
            scratch / "captions",
        ],
        scratch / "captions-fetch",
    )
    json3, vtt = (scratch / f"captions.{key}.{form}" for form in ("json3", "vtt"))
    if result.code != 0 or not (json3.exists() or vtt.exists()):
        raise Failure("captions_failed", classify(result.err).detail)
    lines = parse_json3(json.loads(json3.read_text())) if json3.exists() else parse_vtt(vtt.read_bytes())
    if not lines:
        raise Failure("captions_failed", f"track {key} is empty")
    return lines


def parse_json3(data: dict[str, Any]) -> list[dict[str, Any]]:
    lines = []
    for event in data.get("events", []):
        text = "".join(seg.get("utf8", "") for seg in event.get("segs", []))
        text = " ".join(text.split())
        if not text:
            continue
        start = event["tStartMs"] / 1000
        lines.append({"start": start, "end": start + event.get("dDurationMs", 0) / 1000, "text": text})
    # Automatic captions stay on screen while the next line rolls in, so their times overlap.
    for line, following in pairwise(lines):
        line["end"] = min(line["end"], following["start"])
    return lines


# In WebVTT a line holding "-->" starts a cue, but yt-dlp's parser reads it as text when no blank line comes before.
# TED's caption fragments end without one, so yt-dlp joins them that way.
GLUED_CUE = re.compile(rb"^((?:[^\r\n]+(?:\r\n|[\r\n])){2})(?=[^\r\n]*-->)", re.MULTILINE)


def parse_vtt(data: bytes) -> list[dict[str, Any]]:
    from yt_dlp import webvtt

    try:
        cues = [cue for cue in webvtt.parse_fragment(GLUED_CUE.sub(rb"\1\n", data)) if isinstance(cue, webvtt.CueBlock)]
    except (webvtt.ParseError, UnicodeDecodeError) as error:
        raise Failure("captions_failed", f"the vtt captions do not parse: {error}") from error
    lines: list[dict[str, Any]] = []
    previous = 0.0
    for cue in cues:
        # yt-dlp's parser counts time in the 90 kHz ticks of MPEG.
        start, end = cue.start / 90000, cue.end / 90000
        if end < start or start < previous:
            raise Failure("captions_failed", f"the vtt captions' times go backwards at {start:.3f} s")
        previous = start
        text = " ".join(html.unescape(re.sub(r"<[^>]*>", "", cue.text)).split())
        line = {"start": start, "end": end, "text": text}
        # A TED fragment repeats the cue the one before ended on, which yt-dlp's join misses with no blank line before.
        if text and (not lines or lines[-1] != line):
            lines.append(line)
    # Rolling captions stay on screen while the next line comes in. Lines that start together are two speakers.
    starts = [line["start"] for line in lines]
    for line in lines:
        if (later := bisect.bisect_right(starts, line["start"])) < len(starts):
            line["end"] = min(line["end"], starts[later])
    return lines


def has_video(found: dict[str, Any]) -> bool:
    return any(f.get("vcodec") != "none" for f in found.get("formats") or [])


def played(items: list[dict[str, Any]]) -> list[int]:
    return [n for n, item in enumerate(items, start=1) if has_video(item)]


def media(job: Job, scratch: Path, choice: list[str], item: int | None = None) -> Path:
    return _one(job, scratch, "media", choice, item)


def video(job: Job, scratch: Path, choice: list[str], item: int | None = None) -> Path:
    return _one(job, scratch, "video", choice, item)


def _one(job: Job, scratch: Path, kind: str, choice: list[str], item: int | None) -> Path:
    if item is not None:
        kind, choice = f"{kind}-{item}", [*choice, KEEP_ENTRIES, "--playlist-items", str(item)]
    (file,) = _download(job, scratch, kind, f"{kind}.%(ext)s", choice)
    return file


IMAGE = "image-"
X_IMAGE = "unreel_image"
# On a post's info, true when the post is of an X Article, read only to its opening.
X_ARTICLE = "unreel_x_article"
# An Instagram image link names its size, as in `stp=dst-jpg_e35_s1080x1080_tt6`.
SIZE_IN_LINK = re.compile(r"[_=][sp](\d+)x(\d+)(?=[_&.]|$)")


def _size_from_link(n: int, item: dict[str, Any]) -> None:
    """Logged out, Instagram gives an image's links no width, and yt-dlp then picks one by the order of the links."""
    for thumbnail in item.get("thumbnails") or []:
        if thumbnail.get("width") is None and (size := SIZE_IN_LINK.search(thumbnail["url"])):
            thumbnail["width"], thumbnail["height"] = int(size[1]), int(size[2])
    if not any(thumbnail.get("width") for thumbnail in item.get("thumbnails") or []):
        raise Failure("fetch_error", f"no image of item {n} names its size, so unreel cannot pick the largest")


# yt-dlp falls back to a smaller size of an image, saying so only in these lines.
IMAGE_CUT = re.compile(
    r"^(?:WARNING: Unable to download \w+ thumbnail|\[info\] \w+ Thumbnail \S+ does not exist).*", re.MULTILINE
)


def images(job: Job, scratch: Path, count: int) -> list[Path]:
    """Each item's largest image, an image's own or a video's cover, in the post's order."""
    # yt-dlp writes an image in place, with no .part file, and only warns when it is cut short or falls back to a
    # smaller size. So an image left by an earlier attempt may be cut, and is fetched again.
    for left in scratch.glob(f"{IMAGE}*"):
        left.unlink()
    choice = [NO_VIDEO_IS_NO_ERROR, KEEP_ENTRIES, "--skip-download", "--write-thumbnail"]
    found = _download(job, scratch, "images", f"{IMAGE}%(playlist_index|1)s.%(ext)s", choice, count, IMAGE_CUT)
    # yt-dlp pads the index to the width of the last one, so the names sort in the post's order.
    return sorted(found)


def _download(
    job: Job, scratch: Path, kind: str, out: str, choice: list[str], count: int = 1, cut: re.Pattern[str] | None = None
) -> list[Path]:
    """`out` is yt-dlp's output template, and every file of the download starts with its text before the first field."""

    def files() -> list[Path]:
        return list(scratch.glob(f"{out.partition('%')[0]}*"))

    def downloaded() -> list[Path]:
        return [p for p in files() if ".part" not in p.name and p.suffix != ".ytdl"]

    from yt_dlp.utils import parse_bytes

    window, floor = job.settings.download_window_s, job.settings.download_min_kb_s
    cap = parse_bytes(job.settings.max_download)
    assert cap

    def sizes(fragments: bool) -> dict[int, int]:
        found = {}
        for file in files():
            if "-Frag" in file.name and not fragments:
                continue
            # yt-dlp renames and deletes its partial files while it runs.
            with contextlib.suppress(FileNotFoundError):
                stat = file.stat()
                found[stat.st_ino] = stat.st_size
        return found

    # A fragment's bytes are brought once, when yt-dlp appends it to the .part file.
    seen = sizes(fragments=False)
    brought = 0
    since = time.monotonic()

    def check_download() -> bool:
        nonlocal seen, brought, since
        # --max-filesize needs the size the server states, and a stream states none.
        if (held := max(sizes(fragments=True).values(), default=0)) > cap:
            job.record.events.emit("guard", rule="download_cap", bytes=held, max_download=job.settings.max_download)
            raise Failure("too_large", f"the download passed {job.settings.max_download} on disk")
        now_seen = sizes(fragments=False)
        # A file that shrank was started over by yt-dlp, so all of it is new.
        brought += sum(size - seen.get(ino, 0) if size >= seen.get(ino, 0) else size for ino, size in now_seen.items())
        seen = now_seen
        now = time.monotonic()
        if now - since >= window:
            if brought < floor * 1024 * window:
                job.record.events.emit("guard", rule="download_floor", bytes=brought, window_s=window, min_kb_s=floor)
                raise Failure(
                    "fetch_error", f"the download brought {brought // 1024} KB in {window} s, under {floor} KB/s"
                )
            brought, since = 0, now
        return False

    if not downloaded():
        try:
            result = _ytdlp(
                job,
                [
                    "--load-info-json",
                    scratch / "info.json",
                    *_page_cookie(scratch),
                    *choice,
                    "--ffmpeg-location",
                    job.settings.ffmpeg_dir,
                    "--max-filesize",
                    job.settings.max_download,
                    "-o",
                    scratch / out,
                ],
                scratch / f"{kind}-fetch",
                watch=check_download,
            )
        except Failure as failure:
            if failure.reason != "fetch_error":
                raise
            for part in files():
                part.unlink()
            (scratch / "info.json").unlink()
            raise
        # A video or audio download that writes nothing says why in its output, such as a file over --max-filesize.
        if result.code != 0 or (cut is None and not downloaded()):
            # The saved format URLs expire, so the retry must extract fresh ones.
            (scratch / "info.json").unlink(missing_ok=True)
            raise classify(result.err if result.code else result.out + result.err)
        said = cut.search(result.out + result.err) if cut else None
        if (brought := len(downloaded())) != count or said:
            for file in downloaded():
                file.unlink()
            (scratch / "info.json").unlink()
            why = said[0][:300] if said else "the rest did not download"
            raise Failure("fetch_error", f"yt-dlp brought {brought} of {count} files, {why}")
    return downloaded()


def _refuse_followed_links(keep_instagram_off: bool) -> None:
    # A link a read follows meets the refusals of a sent link. yt-dlp reads a link a page leads to through
    # extract_info, and its requests handler follows a redirect inside the request, where rebuild_method is the first
    # place that holds its link. Every other request to Instagram meets the host lookup. curl_cffi looks hosts up in
    # C and follows redirects there: a reader that impersonates a browser and is redirected gets past all of these.
    # LeadsToInstagram is a BaseException because yt-dlp's request director takes any Exception from a handler for a
    # bug and tries the next handler.
    from yt_dlp import YoutubeDL
    from yt_dlp.networking._requests import RequestsSession

    extract_info = YoutubeDL.extract_info
    rebuild_method = RequestsSession.rebuild_method
    getaddrinfo = socket.getaddrinfo

    def refuse_shape(url: str) -> None:
        if why := refusal(url):
            print(why, file=sys.stderr)
            raise SystemExit(REFUSED_EXIT)

    def lead_to_instagram(url: str) -> None:
        if keep_instagram_off and is_instagram(url):
            raise LeadsToInstagram(url)

    def refuse_link(ydl: YoutubeDL, url: str, *args: Any, **kwargs: Any) -> Any:
        if (
            keep_instagram_off
            and is_instagram(url)
            and (kwargs.get("extra_info") or {}).get("playlist_index") is not None
        ):
            raise SystemExit(SEVERAL_EXIT)
        refuse_shape(url)
        lead_to_instagram(url)
        return extract_info(ydl, url, *args, **kwargs)

    def refuse_redirect(session: RequestsSession, prepared: Any, response: Any) -> None:
        rebuild_method(session, prepared, response)
        # A redirect inside one site is part of reading it: Instagram sends a reader it holds back to /challenge/,
        # which has the shape of a profile.
        if _site(prepared.url) is not _site(response.url):
            refuse_shape(prepared.url)
        lead_to_instagram(prepared.url)

    def refuse_host(host: str | bytes | None, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host or ""
        if is_instagram_host(name):
            raise OSError(f"the link leads to Instagram at host {name}, {CANNOT_FOLLOW}")
        return getaddrinfo(host, *args, **kwargs)

    YoutubeDL.extract_info = refuse_link
    RequestsSession.rebuild_method = refuse_redirect
    if keep_instagram_off:
        socket.getaddrinfo = refuse_host


def _read_the_saved_info_only() -> None:
    # yt-dlp reads the link again when a saved info fails to download. On Instagram that read would skip the pace.
    from yt_dlp import YoutubeDL

    def refuse(ydl: YoutubeDL, urls: list[str]) -> int:
        ydl.to_stderr("unreel: the saved info failed to download, and unreel reads no link again here")
        raise SystemExit(1)

    YoutubeDL.download = refuse


def _read_x_posts() -> None:
    # yt-dlp's X reader keeps only a post's videos and the text X cuts at 280 characters, though X's answer holds the
    # post's photos, a long post's full text and a quoted post's text. Shown as media of their own and as the text,
    # yt-dlp keeps them. A link in a post it follows; unreel reads a post whose link leads to a plain page or another X
    # post as the post itself. yt-dlp asks X to leave an Article out; to a logged out reader X gives its title, its
    # opening and its cover, never the rest.
    from yt_dlp.extractor import gen_extractor_classes
    from yt_dlp.extractor.twitter import TwitterIE
    from yt_dlp.utils import ExtractorError, traverse_obj

    to_legacy = TwitterIE._graphql_to_legacy
    real_extract = TwitterIE._real_extract
    query = TwitterIE._build_graphql_query

    def with_article(ie: TwitterIE, twid: str) -> dict[str, Any]:
        asked: dict[str, Any] = query(ie, twid)
        asked["features"]["responsive_web_twitter_article_tweet_consumption_enabled"] = True
        asked["fieldToggles"]["withArticleRichContentState"] = True
        return asked

    def text(result: dict[str, Any]) -> str | None:
        said = (("note_tweet", "note_tweet_results", "result", "text"), ("legacy", "full_text"))
        found: str | None = traverse_obj(result, (said, {str}), get_all=False)
        return found

    unwrap = ("tweet", None)
    repost = ("legacy", "retweeted_status_result", "result", unwrap, {dict})
    quote = ("quoted_status_result", "result", unwrap, {dict})
    user = ("core", "user_results", "result", ("legacy", "core"), "screen_name", {str})
    article = ("article", "article", {dict})
    articles: set[str] = set()

    def as_image(cover: dict[str, Any]) -> dict[str, Any]:
        image = cover["media_info"]
        size = {"width": image["original_img_width"], "height": image["original_img_height"]}
        return {
            "type": X_IMAGE,
            "id_str": cover["media_id"],
            "media_url_https": image["original_img_url"],
            "original_info": size,
        }

    def kept(ie: TwitterIE, data: Any, twid: str) -> dict[str, Any]:
        status: dict[str, Any] = to_legacy(ie, data, twid)
        tweet = traverse_obj(data, ("tweetResult", "result", unwrap, {dict}), get_all=False)
        if not tweet:
            if data == {"tweetResult": {}}:
                raise ExtractorError(f"{X_NO_POST}: it was deleted, or the link is wrong", expected=True)
            raise ExtractorError("X's answer holds no post, in a shape unreel does not know", expected=True)
        reposted = traverse_obj(tweet, repost, get_all=False)
        for kept_status, result in ((status, tweet), (status.get("retweeted_status"), reposted or {})):
            if not kept_status:
                continue
            kept_status["full_text"] = text(result) or kept_status.get("full_text")
            quoted = traverse_obj(result, quote, get_all=False) or {}
            if said := text(quoted):
                name = traverse_obj(quoted, user, get_all=False)
                kept_status["full_text"] += f"\n\nQuoting{f' @{name}' if name else ''}: {said}"
            for media in traverse_obj(kept_status, ("extended_entities", "media", lambda _, m: m["type"] == "photo")):
                media["type"] = X_IMAGE
            if opened := traverse_obj(result, article, get_all=False):
                articles.add(twid)
                kept_status["full_text"] += f'\n\nArticle "{opened["title"]}": {opened["preview_text"]}'
                cover = traverse_obj(opened, ("cover_media", {dict}), get_all=False)
                if cover and "extended_entities" not in kept_status:
                    kept_status["extended_entities"] = {"media": [as_image(cover)]}
        return status

    def is_the_post(url: str) -> bool:
        reader = next(reader for reader in gen_extractor_classes() if reader.suitable(url))
        return bool(reader.ie_key() in ("Generic", TwitterIE.ie_key())) and not is_instagram(url)

    def read(ie: TwitterIE, url: str) -> dict[str, Any]:
        found: dict[str, Any] = real_extract(ie, url)
        if ie._match_valid_url(url)["id"] in articles:
            found[X_ARTICLE] = True
        if found.get("_type") == "url" and is_the_post(found["url"]):
            return {k: v for k, v in found.items() if k not in ("_type", "url", "ie_key")}
        return found

    TwitterIE._build_graphql_query = with_article
    TwitterIE._graphql_to_legacy = kept
    TwitterIE._real_extract = read


def main(args: list[str]) -> None:
    refuse_private()
    _read_x_posts()
    keep_instagram_off = KEEP_INSTAGRAM_OFF in args
    if keep_instagram_off:
        args.remove(KEEP_INSTAGRAM_OFF)
    _refuse_followed_links(keep_instagram_off)
    if "--load-info-json" in args:
        _read_the_saved_info_only()
    import yt_dlp

    try:
        yt_dlp.main(args)
    except LeadsToInstagram as leads:
        print(leads.link)
        raise SystemExit(FOLLOW_EXIT) from None


if __name__ == "__main__":
    main(sys.argv[1:])
