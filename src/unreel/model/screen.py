import base64
import json
import math
import re
import shutil
import statistics
import sys
import threading
import time
from array import array
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from itertools import groupby
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypedDict

from PIL import Image, ImageFilter, ImageStat

from .. import fetch, machine
from ..settings import Settings
from ..source import Source
from ..store import SCREEN_NOT_READ, Failure, Reason, Record, fold, parse_jsonl, write_jsonl
from . import models, pins, suspect, words
from .guard import MB, Job, Result, hebrew_off, need_files
from .limits import PDF_MAX_CHARACTERS, PDF_MAX_PAGES
from .pins import Model, ScreenRole

Ocr = Literal["apple-vision", "surya-2.5", "text-layer"]
SeenIn = Literal["marks", "metadata", "pages"]
HebrewFrom = Literal["speech", "marks", "metadata", "pages"]
VISION: Ocr = pins.VISION
SURYA: Ocr = "surya-2.5"
TEXT_LAYER: Ocr = "text-layer"
FRAME_NAME_TICKS_PER_S = 1000
NothingRead = Literal["no_picture", "video_too_large", "no_text", "ocr_failed"]
SURYA_FAILURES: frozenset[Reason] = frozenset({"ocr_error", "memory", "tool_timeout"})
RESERVE_FOR_VISION_AND_RECORD_S = 60
RESERVE_FOR_VISION_PER_FRAME_S = 1
MAX_SHARE_UNDER_SURYA_TEXT = 0.5
VISION_SURE = 1.0
MIN_WORD = 3
FEW_PICTURES = 8
# Measured on public reels and talks: a talking head whose captions and hands change stays within 0.62 of
# the first frame of its stretch, a new shot starts at 0.65.
LOOKS_DIFFERENT = 0.65
NEW_WORDS = 3
SAID_WITHIN_S = 2
NEW_PICTURE_EVERY_S = 4
A_VIDEO_FRAME_S = 0.1
KEPT_SIDE = 720
DETAIL_SIDE = 180
KEPT_QUALITY = 80
HEBREW_LETTERS = re.compile("[\u0590-\u05ff]")
THAI_LETTERS = re.compile("[\u0e00-\u0e7f]")
# Vision has no Hebrew. On macOS 26.7 it reads a Hebrew line as these look-alike capitals, or as Thai.
HEBREW_LOOKALIKES = frozenset("ACEGIKLNOTUXZ")
MARK_LETTERS = 6
MARK_LOOKALIKE_SHARE = 0.9
MARKED_PICTURES = 2
MARKED_SHARE = 0.05
# ffmpeg's readers of a post's image kinds. A reader of any other kind is code a stranger's file could aim at.
IMAGE_KINDS = "jpeg_pipe,png_pipe,webp_pipe"
IMAGE_STARTS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")
NOT_AN_IMAGE_KIND = "Format not on whitelist"
PDF_START = b"%PDF-"
ITEM = "item-"
FRAME_NAME = re.compile(rf"(?:{ITEM}(?P<item>\d+))?-?(?P<at>\d{{9,}})?")
# One Vision process's peak grows with the frames it reads: about 250 MB over a 20 minute talk, about 200 over its
# first 5 frames.
VISION_FRAMES_BESIDE = 5
Box = list[int]
FrameText = tuple[str, Ocr]
Frame = tuple[float, list[FrameText]]
Line = dict[str, Any]
Summary = dict[str, Any]
Look = Sequence[float]


class Shown(NamedTuple):
    name: str
    lines: list[str]
    look: Look
    detail: float


def every(duration: float, settings: Settings) -> int:
    return settings.screen_long_every_s if duration >= settings.screen_long_from_s else settings.screen_every_s


def _hebrew(record: Record) -> bool:
    return any(suspect.is_hebrew(chunk["lang"]) for chunk in words.load_chunks(record))


def _shown(lines: list[FrameText]) -> dict[str, FrameText]:
    shown = {fold(text): (text, ocr) for text, ocr in lines}
    shown.pop("", None)
    return shown


def _by_ocr(where: Line, texts: list[FrameText]) -> list[Line]:
    grouped: dict[Ocr, list[str]] = {}
    for text, ocr in texts:
        grouped.setdefault(ocr, []).append(text)
    return [{**where, "text": "\n".join(lines), "ocr": ocr} for ocr, lines in grouped.items()]


def changes(frames: list[Frame]) -> list[Line]:
    rows = []
    before: set[str] = set()
    for at, lines in frames:
        shown = _shown(lines)
        rows += _by_ocr({"start": at}, [seen for key, seen in shown.items() if key not in before])
        before = set(shown)
    return rows


def item_lines(items: list[tuple[int, list[FrameText]]]) -> list[Line]:
    """Each item of a post is a picture of its own, so its lines are all its text, not what the item before lacked."""
    return [row for item, lines in items for row in _by_ocr({"item": item}, list(_shown(lines).values()))]


