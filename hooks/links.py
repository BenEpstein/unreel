"""Every link kind unreel reads, each with a public post of an official account and what it must give back.

`uv run --locked python hooks/links.py check [<name> ...] [--site <host>]` is the download check: it reads each link
as a save reads it, logged out, holding the turn, at the Instagram pace, downloads what a save downloads before its
models, and checks what came back. `--record` also writes the recording of each kind that passes, for the fast tests in
`tests/test_end_to_end.py`. `--json` prints one line per kind for `check.py`.
"""

import argparse
import json
import re
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from importlib import metadata
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.parse import parse_qsl, urlencode, urlsplit

from fetch_link import holding_the_turn
from unreel import fetch
from unreel import settings as settings_module
from unreel.model import screen, words
from unreel.model.guard import Job, Result
from unreel.sites import DROPBOX, LINKEDIN, LOOM, NO_SITE, REDDIT, RUMBLE, THREADS, Site, X, site_for
from unreel.source import SourceType, source_for
from unreel.store import Failure, Reason, Record, fold

RECORDINGS = Path(__file__).resolve().parents[1] / "tests" / "recordings"
READ = "--dump-single-json"
# A CDN edge host names its city and node, as `video-tlv3-1.xx.fbcdn.net`.
WHERE_FROM = re.compile(r"[?&/]ip[=/]|\.fna\.fbcdn\.net|(?:^|[/.-])[a-z]+\d+-\d+(?=[.-])|_nc_|---sn-")
EDGES = [
    (re.compile(r"^([\w-]+)\.f[a-z]{3}\d+-\d+\.fna\.fbcdn\.net$"), r"\1.xx.fbcdn.net"),
    (re.compile(r"^scontent-[a-z]{3}\d+-\d+\.cdninstagram\.com$"), "scontent.cdninstagram.com"),
    (re.compile(r"^rr\d+---sn-[\w-]+\.googlevideo\.com$"), "rr1---edge.googlevideo.com"),
]
# YouTube's manifest links carry the request in their path, as `/expire/<t>/ei/<id>/ip/<address>/...`.
PATH_REQUEST = re.compile(r"/expire/.*")
LINK = re.compile(r"https?://([^/\s]+)\S*")
SIZE = "stp"
LENGTH_SLACK_S = 1.0
X_NO_VIDEO = "X answered that the post has no video, as it sometimes does for a logged out reader"

Item = Literal["image", "video"]
Outcome = Literal["pass", "fail", "not_started", "blocked", "no_video"]
NOT_READY = ("no_headroom", "stopped", "not_set_up")


class Kind(NamedTuple):
    link: str
    source_type: SourceType
    says: str
    items: tuple[Item, ...] = ()
    length_s: float | None = None
    sound: bool = True
    captions: bool = False
    picture: bool = True
    # A long talk's screen video is about a GB, and youtube-video checks the same download. A site of one file serves
    # the screen the file the sound came from.
    screen_download: bool = True
    gaps: tuple[str, ...] = ()
    fails: Reason | None = None