def post_lines(read: list[tuple[str, list[FrameText]]]) -> list[Line]:
    rows = []
    for item, frames in _by_item(read):
        if is_timed(Path(frames[0][0])):
            rows += [{"item": item, **row} for row in changes([(start_of(Path(n)), lines) for n, lines in frames])]
        else:
            rows += item_lines([(item, lines) for _, lines in frames])
    return rows


def _named(frame: Path) -> re.Match[str]:
    if not (named := FRAME_NAME.fullmatch(frame.stem)):
        raise ValueError(f"{frame.name} is no name unreel gives a frame")
    return named


def start_of(frame: Path) -> float:
    if (at := _named(frame)["at"]) is None:
        raise ValueError(f"{frame.name} is an item's still, at no time")
    return int(at) / FRAME_NAME_TICKS_PER_S


def item_of(frame: Path) -> int:
    if (item := _named(frame)["item"]) is None:
        raise ValueError(f"{frame.name} is a video's frame, of no item")
    return int(item)


def is_item(frame: Path) -> bool:
    return _named(frame)["item"] is not None


def is_timed(frame: Path) -> bool:
    return _named(frame)["at"] is not None


def place(frame: Path) -> tuple[int, float]:
    return item_of(frame), start_of(frame) if is_timed(frame) else 0.0


def _by_item[T](named: list[tuple[str, T]]) -> list[tuple[int, list[tuple[str, T]]]]:
    ordered = sorted(named, key=lambda each: place(Path(each[0])))
    return [(item, list(group)) for item, group in groupby(ordered, key=lambda each: item_of(Path(each[0])))]


def _words(lines: list[str]) -> set[str]:
    return {word for line in lines for word in fold(line).split() if len(word) >= MIN_WORD}


def _said_near(said: list[Line], at: float) -> set[str]:
    near = [line["text"] for line in said if line["start"] - SAID_WITHIN_S <= at <= line["end"] + SAID_WITHIN_S]
    return _words(near)


def _new_words(first: Shown, now: Shown, said: list[Line]) -> bool:
    new = _words(now.lines) - _words(first.lines) - _said_near(said, start_of(Path(now.name)))
    return len(new) >= NEW_WORDS


def _something_new(first: Shown, now: Shown, said: list[Line]) -> bool:
    return math.dist(first.look, now.look) > LOOKS_DIFFERENT or _new_words(first, now, said)


def pictures(shown: list[Shown], said: list[Line]) -> list[int]:
    starts = [0]
    for i, now in enumerate(shown[1:], start=1):
        first = shown[starts[-1]]
        apart = start_of(Path(now.name)) - start_of(Path(first.name))
        if apart >= NEW_PICTURE_EVERY_S - A_VIDEO_FRAME_S and _something_new(first, now, said):
            starts.append(i)
    picked = [
        _fullest(shown[start:end], shown[end] if end < len(shown) else None, said) + start
        for start, end in zip(starts, [*starts[1:], len(shown)], strict=True)
    ]
    last = len(shown) - 1
    if picked[-1] != last and _new_words(shown[starts[-1]], shown[last], said):
        picked.append(last)
    return picked


def _fullest(stretch: list[Shown], then: Shown | None, said: list[Line]) -> int:
    shows = [i for i, now in enumerate(stretch) if _still_shows(stretch[0], now, then, said)]
    most = max(len(_words(stretch[i].lines)) for i in shows)
    fullest = [i for i in shows if len(_words(stretch[i].lines)) == most]
    sharp = statistics.median(stretch[i].detail for i in fullest)
    return max(i for i in fullest if stretch[i].detail >= sharp)


def _still_shows(first: Shown, now: Shown, then: Shown | None, said: list[Line]) -> bool:
    builds_on = math.dist(first.look, now.look) <= LOOKS_DIFFERENT and _words(first.lines).issubset(_words(now.lines))
    shown_again = then is not None and not _something_new(now, then, said)
    return (builds_on and not shown_again) or not _something_new(first, now, said)


def _topped_up(count: int, picked: list[int]) -> list[int]:
    kept = set(picked)
    while len(kept) < min(FEW_PICTURES, count):
        kept.add(max(range(count), key=lambda i: min(abs(i - k) for k in kept)))
    return sorted(kept)