NO_AUDIO = "no audio track"
NO_VIDEO = f"{NO_AUDIO}: a post with no video"
AN_IMAGE = f"{NO_AUDIO}: an image"
A_PDF = f"{NO_AUDIO}: a PDF"
ARTICLE_CUT = "an X Article is read only to its title, opening and cover: the rest needs a login"
KINDS: dict[str, Kind] = {
    "x-video": Kind("https://x.com/NASA_SLS/status/1005128647349624832", "video", "space exploration", length_s=60.4),
    "x-video-1": Kind(
        "https://x.com/SpaceX/status/2127259535353995654/video/1",
        "video",
        "lands on the Of Course I Still Love You droneship",
        length_s=12.6,
    ),
    "x-text": Kind(
        "https://x.com/NWS_NTWC/status/2127267893574275172",
        "text post",
        "No tsunami observed",
        picture=False,
        gaps=(NO_VIDEO,),
    ),
    "x-long-text": Kind(
        "https://x.com/AnthropicAI/status/2128191064435802542",
        "text post",
        "while the technology is still relatively new",
        picture=False,
        gaps=(NO_VIDEO,),
    ),
    "x-photo": Kind(
        "https://x.com/NASA/status/2127445862754222188",
        "image post",
        "this supernova remnant's past and evolution",
        ("image",),
        gaps=(NO_VIDEO,),
    ),
    "x-photos": Kind(
        "https://x.com/SpaceX/status/2127103736019566868",
        "carousel",
        "Cygnus cargo mission to the",
        ("image", "image", "image", "image"),
        gaps=(NO_VIDEO,),
    ),
    "x-photo-and-video": Kind(
        "https://x.com/NWS/status/2125280854251278457",
        "carousel",
        "across the nation on Thanksgiving day",
        ("image", "video"),
    ),
    "x-reply": Kind(
        "https://x.com/OpenAI/status/2128137041762533531",
        "video",
        "helping you get the difference back",
        length_s=23.0,
    ),
    "x-quote": Kind(
        "https://x.com/Starlink/status/2127468290918551566",
        "text post",
        "Quoting @Starlink: Black Friday",
        picture=False,
        gaps=(NO_VIDEO,),
    ),
    "x-quote-of-a-video": Kind(
        "https://x.com/NOAA/status/2124890189747134973",
        "video",
        "Quoting @NOAAFisheries: Still working on your Thanksgiving menu",
        length_s=5.0,
        sound=False,
        gaps=(NO_AUDIO,),
    ),
    "x-chain": Kind(
        "https://x.com/OpenAI/status/2125305606685053416",
        "video",
        "Both found signals worth a second look",
        length_s=106.2,
    ),
    # Logged out, X gives an Article post with the Article's title, opening and cover, and an Article's own link as a
    # login page.
    "x-article-post": Kind(
        "https://x.com/Write/status/1765884209527394325",
        "image post",
        'Article "Introducing Articles on X": Today, we are excited to announce Articles',
        ("image",),
        gaps=(NO_VIDEO, ARTICLE_CUT),
    ),
    "x-article": Kind("https://x.com/i/article/1765821414056120320", "text post", "", fails="unsupported"),
    "instagram-reel": Kind("https://www.instagram.com/reel/DRIwnlcko1Y/", "video", "#Ocean #SeaLevel", length_s=70.1),
    "instagram-video-post": Kind(
        "https://www.instagram.com/p/Dcea3BiPTBm/",
        "video",
        "congratulations to the spacewalkers from the teams on Earth",
        length_s=41.1,
    ),
    "instagram-image": Kind(
        "https://www.instagram.com/p/DcOX3hWFiey/",
        "image post",
        "#NASA #Universe #Nebula",
        ("image",),
        gaps=(NO_VIDEO,),
    ),
    "instagram-carousel": Kind(
        "https://www.instagram.com/p/DchLnq8E21N/",
        "carousel",
        "#NASA #Roman #Launch",
        ("image", "image"),
        gaps=(NO_VIDEO,),
    ),
    "instagram-carousel-with-a-video": Kind(
        "https://www.instagram.com/p/Dd7GZ70jYuM/",
        "carousel",
        "#LaFabriqueduTemps #LouisVuitton",
        ("image", "video", "image", "image"),
    ),
    "youtube-video": Kind(
        "https://www.youtube.com/watch?v=PN-iD6VTmyc",
        "video",
        "Credit: NASA/JPL-Caltech",
        length_s=214.9,
        captions=True,
    ),
    "youtube-short": Kind(
        "https://www.youtube.com/shorts/MT8tg5b3b8E",
        "video",
        "artemis-ii-multimedia/ Credit: NASA",
        length_s=53.1,
    ),
    "youtube-talk": Kind(
        "https://www.youtube.com/watch?v=lVynu4bo1rY",
        "video",
        "playlist?list=PLoROMvodv4rMqXOcazWaTUHhq-yembLCV",
        length_s=5353.7,
        captions=True,
        screen_download=False,
    ),
    "tiktok": Kind(
        "https://www.tiktok.com/@nasa/video/7676868860749827342",
        "video",
        "The Moon understood the assignment",
        length_s=28.9,
    ),
    "facebook": Kind(
        "https://www.facebook.com/watch/?v=3460491167532361",
        "video",
        "covered in class this week: https://www.nasa.gov/image-feature/artemis-ii-map",
        length_s=26.0,
    ),
    "twitch": Kind(
        "https://clips.twitch.tv/ColdbloodedManlyPicklesHeyGuys-GQHPw9w7lt3PJQkX",
        "video",
        "Launch of Artemis II Moon Mission",
        length_s=60.0,
    ),
    "dailymotion": Kind(
        "https://www.dailymotion.com/video/x8w9gy0",
        "video",
        "can also be used to experience an eclipse",
        length_s=125.5,
    ),
    "ted": Kind(
        "https://www.ted.com/talks/terry_moore_how_to_tie_your_shoes",
        "video",
        "share a better way",
        length_s=162.0,
        captions=True,
    ),
    "telegram": Kind("https://t.me/telegram/443", "video", "add it to their editor", length_s=16.5),
    "soundcloud": Kind(
        "https://soundcloud.com/nasa/black-hole-sonification-perseus",
        "video",
        "SYSTEM Sounds (M. Russo, A. Santaguida)",
        length_s=34.1,
        picture=False,
    ),
    "image": Kind(
        "https://assets.science.nasa.gov/content/dam/science/cds/svs/a010000/a014900/a014974/NASA_Pandora_SmallSat_Infographic.png",
        "image",
        "NASA_Pandora_SmallSat_Infographic",
        sound=False,
        gaps=(AN_IMAGE,),
    ),
    "pdf": Kind(
        "https://astrobiology.nasa.gov/uploads/filer_public/4a/dd/4adda244-d5bb-4b8b-803a-f76b49a3174f/about_nasa_astrobiology_program-july15.pdf",
        "pdf",
        "about_nasa_astrobiology_program-july15",
        sound=False,
        gaps=(A_PDF,),
    ),
}
# A site no official account shows in public, or one unreel refuses or has no reader for, has no link kind: its link
# shape tests in tests/sites/ are all it has.
NO_EXAMPLE: dict[Site, str] = {
    DROPBOX: "no official account's own post on Dropbox was found to share in public",
    LOOM: "no official account shares a Loom in public, and Loom keeps its videos out of search",
    LINKEDIN: "a LinkedIn link sent to unreel is refused",
    REDDIT: "a Reddit link sent to unreel is refused",
    RUMBLE: "Rumble answers this Mac's logged out reads with HTTP 403, and the maintainer does not need Rumble proved",
    THREADS: "yt-dlp has no Threads reader, so a Threads link ends unsupported",
}


class Seen(NamedTuple):
    source_type: SourceType
    text: str
    items: tuple[Item, ...]
    length_s: float | None
    sound: bool | None
    captions: bool
    picture: bool


def differences(want: Kind, seen: Seen) -> list[str]:
    wrong = []
    if seen.source_type != want.source_type:
        wrong.append(f"a {seen.source_type}, not a {want.source_type}")
    if fold(want.says) not in fold(seen.text):
        wrong.append(f"its text lacks {want.says!r}: {seen.text[-200:]!r}")
    if seen.items != want.items:
        wrong.append(f"items {list(seen.items)}, not {list(want.items)}")
    if (seen.length_s is None) != (want.length_s is None) or (
        seen.length_s is not None and want.length_s is not None and abs(seen.length_s - want.length_s) > LENGTH_SLACK_S
    ):
        wrong.append(f"{seen.length_s} s long, not {want.length_s} s")
    if seen.sound is not None and seen.sound != want.sound:
        wrong.append("sound" if seen.sound else "no sound")
    if seen.captions != want.captions:
        wrong.append("captions" if seen.captions else "no captions")
    if seen.picture != want.picture:
        wrong.append("a picture" if seen.picture else "no picture")
    return wrong


@dataclass
class Recording(Job):
    answers: list[dict[str, Any]] = field(default_factory=list)

    def run(self, cmd: list[str | Path], *args: Any, **kwargs: Any) -> Result:
        result = super().run(cmd, *args, **kwargs)
        if READ in cmd:
            self.answers.append(answer(str(cmd[-1]), result))
        return result