def evenly(count: int, wanted: int) -> list[int]:
    return [i * count // wanted for i in range(wanted)]


def _said(record: Record) -> list[Line]:
    return [line for chunk in words.load_chunks(record) for line in chunk["lines"]]


def _said_by_item(record: Record) -> dict[int, list[Line]]:
    said: dict[int, list[Line]] = {}
    for line in _said(record):
        said.setdefault(line["item"], []).append(line)
    return said


def _said_once_words_end(job: Job, words_ended: threading.Event | None) -> list[Line]:
    if words_ended is not None:
        words_ended.wait()
        job.check()
    return _said(job.record)


def _every_item(shown: list[Shown]) -> list[str]:
    return sorted((frame.name for frame in shown), key=lambda name: item_of(Path(name)))


def _picked(videos: list[tuple[list[Shown], list[Line]]]) -> list[str]:
    ordered: list[Shown] = []
    picked: list[int] = []
    for shown, said in videos:
        picked += [len(ordered) + i for i in pictures(shown, said)]
        ordered += shown
    return [ordered[i].name for i in _topped_up(len(ordered), picked)]


def _post_pictures(shown: list[Shown], said: dict[int, list[Line]]) -> list[str]:
    items = _by_item([(frame.name, frame) for frame in shown])
    return _picked([([frame for _, frame in named], said.get(item, [])) for item, named in items])


def _keep(job: Job, frames: Path, picked: list[str]) -> int:
    if not job.settings.keep_pictures:
        return 0
    staged, cap = job.record.staged_pictures, job.settings.pictures_cap
    staged.mkdir()
    if len(picked) > cap:
        picked = [picked[i] for i in evenly(len(picked), cap)]
    for name in picked:
        with Image.open(frames / name) as opened:
            opened.thumbnail((KEPT_SIDE, KEPT_SIDE))
            opened.save(staged / name, quality=KEPT_QUALITY)
    return len(picked)


def _summary(
    reason: NothingRead | None,
    used: list[Ocr],
    every_s: int | None = None,
    frames: int = 0,
    kept: int = 0,
    *,
    saved: int = 0,
) -> Summary:
    return {
        "ocr": "+".join(used),
        "every_s": every_s,
        "frames_sampled": frames,
        "frames_kept": kept,
        "pictures_saved": saved,
        "text_found": kept > 0,
        "reason": reason,
    }


class NotRead(Exception):
    def __init__(
        self, failure: Failure, summary: Summary, gap: str | None = None, rows: list[Line] | None = None
    ) -> None:
        super().__init__(str(failure))
        self.failure, self.summary, self.gap, self.rows = failure, summary, gap, rows or []


def download_format(max_side: int) -> list[str]:
    """yt-dlp's `res` is the shorter side, so reels count too."""
    return ["-f", "bv*", "-S", f"res:{max_side}"]


def _shrunk(side: int) -> str:
    return f"scale='if(gt(iw,ih),-2,min({side},iw))':'if(gt(iw,ih),min({side},ih),-2)'"


def _sample(job: Job, video: Path, frames: Path, every_s: int) -> int:
    shutil.rmtree(frames, ignore_errors=True)
    frames.mkdir()
    picked = f"select='gte(t,selected_n*{every_s})',settb=1/{FRAME_NAME_TICKS_PER_S}"
    cut = job.run(
        [
            job.settings.ffmpeg,
            "-v",
            "error",
            "-nostdin",
            *words.ONLY_KINDS,
            "-i",
            video,
            "-an",
            "-vf",
            f"{picked},{_shrunk(job.settings.screen_max_side)}",
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            "filter",
            "-frame_pts",
            "1",
            "-q:v",
            "2",
            frames / "%09d.jpg",
        ],
        frames.with_name("sample"),
    )
    count = len(list(frames.glob("*.jpg")))
    if cut.code != 0 or count == 0:
        raise Failure("unreadable_media", cut.err.strip()[-300:] or f"ffmpeg wrote no frames from {video.name}")
    return count


PrintedKind = Literal["image", "pdf"]


class Printed(NamedTuple):
    """A source whose text is on it, not said."""

    file: Path
    kind: PrintedKind


def printed(file: Path) -> Printed | None:
    """A JPEG, PNG, WebP or PDF by its first bytes: a link's name, a server's word and a file's name can be wrong."""
    with file.open("rb") as opened:
        head = opened.read(12)
    if head.startswith(PDF_START):
        return Printed(file, "pdf")
    if head.startswith(IMAGE_STARTS) or (head[:4], head[8:]) == (b"RIFF", b"WEBP"):
        return Printed(file, "image")
    return None


def direct_printed(job: Job, found: dict[str, Any]) -> Printed | None:
    """What a direct link holds, downloaded to tell. A link the server named audio or video has formats."""
    if not found.get("direct") or found.get("formats"):
        return None
    # The words' own download, so a link that is not printed is not downloaded again for them.
    return printed(fetch.media(job, job.record.scratch, words.download_format(fetch.page_site(found))))


def _item_frames(job: Job, images: list[tuple[int, Path]], frames: Path) -> None:
    shutil.rmtree(frames, ignore_errors=True)
    frames.mkdir()
    for n, downloaded in images:
        # With no extension, ffmpeg tells an image's kind by its bytes alone. By a name such as .jpg its image2
        # reader would take the file, a reader of patterns and folders that IMAGE_KINDS leaves out.
        image = downloaded.rename(downloaded.with_suffix(""))
        frame = frames / f"{ITEM}{n}.jpg"
        cut = job.run(
            [
                job.settings.ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-format_whitelist",
                IMAGE_KINDS,
                "-i",
                image,
                "-frames:v",
                "1",
                "-vf",
                _shrunk(job.settings.screen_max_side),
                "-q:v",
                "2",
                frame,
            ],
            frames.with_name("convert"),
        )
        # An animated PNG or WebP starts as a still one does, and ffmpeg names it no other way.
        if NOT_AN_IMAGE_KIND in cut.err:
            raise Failure("unsupported", f"item {n} is no still JPEG, PNG or WebP, such as an animated image")
        if cut.code != 0 or not frame.exists():
            raise Failure("unreadable_media", cut.err.strip()[-300:] or f"ffmpeg wrote no frame from {image.name}")


def _rows(job: Job, cmd: list[str | Path], log: Path, count: int) -> tuple[dict[str, Any], Result]:
    return _parsed(job.run(cmd, log), count)


def _parsed(read: Result, count: int) -> tuple[dict[str, Any], Result]:
    if read.code != 0:
        raise Failure("ocr_error", read.err.strip()[-300:])
    rows = parse_jsonl(read.out)
    if len(rows) != count:
        raise Failure("ocr_error", f"read {len(rows)} of {count} frames")
    return {row["file"]: row for row in rows}, read


class VisionLine(TypedDict):
    text: str
    box: Box
    confidence: float


class SuryaBlock(TypedDict):
    box: Box
    lines: list[str]


def _vision(
    job: Job, frames: Path, count: int, words_ended: threading.Event | None, *, looks: bool
) -> tuple[dict[str, Any], int]:
    tool: list[str | Path] = [job.settings.ocr_tool, "--text", *(["--looks"] if looks else [])]
    if words_ended is None:
        rows, read = _rows(job, [*tool, frames], frames.with_name("ocr"), count)
        return rows, read.peak_footprint
    left = sorted(frame.name for frame in frames.glob("*.jpg"))
    rows, peak = {}, 0
    while left:
        size = len(left) if words_ended.is_set() else VISION_FRAMES_BESIDE
        some, left = left[:size], left[size:]
        batch = _linked(frames, some, "batch")
        read_rows, read = _rows(job, [*tool, batch], frames.with_name("ocr"), len(some))
        rows |= read_rows
        peak = max(peak, read.peak_footprint)
    return rows, peak


def _looks(job: Job, frames: Path, count: int) -> tuple[dict[str, Any], int]:
    rows, read = _rows(job, [job.settings.ocr_tool, "--looks", frames], frames.with_name("looks"), count)
    return {name: {"lines": [], **row} for name, row in rows.items()}, read.peak_footprint


def _linked(frames: Path, names: list[str], folder: str) -> Path:
    linked = frames.with_name(folder)
    shutil.rmtree(linked, ignore_errors=True)
    linked.mkdir()
    for name in names:
        (linked / name).hardlink_to(frames / name)
    return linked


def is_mark(line: VisionLine) -> bool:
    if line["confidence"] == VISION_SURE:
        return False
    letters = [c for c in line["text"] if c.isalpha()]
    lookalikes = sum(c in HEBREW_LOOKALIKES for c in letters)
    return bool(THAI_LETTERS.search(line["text"])) or (
        len(letters) >= MARK_LETTERS and lookalikes >= MARK_LOOKALIKE_SHARE * len(letters)
    )


def count_marked(seen: list[list[VisionLine]]) -> int:
    return sum(any(is_mark(line) for line in lines) for lines in seen)


def hebrew_seen(seen: list[list[VisionLine]], metadata_text: str, pages_text: str = "") -> SeenIn | None:
    if HEBREW_LETTERS.search(metadata_text):
        return "metadata"
    if HEBREW_LETTERS.search(pages_text):
        return "pages"
    marked = count_marked(seen)
    if marked and marked >= min(MARKED_PICTURES, len(seen)) and marked >= MARKED_SHARE * len(seen):
        return "marks"
    return None


def upscaled_2x(job: Job, frames: Path) -> Path:
    bigger = frames.with_name("frames2x")
    shutil.rmtree(bigger, ignore_errors=True)
    bigger.mkdir()
    # ffmpeg scales every picture of one run to the size of its first, so each size gets its own run.
    by_size: dict[tuple[int, int], list[str]] = {}
    for frame in sorted(frames.glob("*.jpg")):
        with Image.open(frame) as opened:
            by_size.setdefault(opened.size, []).append(frame.name)
    for names in by_size.values():
        cut = job.run(
            [
                job.settings.ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-pattern_type",
                "glob",
                "-i",
                _linked(frames, names, "one-size") / "*.jpg",
                "-vf",
                "scale=iw*2:ih*2:flags=lanczos",
                "-q:v",
                "2",
                bigger / "upscaled-%09d.jpg",
            ],
            frames.with_name("upscale"),
        )
        made = sorted(bigger.glob("upscaled-*.jpg"))
        if cut.code != 0 or len(made) != len(names):
            raise Failure("unreadable_media", cut.err.strip()[-300:] or f"ffmpeg upscaled {len(made)} of {len(names)}")
        for frame, name in zip(made, names, strict=True):
            frame.rename(bigger / name)
    return bigger


def surya_blocks(
    job: Job, frames: Path, count: int, all_frames: int, role: ScreenRole, model: Model
) -> tuple[dict[str, Any], int]:
    s = job.settings
    assert model.mmproj is not None
    cmd: list[str | Path] = [sys.executable, "-P", "-m", "unreel.model.surya_child", "--server", s.llama_server]
    cmd += ["--model", model.file, "--mmproj", model.mmproj.file, "--frames", frames]
    cmd += [
        "--server-log",
        frames.with_name("llama-server.log"),
        "--startup-limit",
        str(s.screen_model_startup_limit_s),
    ]
    cmd += ["--frames-at-once", str(s.screen_model_frames_at_once)]
    planned = s.screen_model_startup_limit_s + s.screen_model_frame_limit_s * count
    limit_s = max(0.0, min(planned, _time_left_for_surya(job, all_frames)))
    read = job.run(cmd, frames.with_name("surya"), s.screen_model_memory_limit_mb, limit_s)
    if read.code == models.NOT_SURYA_ANSWER:
        raise Failure(
            "not_set_up",
            f"{pins.setting(role)} {model.name} answered not in Surya's block format, so it is no Surya model: "
            f"`{machine.command()} setup {pins.flag(role)} default` goes back to the default. "
            + read.err.strip()[-200:],
        )
    blocks, _ = _parsed(read, count)
    return blocks, read.peak_footprint


def _has_hebrew(blocks: dict[str, Any]) -> bool:
    return any(
        HEBREW_LETTERS.search(text) for row in blocks.values() for block in row["blocks"] for text in block["lines"]
    )


def _marked_blocks(
    job: Job, frames: Path, names: list[str], marked: list[str], model: Model
) -> tuple[dict[str, Any] | None, int]:
    blocks, peak = surya_blocks(job, _linked(frames, marked, "marked"), len(marked), len(names), "hebrew_screen", model)
    found = _has_hebrew(blocks)
    job.record.events.emit("marks_read", frames=len(marked), hebrew=found)
    if not found:
        return None, peak
    if rest := sorted(set(names) - set(marked)):
        unmarked = _linked(frames, rest, "unmarked")
        more, more_peak = surya_blocks(job, unmarked, len(rest), len(names), "hebrew_screen", model)
        blocks, peak = blocks | more, max(peak, more_peak)
    return blocks, peak


def _time_left_for_surya(job: Job, count: int) -> float:
    return job.deadline - time.monotonic() - RESERVE_FOR_VISION_AND_RECORD_S - RESERVE_FOR_VISION_PER_FRAME_S * count


def _share_under(box: Box, blocks: list[Box]) -> float:
    area = max(1, (box[2] - box[0]) * (box[3] - box[1]))
    return max(
        (
            max(0, min(box[2], b[2]) - max(box[0], b[0])) * max(0, min(box[3], b[3]) - max(box[1], b[1])) / area
            for b in blocks
        ),
        default=0.0,
    )


def merge(seen: list[VisionLine], blocks: list[SuryaBlock]) -> list[FrameText]:
    read = [block["box"] for block in blocks if block["lines"]]
    kept = [
        line["text"]
        for line in seen
        if line["confidence"] == VISION_SURE and _share_under(line["box"], read) <= MAX_SHARE_UNDER_SURYA_TEXT
    ]
    return [(text, SURYA) for block in blocks for text in block["lines"]] + [(text, VISION) for text in kept]


class OcrRead(NamedTuple):
    read: list[tuple[str, list[FrameText]]]
    shown: list[Shown]
    peak_mb: int
    used: list[Ocr]
    failed: Failure | None
    gaps: list[str]
    role: ScreenRole
    model: str | None


class ScreenRead(NamedTuple):
    rows: list[Line]
    summary: Summary
    gaps: list[str]


def _look(row: dict[str, Any]) -> Look:
    return array("f", base64.b64decode(row["look"]))


def _detail(frame: Path) -> float:
    with Image.open(frame) as opened:
        small = opened.convert("L")
    small.thumbnail((DETAIL_SIDE, DETAIL_SIDE))
    return float(ImageStat.Stat(small.filter(ImageFilter.FIND_EDGES)).mean[0])


def _vision_read(seen: dict[str, Any], frames: Path) -> tuple[list[tuple[str, list[FrameText]]], list[Shown]]:
    names = sorted(seen)
    lines = [(name, [(line["text"], VISION) for line in seen[name]["lines"]]) for name in names]
    sure = [
        Shown(
            name,
            [line["text"] for line in seen[name]["lines"] if line["confidence"] == VISION_SURE],
            _look(seen[name]),
            _detail(frames / name),
        )
        for name in names
    ]
    return lines, sure


def _merged_read(
    sampled: dict[str, Any], upscaled: dict[str, Any], blocks: dict[str, Any], frames: Path
) -> tuple[list[tuple[str, list[FrameText]]], list[Shown]]:
    lines = [(name, merge(upscaled[name]["lines"], blocks[name]["blocks"])) for name in sorted(sampled)]
    shown = [
        Shown(name, [text for text, _ in found], _look(sampled[name]), _detail(frames / name)) for name, found in lines
    ]
    return lines, shown


def _ocrs(surya: bool) -> list[Ocr]:
    return [SURYA, VISION] if surya else [VISION]


def _hebrew_off_gap(seen_in: SeenIn) -> str:
    why = {
        "marks": "Vision left the marks of unread Hebrew",
        "metadata": "the metadata has Hebrew letters",
        "pages": "the pages' own text has Hebrew letters",
    }[seen_in]
    return (
        f"{SCREEN_NOT_READ} in Hebrew, {why} and Hebrew is off: "
        f"run `{machine.command()} setup --with-hebrew`, then --reread-screen"
    )


def _written(rows: list[Line], kept: int, saved: int, ocr: OcrRead, every_s: int | None, count: int) -> ScreenRead:
    rows = [{**row, "model": ocr.model} if row["ocr"] == SURYA else row for row in rows]
    if ocr.failed:
        named = f"{SURYA} {ocr.failed.reason}: {ocr.failed.detail}"
        summary = {**_summary("ocr_failed", ocr.used, every_s, count, kept, saved=saved), "failed": named}
        what = "the Hebrew OCR" if ocr.role == "hebrew_screen" else f"screen_model {ocr.model}"
        raise NotRead(ocr.failed, summary, f"{SCREEN_NOT_READ}, {what} failed: {named}", rows)
    summary = _summary(None if rows else "no_text", ocr.used, every_s, count, kept, saved=saved)
    return ScreenRead(rows, {**summary, "peak_footprint_mb": ocr.peak_mb}, ocr.gaps)


def _read(
    job: Job, video: Path, hebrew_speech: bool, metadata_text: str, words_ended: threading.Event | None
) -> ScreenRead:
    record, s = job.record, job.settings
    probed = words.probe(job, video, record.scratch)
    if not probed.has_video:
        failure = Failure("no_video", f"{video.name} has no video stream")
        raise NotRead(failure, _summary("no_picture", _ocrs(hebrew_speech)))
    need_files(s.ocr_tool)
    job.wait_for_headroom()
    every_s = every(probed.duration, s)
    frames = record.scratch / "frames"
    count = _sample(job, video, frames, every_s)
    if words_ended is None:
        record.update(progress=f"reading {count} frames")
    record.events.emit("frames", sampled=count, every_s=every_s, video_s=round(probed.duration, 2))
    ocr = _ocr(job, frames, count, hebrew_speech, metadata_text, words_ended)
    said = _said_once_words_end(job, words_ended)
    saved = _keep(job, frames, _picked([(ocr.shown, said)]))
    rows = changes([(start_of(Path(name)), lines) for name, lines in ocr.read])
    return _written(rows, len({row["start"] for row in rows}), saved, ocr, every_s, count)


def _played_frames(job: Job, item: int, frames: Path) -> None:
    record, s = job.record, job.settings
    video = fetch.video(job, record.scratch, download_format(s.screen_max_side), item)
    record.events.emit("video_saved", item=item, file=video.name, bytes=video.stat().st_size)
    sampled = frames.with_name(f"{ITEM}{item}")
    _sample(job, video, sampled, every(words.probe(job, video, record.scratch).duration, s))
    for frame in sampled.glob("*.jpg"):
        frame.rename(frames / f"{ITEM}{item}-{frame.name}")


def _read_post(job: Job, items: list[dict[str, Any]], hebrew_speech: bool, metadata_text: str) -> ScreenRead:
    need_files(job.settings.ocr_tool)
    job.wait_for_headroom()
    images = fetch.images(job, job.record.scratch, len(items))
    offered = [max((t.get("width") or 0 for t in item.get("thumbnails") or []), default=0) for item in items]
    played = fetch.played(items)
    stills = [(n, image) for n, image in enumerate(images, start=1) if n not in played]
    return _read_items(job, stills, played, hebrew_speech, metadata_text, offered)


def _read_image(job: Job, image: Path, hebrew_speech: bool, metadata_text: str) -> ScreenRead:
    need_files(job.settings.ocr_tool)
    job.wait_for_headroom()
    # Reading an item renames it, and a file is where its owner keeps it.
    copy = job.record.scratch / "image"
    shutil.copyfile(image, copy)
    return _read_items(job, [(1, copy)], [], hebrew_speech, metadata_text, None)


def _read_pdf(job: Job, pdf: Path, hebrew_speech: bool, metadata_text: str) -> ScreenRead:
    """A page's own text first: only a page with none, as a scanned one, is rendered for the OCR and kept."""
    record, s = job.record, job.settings
    job.wait_for_headroom()
    frames = record.scratch / "frames"
    shutil.rmtree(frames, ignore_errors=True)
    frames.mkdir()
    cmd: list[str | Path] = [
        sys.executable,
        "-P",
        "-m",
        "unreel.model.pdf",
        pdf,
        frames / ITEM,
        str(s.screen_max_side),
        str(PDF_MAX_PAGES),
        str(PDF_MAX_CHARACTERS),
    ]
    read = job.run(cmd, frames.with_name("pdf"))
    if read.code != 0:
        raise Failure("unreadable_media", read.err.strip()[-300:])
    found = json.loads(read.out)
    if (count := found["pages"]) > PDF_MAX_PAGES:
        raise Failure("too_large", f"the PDF has {count} pages, over the {PDF_MAX_PAGES} unreel reads")
    if found["characters"] > PDF_MAX_CHARACTERS:
        raise Failure("too_large", f"the PDF's text is over the {PDF_MAX_CHARACTERS:,} characters unreel reads")
    own = [(n, [(line, TEXT_LAYER) for line in lines]) for n, lines in enumerate(found["lines"], start=1) if lines]
    scanned = count - len(own)
    record.update(progress=f"reading {count} pages, {scanned} by the OCR")
    record.events.emit("frames", sampled=count, every_s=None, scanned=scanned)
    if scanned:
        need_files(s.ocr_tool)
        # Hebrew in the pages' own text has the OCR read the scanned pages as Hebrew too.
        pages_text = " ".join(text for _, lines in own for text, _ in lines)
        ocr = _ocr(job, frames, scanned, hebrew_speech, metadata_text, None, pages_text)
        saved = _keep(job, frames, _every_item(ocr.shown))
    else:
        ocr, saved = OcrRead([], [], 0, [], None, [], "screen", None), 0
    rows = item_lines(sorted([*own, *((item_of(Path(name)), lines) for name, lines in ocr.read)]))
    used: list[Ocr] = [*([TEXT_LAYER] if own else []), *ocr.used]
    peak_mb = max(ocr.peak_mb, read.peak_footprint // MB)
    peaked = ocr._replace(used=used, peak_mb=peak_mb)
    return _written(rows, len({row["item"] for row in rows}), saved, peaked, None, count)


def _read_items(
    job: Job,
    stills: list[tuple[int, Path]],
    played: list[int],
    hebrew_speech: bool,
    metadata_text: str,
    largest_offered_px: list[int] | None,
) -> ScreenRead:
    record = job.record
    frames = record.scratch / "frames"
    _item_frames(job, stills, frames)
    for item in played:
        _played_frames(job, item, frames)
    count = len(list(frames.glob("*.jpg")))
    record.update(progress=f"reading {len(stills) + len(played)} items")
    record.events.emit("frames", sampled=count, every_s=None, largest_offered_px=largest_offered_px)
    ocr = _ocr(job, frames, count, hebrew_speech, metadata_text, None)
    saved = _keep(job, frames, _post_pictures(ocr.shown, _said_by_item(record)))
    rows = post_lines(ocr.read)
    return _written(rows, len({(row["item"], row.get("start")) for row in rows}), saved, ocr, None, count)


def _ocr(
    job: Job,
    frames: Path,
    count: int,
    hebrew_speech: bool,
    metadata_text: str,
    words_ended: threading.Event | None,
    pages_text: str = "",
) -> OcrRead:
    record, s = job.record, job.settings
    hebrew: HebrewFrom | None
    gaps: list[str] = []
    if hebrew_speech:
        seen, peak = _looks(job, frames, count)
        hebrew = "speech"
    else:
        seen, peak = _vision(job, frames, count, words_ended, looks=True)
        hebrew = hebrew_seen([seen[name]["lines"] for name in sorted(seen)], metadata_text, pages_text)
        if hebrew and not s.with_hebrew and s.screen_model == VISION:
            gaps.append(_hebrew_off_gap(hebrew))
    role: ScreenRole = "hebrew_screen" if hebrew is not None and s.with_hebrew else "screen"
    reader = models.model(s, role)
    used = _ocrs(not isinstance(reader, str))
    names = sorted(seen)
    marked = [name for name in names if any(is_mark(line) for line in seen[name]["lines"])]
    record.events.emit(
        "ocr_picked", ocr="+".join(used), hebrew_from=hebrew, marked=None if hebrew_speech else len(marked)
    )

    def vision_only(peak_mb: int, ocrs: list[Ocr], failed: Failure | None = None) -> OcrRead:
        named = None if isinstance(reader, str) else reader.name
        return OcrRead(*_vision_read(seen, frames), peak_mb, ocrs, failed, gaps, role, named)

    if isinstance(reader, str):
        return vision_only(peak // MB, used)
    need_files(s.llama_server)
    models.verified(job, role, reader)
    if words_ended is not None:
        words_ended.wait()
        job.check()
    try:
        if role == "hebrew_screen" and hebrew == "marks":
            blocks, surya_peak = _marked_blocks(job, frames, names, marked, reader)
            if blocks is None and not isinstance(english := models.model(s, "screen"), str):
                role, reader = "screen", models.verified(job, "screen", english)
                blocks, english_peak = surya_blocks(job, frames, count, count, role, reader)
                surya_peak = max(surya_peak, english_peak)
        else:
            blocks, surya_peak = surya_blocks(job, frames, count, count, role, reader)
    except Failure as failure:
        if failure.reason not in SURYA_FAILURES:
            raise
        return vision_only(peak // MB, used, failure)
    if blocks is None:
        return vision_only(max(peak, surya_peak) // MB, [VISION])
    upscaled, vision_peak = _vision(job, upscaled_2x(job, frames), count, None, looks=False)
    read, shown = _merged_read(seen, upscaled, blocks, frames)
    peak_mb = max(peak, surya_peak, vision_peak) // MB
    return OcrRead(read, shown, peak_mb, used, None, gaps, role, reader.name)


READ_PRINTED: dict[PrintedKind, Callable[[Job, Path, bool, str], ScreenRead]] = {"image": _read_image, "pdf": _read_pdf}


def _read_source(
    job: Job,
    source: Source,
    found: dict[str, Any],
    hebrew_speech: bool,
    metadata_text: str,
    words_ended: threading.Event | None,
    *,
    printed: Printed | None,
) -> ScreenRead:
    shutil.rmtree(job.record.staged_pictures, ignore_errors=True)
    if printed:
        return READ_PRINTED[printed.kind](job, printed.file, hebrew_speech, metadata_text)
    if source.kind == "file":
        return _read(job, Path(source.ref), hebrew_speech, metadata_text, words_ended)
    if items := fetch.post_items(found):
        return _read_post(job, items, hebrew_speech, metadata_text)
    used = _ocrs(hebrew_speech)
    if not fetch.has_video(found):
        raise NotRead(Failure("no_video", "the link has no video format"), _summary("no_picture", used))
    try:
        video = fetch.video(job, job.record.scratch, download_format(job.settings.screen_max_side))
    except Failure as failure:
        if failure.reason == "too_large":
            gap = f"{SCREEN_NOT_READ}, the video is over {job.settings.max_download}"
            raise NotRead(failure, _summary("video_too_large", used), gap) from failure
        raise
    job.record.events.emit("video_saved", file=video.name, bytes=video.stat().st_size)
    return _read(job, video, hebrew_speech, metadata_text, words_ended)


class Beside:
    def __init__(self, job: Job, source: Source, found: dict[str, Any], metadata_text: str) -> None:
        self.job, self.source, self.found, self.metadata_text = job, source, found, metadata_text
        self._words_ended = threading.Event()
        self._called_off = threading.Event()
        self._pool: ThreadPoolExecutor | None = None
        self._read: Future[ScreenRead] | None = None

    def language_known(self, lang: str) -> None:
        if self._pool is None and lang == "en":
            self.job.record.events.emit("screen_beside")
            self._pool = ThreadPoolExecutor(1, thread_name_prefix="screen")
            beside = self.job.beside(self._called_off, "screen")
            args = (beside, self.source, self.found, False, self.metadata_text, self._words_ended)
            # Only words start this read, and a printed source has none.
            self._read = self._pool.submit(_read_source, *args, printed=None)

    def take(self, hebrew: bool) -> ScreenRead | None:
        if self._read is None:
            return None
        if hebrew:
            self.call_off()
            self.job.record.events.emit("screen_beside_dropped", because="a chunk is Hebrew")
            return None
        self._words_ended.set()
        return self._read.result()

    def call_off(self) -> None:
        self._called_off.set()
        self._words_ended.set()
        if self._pool is not None:
            self._pool.shutdown()


def stage(
    job: Job,
    source: Source,
    found: dict[str, Any],
    metadata_text: str,
    beside: Beside | None = None,
    *,
    printed: Printed | None,
) -> Summary:
    record = job.record
    status = record.status()
    assert status is not None
    saved: Summary | None = status.get("screen")
    if saved:
        record.events.emit("screen_skipped")
        return saved
    hebrew_speech = _hebrew(record)
    if hebrew_speech and not job.settings.with_hebrew:
        raise hebrew_off()
    try:
        rows, read, gaps = (beside and beside.take(hebrew_speech)) or _read_source(
            job, source, found, hebrew_speech, metadata_text, None, printed=printed
        )
    except NotRead as unread:
        if status.get("reread"):
            raise unread.failure from None
        rows, read, gaps = unread.rows, unread.summary, [unread.gap] if unread.gap else []
    for gap in gaps:
        record.add_gap(gap)
    write_jsonl(record.screen_file, rows)
    shutil.rmtree(record.pictures, ignore_errors=True)
    if record.staged_pictures.exists():
        record.staged_pictures.rename(record.pictures)
    record.events.emit("screen", **read)
    record.update(screen=read)
    return read