def without_comments(value: Any) -> Any:
    """Comments are other people's words, and unreel reads none."""
    if isinstance(value, dict):
        return {k: without_comments(v) for k, v in value.items() if k != "comments"}
    if isinstance(value, list):
        return [without_comments(v) for v in value]
    return value


def without_where(value: Any) -> Any:
    """A media link names the CDN edge that served this Mac and the request, in its query or its path. unreel reads
    only an image's size."""
    if isinstance(value, dict):
        return {k: without_where(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_where(v) for v in value]
    if not (isinstance(value, str) and value.startswith(("http://", "https://"))):
        return value
    parts = urlsplit(value)
    host = next((edge.sub(neutral, parts.netloc) for edge, neutral in EDGES if edge.match(parts.netloc)), parts.netloc)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k == SIZE])
    return parts._replace(netloc=host, path=PATH_REQUEST.sub("", parts.path), query=query).geturl()


def answer(link: str, result: Result) -> dict[str, Any]:
    try:
        out = without_where(without_comments(fetch.without_cookies(json.loads(result.out))))
    except json.JSONDecodeError:
        out = result.out
    return {"link": link, "code": result.code, "out": out, "err": result.err.replace(str(Path.home()), "~")}


def seen(job: Job, found: dict[str, Any], screen_download: bool) -> Seen:
    scratch = job.record.scratch
    printed = screen.direct_printed(job, found)
    kind = printed.kind if printed else fetch.source_type(found)
    items = fetch.post_items(found)
    length, sound, track = None, None, None
    if (said := found.get("duration")) is not None:
        words.refuse_too_long(job, said, "the link")
    if items:
        fetch.images(job, scratch, len(items))
        for item in fetch.played(items):
            fetch.media(job, scratch, words.download_format(fetch.page_site(found)), item)
            video = fetch.video(job, scratch, screen.download_format(job.settings.screen_max_side), item)
            if not words.probe(job, video, scratch).has_video:
                raise Failure("no_video", f"the screen's download of item {item} has no video stream")
    elif kind == "video":
        if track := words.caption_track(found, None):
            fetch.captions(job, scratch, track)
            length = round(found["duration"], 1)
        else:
            probed = words.probe(job, fetch.media(job, scratch, words.download_format(fetch.page_site(found))), scratch)
            length, sound = round(probed.duration, 1), probed.has_audio
        if screen_download and fetch.has_video(found):
            video = fetch.video(job, scratch, screen.download_format(job.settings.screen_max_side))
            if not words.probe(job, video, scratch).has_video:
                raise Failure("no_video", "the screen's download has no video stream")
    return Seen(
        kind,
        str(found.get("description") or found.get("title") or ""),
        tuple("video" if fetch.is_video(item) else "image" for item in items or []),
        length,
        sound,
        track is not None,
        bool(items) or bool(printed) or fetch.has_video(found),
    )


def checked(want: Kind) -> tuple[Seen | Failure, dict[str, Any]]:
    settings = settings_module.load()
    source = source_for(want.link)
    with tempfile.TemporaryDirectory() as library:
        record = Record(replace(settings, library=Path(library)), source.id)
        answers: list[dict[str, Any]] = []
        got: Seen | Failure
        try:
            with holding_the_turn(record, Recording) as job:
                answers = job.answers
                got = seen(job, fetch.info(job, source.ref, record.scratch), want.screen_download)
        except Failure as failure:
            got = failure
    recording = {"link": source.ref, "recorded": date.today().isoformat(), "yt_dlp": metadata.version("yt-dlp")}
    return got, recording | {"answers": answers}


def outcome(want: Kind, got: Seen | Failure) -> list[str]:
    if isinstance(got, Seen):
        return [f"read, not {want.fails}"] if want.fails else differences(want, got)
    return [] if got.reason == want.fails else [f"{got.reason}: {got.detail}"]


def judged(want: Kind, got: Seen | Failure) -> tuple[Outcome, list[str]]:
    """A Mac not ready, a block, or X saying a video post has no video is not unreel's fault."""
    if isinstance(got, Failure) and got.reason in NOT_READY:
        return "not_started", [f"{got.reason}: {got.detail}"]
    if isinstance(got, Failure) and got.reason == "blocked":
        return "blocked", [f"blocked: {got.detail}"]
    if isinstance(got, Failure):
        x_said = got.reason == "no_video" and any(re.search(words, got.detail) for words, _ in X.errors)
    else:
        x_said = got.source_type in ("text post", "image post")
    if site_of(want) == X and want.source_type == "video" and x_said:
        return "no_video", [X_NO_VIDEO]
    wrong = outcome(want, got)
    return ("fail" if wrong else "pass"), wrong


def write(name: str, recording: dict[str, Any]) -> None:
    if found := WHERE_FROM.search(json.dumps(recording)):
        raise SystemExit(f"links: {name}'s answer names where it was read from, `{found[0]}`: drop it, record again")
    (RECORDINGS / f"{name}.json").write_text(json.dumps(recording, ensure_ascii=False, indent=1) + "\n")


def site_of(want: Kind) -> Site:
    return site_for(urlsplit(want.link).hostname or "")


def check(names: list[str], record: bool, as_json: bool = False) -> int:
    failed = 0
    took: dict[Site, float] = defaultdict(float)
    for name in names:
        began = time.monotonic()
        got, recording = checked(KINDS[name])
        said, why = judged(KINDS[name], got)
        seconds = time.monotonic() - began
        took[site_of(KINDS[name])] += seconds
        failed += said != "pass"
        if record and said == "pass":
            write(name, recording)
        if as_json:
            seen_text = LINK.sub(r"\1", "; ".join(why))[:300] or None
            print(json.dumps({"name": name, "outcome": said, "seen": seen_text}), flush=True)
            continue
        print(f"{'ok' if said == 'pass' else said.upper()} {name} {seconds:.1f} s", flush=True)
        for line in why:
            print(f"  {line}", flush=True)
        if said == "fail" and isinstance(got, Seen):
            print(f"  seen: {got._replace(text=got.text[-80:])}", flush=True)
    if not as_json:
        for site, seconds in took.items():
            print(f"{site.hosts[0] if site.hosts else 'no site of its own'}: {seconds:.0f} s", flush=True)
    return failed


def picked(names: list[str], site: str | None) -> list[str]:
    if unknown := sorted(set(names) - set(KINDS)):
        raise SystemExit(f"links: no kind named {unknown}. The kinds: {sorted(KINDS)}")
    if site is not None and site_for(site) == NO_SITE:
        raise SystemExit(f"links: unreel names no site {site}")
    found = [name for name in names or KINDS if site is None or site_of(KINDS[name]) == site_for(site)]
    if not found:
        raise SystemExit(f"links: no kind of {site}")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(prog="links.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("check", help="read and download each kind, with no model, and check what came back")
    run.add_argument("names", nargs="*", help="the kinds to check, every kind when none is named")
    run.add_argument("--site", help="only the kinds of this site, such as x.com or twitch.tv")
    run.add_argument("--record", action="store_true", help="write the recording of each kind that passes")
    run.add_argument("--json", action="store_true", help="one JSON line per kind, and exit 0 once every kind is read")
    args = parser.parse_args()
    failed = check(picked(args.names, args.site), args.record, args.json)
    sys.exit(1 if failed and not args.json else 0)


if __name__ == "__main__":
    main()
