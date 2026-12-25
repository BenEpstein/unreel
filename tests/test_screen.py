import argparse
import base64
import dataclasses
import hashlib
import io
import itertools
import json
import os
import socket
import subprocess
import sys
import threading
import time
from array import array
from pathlib import Path

import pytest
import tool
from PIL import Image, ImageFilter, ImageStat
from program import program

from unreel import fetch, machine
from unreel import settings as settings_module
from unreel.cli import request
from unreel.job import _pipeline, work
from unreel.machine import command
from unreel.model import limits, models, pdf, pins, screen, surya_child, words
from unreel.model.guard import MB, Job, Result, _start_time
from unreel.model.pins import SURYA, SURYA_MMPROJ
from unreel.settings import Settings
from unreel.source import Source
from unreel.store import Failure, Record, admit, read_json

REAL_RUN = Job.run


def texts(frames):
    tagged = [(at, [(line, screen.VISION) for line in lines]) for at, lines in frames]
    return [(row["start"], row["text"]) for row in screen.changes(tagged)]


@pytest.mark.parametrize(
    "name, item, start", [("000004000.jpg", None, 4.0), ("item-3.jpg", 3, None), ("item-12-000002000.jpg", 12, 2.0)]
)
def test_a_frames_name_gives_its_item_and_its_time_and_refuses_what_it_lacks(name, item, start):
    frame = Path(name)
    for asked, named in ((screen.item_of, item), (screen.start_of, start)):
        if named is None:
            with pytest.raises(ValueError):
                asked(frame)
        else:
            assert asked(frame) == named
    assert (screen.is_item(frame), screen.is_timed(frame)) == (item is not None, start is not None)


def test_a_name_unreel_gives_no_frame_is_refused():
    with pytest.raises(ValueError, match="no name unreel gives a frame"):
        screen.is_item(Path("cover.jpg"))


def test_a_posts_lines_are_all_of_a_stills_text_and_what_each_frame_of_a_video_adds_in_item_and_time_order():
    read = [
        ("item-2-000004000.jpg", [("first", screen.VISION), ("later", screen.VISION)]),
        ("item-10.jpg", [("tenth", screen.VISION)]),
        ("item-2-000000000.jpg", [("first", screen.VISION)]),
        ("item-1.jpg", [("cover", screen.VISION)]),
    ]
    assert [(row["item"], row.get("start"), row["text"]) for row in screen.post_lines(read)] == [
        (1, None, "cover"),
        (2, 0.0, "first"),
        (2, 4.0, "later"),
        (10, None, "tenth"),
    ]


@pytest.mark.parametrize("duration, seconds", [(119.0, 3), (120.0, 8)])
def test_the_frame_spacing_and_where_a_clip_counts_as_long_follow_the_settings(duration, seconds):
    changed = Settings(screen_every_s=3, screen_long_every_s=8, screen_long_from_s=120)
    assert screen.every(duration, changed) == seconds


TWEET = [f"line {i} of a long tweet" for i in range(10)]


@pytest.mark.parametrize(
    "frames, kept",
    [
        pytest.param(
            [(0.0, [*TWEET, "first"]), (2.0, [*TWEET, "second"]), (4.0, [*TWEET, "third"])],
            [(0.0, "\n".join([*TWEET, "first"])), (2.0, "second"), (4.0, "third")],
            id="a_small_caption_under_a_large_static_text_is_never_lost",
        ),
        pytest.param(
            [(0.0, ["sum(a, b=1):"]), (5.0, ["Sum (a,b = 1)"])],
            [(0.0, "sum(a, b=1):")],
            id="case_spacing_and_punctuation_are_not_a_change",
        ),
        pytest.param(
            [(0.0, ["menu", "price 45", "menu"])],
            [(0.0, "menu\nprice 45")],
            id="a_line_shown_twice_on_one_frame_is_kept_once",
        ),
        pytest.param(
            [(0.0, ["menu"]), (2.0, []), (4.0, ["menu"])],
            [(0.0, "menu"), (4.0, "menu")],
            id="text_that_leaves_and_comes_back_is_kept_again",
        ),
        pytest.param(
            [(0.0, ["/", "•"]), (2.0, ["***", "price 45"])],
            [(2.0, "price 45")],
            id="lines_without_a_letter_or_digit_are_dropped",
        ),
    ],
)
def test_a_change_on_screen_is_kept_once(frames, kept):
    assert texts(frames) == kept


@pytest.fixture
def job(tmp_path):
    record = Record(Settings(library=tmp_path / "library", tools=tmp_path / "tools", with_hebrew=True), "abc")
    record.scratch.mkdir(parents=True)
    record.chunks.mkdir(parents=True)
    record.update(state="running", attempts=1, lang=None, gaps=[])
    return Job(record, time.monotonic() + 60, -1)


def events(record, name):
    rows = [json.loads(line) for line in record.events.record_file.read_text().splitlines()]
    return [row for row in rows if row["event"] == name]


def seen(text, box=(0, 0, 1000, 100), confidence=1.0):
    return {"text": text, "box": list(box), "confidence": confidence}


CAPTION: screen.SuryaBlock = {"box": [100, 700, 900, 800], "lines": ["שלום לכולם"]}
PICTURE: screen.SuryaBlock = {"box": [0, 0, 1000, 600], "lines": []}


@pytest.mark.parametrize(
    "vision_lines, surya_blocks",
    [
        pytest.param(
            [
                seen("WIZI7 IJIJ", box=(150, 710, 850, 790)),
                seen("Opening hours", box=(100, 100, 500, 150)),
                seen("40 kg", box=(600, 400, 700, 430), confidence=0.5),
            ],
            [CAPTION, PICTURE],
            id="on_a_hebrew_record_vision_drops_unsure_lines_and_lines_under_surya_text",
        ),
        pytest.param(
            [seen("Opening hours", box=(100, 675, 300, 725)), seen("WIZI7", box=(100, 676, 300, 726))],
            [CAPTION],
            id="a_vision_line_half_under_surya_text_is_kept_and_one_just_over_half_is_dropped",
        ),
    ],
)
def test_vision_lines_under_surya_text_or_unsure_are_dropped(vision_lines, surya_blocks):
    assert screen.merge(vision_lines, surya_blocks) == [
        ("שלום לכולם", "surya-2.5"),
        ("Opening hours", "apple-vision"),
    ]


def test_upscaled_frames_keep_their_names_even_as_ffmpeg_numbers_and_each_its_own_shape(job, monkeypatch):
    frames = job.record.scratch / "frames"
    frames.mkdir()
    sizes = {"000000002.jpg": (40, 20), "000002002.jpg": (20, 60), "000004002.jpg": (40, 20)}
    for n, (name, size) in enumerate(sizes.items(), start=1):
        Image.new("L", size, n * 60).save(frames / name)

    def ffmpeg_scaling_all_to_the_first_size(self, cmd, log):
        out = Path(cmd[-1])
        read = [Image.open(file) for file in sorted(Path(cmd[cmd.index("-i") + 1]).parent.glob("*.jpg"))]
        width, height = read[0].size
        for i, picture in enumerate(read, start=1):
            picture.resize((width * 2, height * 2)).save(out.parent / (out.name % i))
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", ffmpeg_scaling_all_to_the_first_size)
    made = {file.name: Image.open(file) for file in screen.upscaled_2x(job, frames).iterdir()}
    assert {name: picture.size for name, picture in made.items()} == {
        "000000002.jpg": (80, 40),
        "000002002.jpg": (40, 120),
        "000004002.jpg": (80, 40),
    }
    assert [round(ImageStat.Stat(made[name]).mean[0], -1) for name in sizes] == [60, 120, 180]


SPOKEN = [{"start": 0.0, "end": 4.0, "text": "hello"}]
FILE = Source("abc", "file", "/clips/clip.mp4")
LINK = Source("abc", "url", "https://example.com/a")
WITH_VIDEO = {"formats": [{"vcodec": "avc1"}]}
REAL_500 = "ERROR: [download] Got error: HTTP Error 500: Internal Server Error. Giving up after 10 retries"


def spoken(record, lang="en", segments=SPOKEN):
    chunk = {"index": 0, "start": 0.0, "end": 1.0, "source": "whisper", "lang": lang, "lines": segments}
    (record.chunks / "0000.json").write_text(json.dumps(chunk))


class FakeTools:
    def __init__(self, settings):
        self.settings = settings
        self.has_video = True
        self.duration = 60.0
        self.frames = 1
        self.vision: dict[int, list[dict[str, object]]] = {}
        self.looks: dict[int, list[float]] = {}
        self.vision_skips = 0
        self.surya: list[screen.SuryaBlock] | Failure | Result = []
        self.surya_read: list[int] = []
        self.surya_peaks: list[int] = []
        self.download_error: str | None = None
        self.ran: list[tuple[str, int | None, float | None]] = []
        self.cmds: list[list[str]] = []
        self.vision_folders: list[str] = []
        self.vision_read = threading.Event()
        self.pictures: list[Image.Image] = []
        self.downloaded = b"video"
        self.convert_error: str | None = None

    def run(self, cmd, log, memory_limit_mb=None, limit_s=None, watch=None, secret_out=False):
        s = self.settings
        self.cmds.append([str(arg) for arg in cmd])
        tool = Path(cmd[0])
        if "unreel.fetch" in cmd:
            self.ran.append(("yt-dlp", memory_limit_mb, limit_s))
            if self.download_error:
                return Result(1, "", self.download_error, 0)
            if "--write-thumbnail" in cmd:
                info = json.loads(Path(cmd[cmd.index("--load-info-json") + 1]).read_text())
                for n in range(1, len(info.get("entries") or [info]) + 1):
                    (Path(cmd[cmd.index("-o") + 1]).parent / f"{fetch.IMAGE}{n}.jpg").write_bytes(png())
                return Result(0, "", "", 0)
            Path(str(cmd[cmd.index("-o") + 1]) % {"ext": "mp4"}).write_bytes(self.downloaded)
            return Result(0, "", "", 0)
        if "unreel.model.pdf" in cmd:
            self.ran.append(("pdf", memory_limit_mb, limit_s))
            done = subprocess.run([str(arg) for arg in cmd], capture_output=True, text=True)
            return Result(done.returncode, done.stdout, done.stderr, 0)
        if "unreel.model.surya_child" in cmd:
            self.ran.append(("surya", memory_limit_mb, limit_s))
            if isinstance(self.surya, Result):
                return self.surya
            if isinstance(self.surya, Failure):
                if self.surya.reason == "ocr_error":
                    return Result(1, "", self.surya.detail, 0)
                raise self.surya
            frames = sorted(Path(cmd[cmd.index("--frames") + 1]).glob("*.jpg"))
            self.surya_read.append(len(frames))
            peak = self.surya_peaks.pop(0) if self.surya_peaks else 0
            return Result(0, jsonl({"file": f.name, "blocks": self.surya} for f in frames), "", peak)
        self.ran.append((tool.name, memory_limit_mb, limit_s))
        if tool == s.ffprobe:
            kinds = ["audio", *(["video"] if self.has_video else [])]
            streams = [{"codec_type": kind, "disposition": {"attached_pic": 0}} for kind in kinds]
            format = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": str(self.duration)}
            return Result(0, json.dumps({"format": format, "streams": streams}), "", 0)
        if tool == s.ffmpeg and "-frames:v" in cmd:
            if self.convert_error:
                return Result(234, "", self.convert_error, 0)
            Path(cmd[-1]).write_bytes(Path(cmd[cmd.index("-i") + 1]).read_bytes())
            return Result(0, "", "", 0)
        if tool == s.ffmpeg and "-pattern_type" in cmd:
            out = Path(cmd[-1])
            for i, frame in enumerate(sorted(Path(cmd[cmd.index("-i") + 1]).parent.glob("*.jpg")), start=1):
                (out.parent / (out.name % i)).write_bytes(frame.read_bytes())
            return Result(0, "", "", 0)
        if tool == s.ffmpeg:
            for i in range(self.frames):
                picture = self.pictures[i] if self.pictures else Image.new("L", (64, 36), i * 37 % 256)
                picture.save(Path(cmd[-1]).parent / f"{i * 2000 + 33:09d}.jpg")
            return Result(0, "", "", 0)
        if tool == s.ocr_tool:
            folder = Path(cmd[-1])
            if "--looks" in cmd and folder.name == "frames2x":
                pytest.fail("the looks of upscaled frames are read, but a picture's look is of the frame as sampled")
            self.vision_folders.append(folder.name if "--text" in cmd else f"looks of {folder.name}")
            frames = sorted(folder.glob("*.jpg"))[: self.frames - self.vision_skips]
            self.vision_read.set()
            rows: list[dict[str, object]] = [{"file": f.name} for f in frames]
            for i, row in enumerate(rows):
                if "--looks" in cmd:
                    row["look"] = look(self.looks.get(i, SAME_LOOK))
                if "--text" in cmd:
                    row["lines"] = self.vision.get(i, [])
            return Result(0, jsonl(rows), "", 0)
        pytest.fail(f"the screen stage ran {cmd}")

    def names(self):
        return [name for name, _, _ in self.ran]


SAME_LOOK = [1.0, 0.0]
SURYA_NAME = "datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf@eb78671"


def look(floats):
    return base64.b64encode(array("f", floats).tobytes()).decode()


def jsonl(rows):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


@pytest.fixture
def tools(job, monkeypatch):
    s = job.settings
    empty = hashlib.sha256(b"").hexdigest()
    touched = SURYA._replace(sha256=empty, mmproj=SURYA_MMPROJ._replace(sha256=empty))
    monkeypatch.setitem(pins.DEFAULTS, "hebrew_screen", touched)
    for installed in (s.ocr_tool, s.llama_server, SURYA.at(s.models).file, SURYA_MMPROJ.at(s.models).file):
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.touch()
    fake = FakeTools(s)
    monkeypatch.setattr(Job, "run", fake.run)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    return fake


def screen_rows(record):
    return [json.loads(line) for line in record.screen_file.read_text().split("\n") if line]


def test_the_screen_waits_for_headroom_before_it_cuts_frames(job, tools, monkeypatch):
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: tools.ran.append(("headroom", None, None)))
    screen.stage(job, FILE, {}, "", printed=None)
    assert tools.names() == ["ffprobe", "headroom", "ffmpeg", "unreel-ocr"]


def test_a_line_separator_inside_the_text_does_not_split_a_frame(job, tools):
    tools.vision = {0: [seen("one\u2028two")]}
    screen.stage(job, FILE, {}, "", printed=None)
    assert screen_rows(job.record) == [{"start": 0.033, "text": "one\u2028two", "ocr": "apple-vision"}]


def test_an_ocr_that_skips_frames_fails_loudly(job, tools):
    tools.frames, tools.vision_skips = 30, 1
    with pytest.raises(Failure) as caught:
        screen.stage(job, FILE, {}, "", printed=None)
    assert (caught.value.reason, caught.value.detail) == ("ocr_error", "read 29 of 30 frames")


def test_with_surya_text_vision_reads_the_frames_upscaled_and_the_lines_are_merged(job, tools):
    spoken(job.record, "he")
    tools.surya = [CAPTION]
    tools.vision = {0: [seen("Opening hours", box=(100, 100, 500, 150)), seen("NIW", confidence=0.5)]}
    assert screen.stage(job, FILE, {}, "", printed=None)["ocr"] == "surya-2.5+apple-vision"
    assert tools.vision_folders == ["looks of frames", "frames2x"]
    (picked,) = events(job.record, "ocr_picked")
    assert (picked["hebrew_from"], picked["marked"]) == ("speech", None)
    assert screen_rows(job.record) == [
        {"start": 0.033, "text": "שלום לכולם", "ocr": "surya-2.5", "model": SURYA_NAME},
        {"start": 0.033, "text": "Opening hours", "ocr": "apple-vision"},
    ]


@pytest.mark.parametrize("reason", ["ocr_error", "memory", "tool_timeout"])
def test_a_hebrew_ocr_that_fails_leaves_a_gap_and_no_vision_lines(job, tools, reason):
    spoken(job.record, "he")
    tools.surya = Failure(reason, "llama-server exited with 1")
    tools.vision = {0: [seen("NIW")]}
    assert screen.stage(job, FILE, {}, "", printed=None) == {
        "ocr": "surya-2.5+apple-vision",
        "every_s": 2,
        "frames_sampled": 1,
        "frames_kept": 0,
        "pictures_saved": 1,
        "text_found": False,
        "reason": "ocr_failed",
        "failed": f"surya-2.5 {reason}: llama-server exited with 1",
    }
    assert job.record.status()["gaps"] == [
        f"screen not read, the Hebrew OCR failed: surya-2.5 {reason}: llama-server exited with 1"
    ]
    assert job.record.screen_file.read_text() == ""


@pytest.mark.parametrize("reason", ["stopped", "timeout", "no_headroom"])
def test_a_stop_or_the_job_limit_during_the_hebrew_ocr_still_stops_the_job(job, tools, reason):
    spoken(job.record, "he")
    tools.surya = Failure(reason, "the guard")
    with pytest.raises(Failure) as caught:
        screen.stage(job, FILE, {}, "", printed=None)
    assert caught.value.reason == reason
    assert job.record.status().get("screen") is None


def ocr_swift_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module, "OCR_BUILD", "0" * 64)


def test_a_vision_tool_built_from_another_source_waits_for_setup(job, tools, monkeypatch):
    ocr_swift_changed(monkeypatch)
    with pytest.raises(Failure) as caught:
        screen.stage(job, FILE, {}, "", printed=None)
    assert (caught.value.reason, str(job.settings.ocr_tool) in caught.value.detail) == ("not_set_up", True)


def test_a_hebrew_record_waits_for_setup_when_the_hebrew_ocr_is_not_installed(job, tools):
    spoken(job.record, "he")
    job.settings.llama_server.unlink()
    with pytest.raises(Failure) as caught:
        screen.stage(job, FILE, {}, "", printed=None)
    assert caught.value.reason == "not_set_up"
    assert f"llama-server is missing, run `{command()} setup`" in caught.value.detail


@pytest.mark.parametrize(
    "changed, ran",
    [
        (
            {
                "screen_model_memory_limit_mb": 2000,
                "screen_model_startup_limit_s": 60,
                "screen_model_frame_limit_s": 10,
            },
            [(2000, 60 + 10 * 10)],
        ),
    ],
)
def test_the_hebrew_ocr_runs_under_its_own_memory_limit_and_a_time_limit_per_frame(job, tools, changed, ran):
    job.record.settings = dataclasses.replace(job.settings, **changed)
    spoken(job.record, "he")
    tools.frames = 10
    job.deadline = time.monotonic() + 100_000
    screen.stage(job, FILE, {}, "", printed=None)
    assert [(ceiling, limit) for name, ceiling, limit in tools.ran if name == "surya"] == ran


@pytest.mark.parametrize("at_once", [1, 3])
def test_the_hebrew_ocr_reads_as_many_frames_at_once_as_the_setting_says(job, tools, at_once):
    job.record.settings = dataclasses.replace(job.settings, screen_model_frames_at_once=at_once)
    spoken(job.record, "he")
    screen.stage(job, FILE, {}, "", printed=None)
    (cmd,) = [cmd for cmd in tools.cmds if "unreel.model.surya_child" in cmd]
    assert cmd[cmd.index("--frames-at-once") + 1] == str(at_once)


def test_frames_are_cut_no_larger_than_screen_max_side(job, tools):
    job.record.settings = dataclasses.replace(job.settings, screen_max_side=480)
    screen.stage(job, FILE, {}, "", printed=None)
    (cut,) = [cmd for cmd in tools.cmds if cmd[0] == str(job.settings.ffmpeg) and "-pattern_type" not in cmd]
    assert "scale='if(gt(iw,ih),-2,min(480,iw))':'if(gt(iw,ih),min(480,ih),-2)'" in cut[cut.index("-vf") + 1]


def test_a_links_video_is_fetched_no_larger_than_screen_max_side(job, tools):
    job.record.settings = dataclasses.replace(job.settings, screen_max_side=480)
    screen.stage(job, LINK, WITH_VIDEO, "", printed=None)
    (fetched,) = [cmd for cmd in tools.cmds if "unreel.fetch" in cmd]
    assert fetched[fetched.index("-S") + 1] == "res:480"


def test_the_hebrew_ocr_is_held_to_the_time_the_job_has_left(job, tools):
    spoken(job.record, "he")
    tools.frames = 100
    job.deadline = time.monotonic() + 600
    screen.stage(job, FILE, {}, "", printed=None)
    (limit,) = [limit for name, _, limit in tools.ran if name == "surya"]
    assert 400 < limit <= 440


def test_surya_on_marked_frames_leaves_time_for_vision_to_read_every_frame(job, tools):
    spoken(job.record, "en")
    tools.frames, tools.vision, tools.surya = 100, {i: [THAI_FOR_HEBREW] for i in range(10)}, [CAPTION]
    job.deadline = time.monotonic() + 600
    screen.stage(job, FILE, {}, "", printed=None)
    limits = [limit for name, _, limit in tools.ran if name == "surya"]
    assert len(limits) == 2 and all(limit <= 440 for limit in limits)


def test_a_file_without_video_is_skipped_with_a_named_reason(job, tools):
    tools.has_video = False
    screen.stage(job, FILE, {}, "", printed=None)
    (event,) = events(job.record, "screen")
    assert (event["frames_sampled"], event["text_found"], event["reason"]) == (0, False, "no_picture")
    assert job.record.screen_file.read_text() == ""
    assert job.record.status()["gaps"] == []
    assert tools.names() == ["ffprobe"]


def test_a_link_with_only_audio_formats_downloads_nothing(job, tools):
    screen.stage(job, LINK, {"formats": [{"vcodec": "none"}]}, "", printed=None)
    assert job.record.status()["screen"]["reason"] == "no_picture"
    assert tools.ran == []


def test_a_video_over_the_size_limit_becomes_a_gap_not_a_failure(job, tools):
    tools.download_error = "ERROR: File is larger than max-filesize (2147483648 bytes > 2G). Aborting."
    screen.stage(job, LINK, WITH_VIDEO, "", printed=None)
    assert job.record.status()["screen"]["reason"] == "video_too_large"
    assert job.record.status()["gaps"] == ["screen not read, the video is over 2G"]


@pytest.mark.parametrize("beside_the_words", [False, True])
def test_a_video_that_does_not_download_fails_the_job_and_the_next_send_reads_the_screen(job, tools, beside_the_words):
    tools.download_error = REAL_500
    spoken(job.record)
    for _ in range(3):
        beside = screen.Beside(job, LINK, WITH_VIDEO, "") if beside_the_words else None
        if beside:
            beside.language_known("en")
        with pytest.raises(Failure) as caught:
            screen.stage(job, LINK, WITH_VIDEO, "", beside, printed=None)
        assert (caught.value.reason, caught.value.detail, job.record.status()["gaps"]) == ("fetch_error", REAL_500, [])
    tools.download_error = None
    tools.vision = {0: [seen("price 45")]}
    assert screen.stage(job, LINK, WITH_VIDEO, "", printed=None)["frames_kept"] == 1


def test_rerun_does_not_read_the_screen_again(job, tools):
    tools.vision = {0: [seen("price 45")]}
    first = screen.stage(job, FILE, {}, "", printed=None)
    assert screen.stage(job, FILE, {}, "", printed=None) == first
    assert tools.vision_folders == ["frames"]
    assert len(events(job.record, "screen_skipped")) == 1
    assert job.record.screen_file.read_text() == '{"start": 0.033, "text": "price 45", "ocr": "apple-vision"}\n'


@pytest.mark.parametrize(
    "lang, reader", [("he", "surya-2.5+apple-vision"), ("iw-orig", "surya-2.5+apple-vision"), ("en", "apple-vision")]
)
def test_the_spoken_language_picks_the_ocrs(job, tools, monkeypatch, tmp_path, lang, reader):
    record = job.record
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    record.update(source={"kind": "file", "ref": str(clip)})
    spoken(record, lang, [{"start": 0, "end": 1, "text": "שלום"}])
    monkeypatch.setattr("unreel.model.words.transcribe", lambda *_: None)
    tools.vision = {0: [seen("price 45")]}
    _pipeline(job, Source("abc", "file", str(clip)))
    assert record.status()["state"] == "done"
    assert (read_json(record.metadata_file)["screen"]["frames_kept"], record.status()["screen"]["ocr"]) == (
        1,
        reader,
    )


@pytest.mark.parametrize("frames, vision, kept, reason", [(30, {}, 0, "no_text"), (2, {0: [seen("menu")]}, 1, None)])
def test_frames_with_no_text_are_named_as_the_reason_and_frames_with_text_name_none(
    job, tools, frames, vision, kept, reason
):
    tools.frames, tools.vision = frames, vision
    screen.stage(job, FILE, {}, "", printed=None)
    (event,) = events(job.record, "screen")
    assert (event["frames_sampled"], event["frames_kept"], event["reason"]) == (frames, kept, reason)


OLD_SCREEN = {"ocr": "apple-vision", "frames_kept": 3}
OLD_META = {"title": "clip", "duration": 60.0, "transcript": {"lines": 1}, "screen": OLD_SCREEN}
OLD_META_FILE = (
    '{\n "title": "clip",\n "duration": 60.0,\n "transcript": {\n  "lines": 1\n },\n'
    ' "screen": {\n  "ocr": "apple-vision",\n  "frames_kept": 3\n }\n}'
)
OLD_SCREEN_FILE = '{"start": 2.0, "text": "NIW", "ocr": "apple-vision"}\n'
OLD_PICTURE = b"the old slide"


def finished_for_reread(job, tmp_path, link_found=None):
    record = job.record
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    source = Source("abc", "file", str(clip)) if link_found is None else LINK
    spoken(record, "he")
    record.transcript_file.write_text('{"start": 0.0, "end": 4.0, "text": "hello"}\n')
    record.screen_file.write_text(OLD_SCREEN_FILE)
    record.pictures.mkdir()
    (record.pictures / "000002033.jpg").write_bytes(OLD_PICTURE)
    record.metadata_file.write_text(OLD_META_FILE)
    gaps = ["screen not read, the video is over 2G", "no audio track"]
    done = record.update(
        state="done",
        stage="record",
        error=None,
        source={"kind": source.kind, "ref": source.ref},
        screen=OLD_SCREEN,
        gaps=gaps,
    )
    _, again = admit(done, source, None, True, OLD_META)
    assert again is not None
    record.update(**again)
    if link_found is not None:
        (record.scratch / "info.json").write_text(json.dumps(link_found))
    return source, gaps


def test_reading_the_screen_again_keeps_the_words_and_drops_the_old_screen_gaps(job, tools, monkeypatch, tmp_path):
    source, _ = finished_for_reread(job, tmp_path)
    monkeypatch.setattr("unreel.model.words.transcribe", lambda *_: pytest.fail("transcribed again"))
    tools.surya = [{"box": [0, 0, 1000, 100], "lines": ["שלום"]}]
    _pipeline(job, source)
    record = job.record
    assert record.status()["screen"]["ocr"] == "surya-2.5+apple-vision"
    assert (record.status()["state"], record.status()["gaps"]) == ("done", ["no audio track"])
    assert (
        record.screen_file.read_text()
        == f'{{"start": 0.033, "text": "שלום", "ocr": "surya-2.5", "model": "{SURYA_NAME}"}}\n'
    )
    assert record.transcript_file.read_text() == '{"start": 0.0, "end": 4.0, "text": "hello"}\n'
    assert read_json(record.metadata_file)["duration"] == 60.0
    assert [frame.name for frame in record.pictures.iterdir()] == ["000000033.jpg"]


def reread(job, monkeypatch, settings=None):
    monkeypatch.setattr("unreel.job.wait_for_turn", lambda record: -1)
    work(settings or job.settings, "abc")


def kept_the_record(record, gaps, reason, detail):
    status = record.status()
    assert (status["state"], status["screen"], status["error"]) == ("done", OLD_SCREEN, None)
    assert status["gaps"] == [*gaps, f"screen not read again, {reason}: {detail}"]
    assert record.screen_file.read_text() == OLD_SCREEN_FILE
    assert {f.name: f.read_bytes() for f in record.pictures.iterdir()} == {"000002033.jpg": OLD_PICTURE}
    assert record.metadata_file.read_text() == OLD_META_FILE
    assert not record.scratch.exists()
    (failed,) = events(record, "reread_failed")
    assert (failed["reason"], failed["detail"]) == (reason, detail)


TOO_LARGE = "ERROR: File is larger than max-filesize (2147483648 bytes > 2G). Aborting."


@pytest.mark.parametrize(
    "link_found, broken, reason, detail",
    [
        pytest.param(
            None,
            {"surya": Failure("memory", "llama-server exited with 1")},
            "memory",
            "llama-server exited with 1",
            id="hebrew_ocr_fails",
        ),
        pytest.param(WITH_VIDEO, {"download_error": TOO_LARGE}, "too_large", TOO_LARGE, id="video_is_too_large"),
        pytest.param(WITH_VIDEO, {"download_error": REAL_500}, "fetch_error", REAL_500, id="video_does_not_download"),
        pytest.param(
            None, {"has_video": False}, "no_video", "clip.mp4 has no video stream", id="file_that_has_no_picture_now"
        ),
        pytest.param(
            {"formats": [{"vcodec": "none"}]},
            {},
            "no_video",
            "the link has no video format",
            id="link_that_has_no_picture_now",
        ),
    ],
)
def test_a_reread_that_fails_keeps_the_screen_the_record_had(
    job, tools, monkeypatch, tmp_path, link_found, broken, reason, detail
):
    _, gaps = finished_for_reread(job, tmp_path, link_found)
    for name, value in broken.items():
        setattr(tools, name, value)
    reread(job, monkeypatch)
    kept_the_record(job.record, gaps, reason, detail)


def test_only_a_finished_record_can_have_its_screen_read_again():
    status = {"id": "abc", "state": "failed", "lang": None, "attempts": 1}
    with pytest.raises(SystemExit, match="for a finished record"):
        admit(status, Source("abc", "url", "https://example.com/a"), None, True, {})


@pytest.mark.parametrize("reread_screen", [False, True], ids=["read", "read with --reread-screen"])
def test_a_reread_whose_worker_died_keeps_the_screen_the_record_had(job, monkeypatch, tmp_path, reread_screen):
    source, gaps = finished_for_reread(job, tmp_path)
    monkeypatch.setattr("unreel.cli.source_for", lambda arg: source)
    monkeypatch.setattr("unreel.cli._start_worker", lambda record, lock, device: None)
    request(job.settings, source.ref, None, reread_screen)
    kept_the_record(job.record, gaps, "crashed", "the worker died")


def test_reread_screen_on_a_source_with_no_record_is_refused(tmp_path, run_cli):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    with pytest.raises(SystemExit, match=r"no record .* yet: --reread-screen is for a finished record"):
        run_cli(Settings(library=tmp_path / "library", tools=tmp_path / "tools"), str(clip), "--reread-screen")


def test_surya_format_tokens_left_in_its_text_are_dropped_and_cells_stay_apart():
    html = "<p>Panel<br/>AB<|404|><|404|><|424|>|C</p><|384|><|12|><table><tr><td>R1</td><td>R2</td></tr></table>"
    assert surya_child.lines(html) == ["Panel", "AB|C", "R1 R2"]


class Answer:
    def __init__(self, error):
        self.error = error


def server(alive):
    proc = subprocess.Popen(["sleep", "30"] if alive else ["true"])
    if not alive:
        proc.wait()
    return proc


@pytest.mark.parametrize(
    "answers, alive",
    [([Answer(False), Answer(True)], True), ([Answer(False)], False)],
    ids=["an answer failed", "server died"],
)
def test_the_surya_child_stops_when_llama_server_fails_instead_of_reading_blank_pages(tmp_path, answers, alive):
    log = tmp_path / "llama-server.log"
    log.write_text("ggml_metal: command buffer failed")
    manager = type("Manager", (), {"generate": lambda self, batch: answers})()
    running = server(alive)
    with pytest.raises(SystemExit, match="answers from llama-server failed: ggml_metal: command buffer failed"):
        surya_child.EveryAnswer(manager, running, log).generate([])
    running.kill()
    running.wait()


def printed_frame():
    frame = Image.new("RGB", (64, 64), "white")
    frame.paste((0, 0, 0), (8, 24, 56, 40))
    return frame


@pytest.mark.parametrize(
    "raw, frame, fallback, refused",
    [
        ("Opening hours 9 to 5", printed_frame(), [], True),
        ("Opening hours 9 to 5", printed_frame(), ["<p>Opening hours</p>"], False),
        ('<div data-bbox="0 0 500 500" data-label="Text"><p>Opening hours</p></div>', printed_frame(), [], False),
        ("There is no text in this image.", Image.new("RGB", (64, 64), "white"), [], False),
        ("", printed_frame(), [], False),
    ],
    ids=["text with no block", "read again block by block", "surya's format", "a blank frame", "no answer"],
)
def test_a_frame_with_text_but_no_surya_block_even_block_by_block_stops_the_surya_child(
    tmp_path, raw, frame, fallback, refused
):
    from surya.inference.schema import PROMPT_TYPE_HIGH_ACCURACY_BBOX, BatchInputItem, BatchOutputItem

    answered = [BatchOutputItem(raw=raw, token_count=1, error=False)]
    manager = type("Manager", (), {"generate": lambda self, batch: answered})()
    running = server(alive=True)
    answers = surya_child.EveryAnswer(manager, running, tmp_path / "log")

    def read(images, full_page):
        answers.generate([BatchInputItem(image=images[0], prompt_type=PROMPT_TYPE_HIGH_ACCURACY_BBOX)])
        return [argparse.Namespace(blocks=[argparse.Namespace(html=html) for html in fallback])]

    try:
        if refused:
            with pytest.raises(SystemExit) as stopped:
                answers.page(read, frame)
            assert stopped.value.code == models.NOT_SURYA_ANSWER
        else:
            assert answers.page(read, frame).blocks == [argparse.Namespace(html=html) for html in fallback]
    finally:
        running.kill()
        running.wait()


@pytest.mark.parametrize("at_once", [1, 2, 4])
def test_llama_server_has_a_slot_per_frame_at_once_each_with_the_16384_tokens_a_frame_had_alone(
    tmp_path, monkeypatch, at_once
):
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **_: started.append(cmd))
    files = {name: tmp_path / name for name in ("server", "model", "mmproj")}
    args = argparse.Namespace(**files, server_log=tmp_path / "log", frames_at_once=at_once)
    surya_child._start_server_in_this_group(args, 8080, "key")
    (cmd,) = started
    assert (cmd[cmd.index("--parallel") + 1], cmd[cmd.index("--ctx-size") + 1]) == (str(at_once), str(at_once * 16384))


def test_llama_server_gets_the_reads_key_and_none_of_the_callers_llama_arg_options(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, env, **_: started.append(env))
    monkeypatch.setenv("LLAMA_ARG_TOOLS", "all")
    monkeypatch.setenv("LLAMA_API_KEY", "the caller's")
    files = {name: tmp_path / name for name in ("server", "model", "mmproj")}
    args = argparse.Namespace(**files, server_log=tmp_path / "log", frames_at_once=1)
    surya_child._start_server_in_this_group(args, 8080, "this read's")
    [env] = started
    assert (env["LLAMA_API_KEY"], "LLAMA_ARG_TOOLS" in env, env["PATH"]) == ("this read's", False, os.environ["PATH"])


FAKE_SERVER = Path(__file__).with_name("fake_llama_server.py")
STATE_MB = 40
MODEL_MB = 200


def serving(state_mb: int, *options: str) -> str:
    argv = [sys.executable, str(FAKE_SERVER), "--state-mb", str(state_mb), *options]
    return f"import os, sys\nos.execv({sys.executable!r}, {argv!r} + sys.argv[1:])\n"


@pytest.fixture(scope="session")
def surya_model(tmp_path_factory):
    model = tmp_path_factory.mktemp("surya") / "model.gguf"
    model.write_bytes(os.urandom(MODEL_MB * MB))
    return model


@pytest.fixture
def fake_server_job(job, tmp_path, surya_model):
    server = job.settings.llama_server
    server.parent.mkdir(parents=True)
    program(server, serving(STATE_MB))
    SURYA.at(job.settings.models).file.parent.mkdir(parents=True, exist_ok=True)
    SURYA.at(job.settings.models).file.hardlink_to(surya_model)
    lock = os.open(tmp_path / "lock", os.O_CREAT | os.O_WRONLY)
    yield Job(job.record, time.monotonic() + 600, lock)
    os.close(lock)


def surya_peak(job, count):
    frames = job.record.scratch / f"frames-{count}"
    frames.mkdir()
    for i in range(count):
        Image.new("RGB", (64, 64), (i, i, i)).save(frames / f"{i * 2000:09d}.jpg")
    return screen.surya_blocks(job, frames, count, count, "hebrew_screen", SURYA.at(job.settings.models))[1]


def test_the_hebrew_ocrs_peak_counts_its_model_and_does_not_grow_with_the_frames(fake_server_job):
    short, long = surya_peak(fake_server_job, 2), surya_peak(fake_server_job, 8)
    assert short > MODEL_MB * MB
    assert long - short < STATE_MB * MB


def read_two_frames(tmp_path, env=None):
    server, model, frames = tmp_path / "server", tmp_path / "model.gguf", tmp_path / "frames"
    program(server, serving(0, "--later-frame-first"))
    model.write_bytes(b"weights")
    frames.mkdir()
    for i, shade in enumerate((60, 200)):
        frame = Image.new("RGB", (64, 64))
        frame.paste((shade,) * 3, (32, 0, 64, 64))
        frame.save(frames / f"{i * 2000:09d}.jpg")
    files = ["--server", server, "--model", model, "--mmproj", model, "--frames", frames]
    files += ["--server-log", tmp_path / "log", "--startup-limit", "30", "--frames-at-once", "2"]
    read = subprocess.run(
        [sys.executable, "-P", "-m", "unreel.model.surya_child", *files],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    assert read.returncode == 0, read.stderr[-500:]
    rows = [json.loads(line) for line in read.stdout.splitlines()]
    return [(row["file"], [line for block in row["blocks"] for line in block["lines"]]) for row in rows]


EACH_FRAME_ITS_TEXT = [("000000000.jpg", ["frame 0"]), ("000002000.jpg", ["frame 1"])]


def test_a_proxy_set_on_the_mac_never_gets_the_frames_sent_to_the_local_server(tmp_path):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{closed.getsockname()[1]}"
    env = {**os.environ, "HTTP_PROXY": proxy, "http_proxy": proxy, "ALL_PROXY": proxy, "no_proxy": "example.com"}
    assert read_two_frames(tmp_path, env) == EACH_FRAME_ITS_TEXT


HEBREW_OFF = f"the speech is Hebrew and Hebrew is off: run `{command()} setup --with-hebrew`, then read it again"


def test_with_hebrew_off_a_hebrew_record_fails_before_any_ocr_and_names_the_setup_to_run(job, tools):
    off = Job(Record(dataclasses.replace(job.settings, with_hebrew=False), "abc"), job.deadline, -1)
    spoken(off.record, "he")
    with pytest.raises(Failure) as caught:
        screen.stage(off, FILE, {}, "", printed=None)
    assert (caught.value.reason, caught.value.detail) == ("not_set_up", HEBREW_OFF)
    assert tools.ran == []
    assert not off.record.screen_file.exists()


# Lines Vision wrote on frames with Hebrew on them, by eye, and on frames with none.
LOOKALIKE_CAPITALS = seen("\u201eTIX ZALI CAL\u0131CO", confidence=0.3)
THAI_FOR_HEBREW = seen("\u0e20\u0e32\u0e27\u0e2a\u0e32\u0e17\u0e01 7V", confidence=0.5)
UNSURE_ENGLISH = seen("about Al agents", confidence=0.5)
SURE_CAPITALS = seen("TAXI ZONE LOCATION")
SHALOM = "\u05e9\u05dc\u05d5\u05dd"


@pytest.mark.parametrize(
    "line, marked",
    [
        (LOOKALIKE_CAPITALS, True),
        (THAI_FOR_HEBREW, True),
        (UNSURE_ENGLISH, False),
        (SURE_CAPITALS, False),
        (seen("ACE TO", confidence=0.5), False),
        (seen("Kubernetes Pod Lifecycle", confidence=0.5), False),
    ],
    ids=[
        "unsure_lookalike_capitals",
        "unsure_thai",
        "unsure_english",
        "sure_capitals",
        "under_6_letters",
        "lowercase_english",
    ],
)
def test_a_line_carries_the_marks_of_unread_hebrew(line, marked):
    assert screen.is_mark(line) is marked


@pytest.mark.parametrize(
    "pictures, metadata_text, hebrew",
    [
        ([[LOOKALIKE_CAPITALS], [THAI_FOR_HEBREW], [seen("menu")]], "", "marks"),
        ([[LOOKALIKE_CAPITALS], [seen("menu")], [seen("menu")]], "", None),
        ([[THAI_FOR_HEBREW]], "", "marks"),
        ([[THAI_FOR_HEBREW]] * 2 + [[seen("menu")]] * 28, "", "marks"),
        ([[THAI_FOR_HEBREW]] * 8 + [[seen("menu")]] * 288, "", None),
        ([[seen("menu")], [seen("menu")]], f"{SHALOM} world", "metadata"),
        ([[THAI_FOR_HEBREW]] * 2, f"{SHALOM} world", "metadata"),
        ([[seen("menu")], [seen("menu")]], "Hello world", None),
        ([], "", None),
    ],
    ids=[
        "2_pictures_marked",
        "1_picture_of_3_marked",
        "the_only_picture_marked",
        "2_of_30_marked",
        "8_of_296_marked",
        "hebrew_in_the_metadata",
        "hebrew_in_the_metadata_and_marks",
        "english_metadata",
        "no_pictures",
    ],
)
def test_surya_reads_when_2_pictures_and_1_in_20_are_marked_or_the_metadata_is_hebrew(pictures, metadata_text, hebrew):
    assert screen.hebrew_seen(pictures, metadata_text) == hebrew


MARKED_FRAMES = {0: [LOOKALIKE_CAPITALS], 1: [seen("Opening hours"), THAI_FOR_HEBREW], 2: [seen("Opening hours")]}


def test_english_speech_with_marked_frames_is_read_by_surya_and_names_why(job, tools):
    spoken(job.record, "en")
    tools.frames, tools.vision, tools.surya = 3, MARKED_FRAMES, [CAPTION]
    tools.surya_peaks = [1000 * MB, 3000 * MB]
    stage = screen.stage(job, FILE, {}, "", printed=None)
    assert (stage["ocr"], stage["peak_footprint_mb"]) == ("surya-2.5+apple-vision", 3000)
    assert tools.vision_folders == ["frames", "frames2x"]
    (picked,) = events(job.record, "ocr_picked")
    assert (picked["hebrew_from"], picked["marked"]) == ("marks", 2)
    assert tools.surya_read == [2, 1]
    assert screen_rows(job.record)[0] == {"start": 0.033, "text": "שלום לכולם", "ocr": "surya-2.5", "model": SURYA_NAME}


def test_marks_with_no_hebrew_for_surya_leave_the_video_with_vision(job, tools):
    spoken(job.record, "en")
    tools.frames, tools.vision, tools.surya = (
        3,
        MARKED_FRAMES,
        [{"box": [100, 700, 900, 800], "lines": ["25 mg/daily"]}],
    )
    assert screen.stage(job, FILE, {}, "", printed=None)["ocr"] == "apple-vision"
    assert (tools.surya_read, tools.vision_folders) == ([2], ["frames"])
    (read,) = events(job.record, "marks_read")
    assert (read["frames"], read["hebrew"]) == (2, False)
    assert "Opening hours" in job.record.screen_file.read_text()


def test_a_hebrew_file_name_has_surya_read_a_screen_vision_left_unmarked(job, tools, monkeypatch, tmp_path):
    clip = tmp_path / f"{SHALOM}.mp4"
    clip.write_bytes(b"video")
    job.record.update(source={"kind": "file", "ref": str(clip)})
    spoken(job.record, "en")
    monkeypatch.setattr("unreel.model.words.transcribe", lambda *_: None)
    tools.vision, tools.surya = {0: [seen("Opening hours")]}, [CAPTION]
    _pipeline(job, Source("abc", "file", str(clip)))
    assert job.record.status()["screen"]["ocr"] == "surya-2.5+apple-vision"
    assert events(job.record, "ocr_picked")[0]["hebrew_from"] == "metadata"


def test_one_marked_frame_of_3_stays_with_vision_and_keeps_its_lines(job, tools):
    spoken(job.record, "en")
    tools.frames, tools.vision = 3, {0: [LOOKALIKE_CAPITALS]}
    assert screen.stage(job, FILE, {}, "", printed=None)["ocr"] == "apple-vision"
    assert "surya" not in tools.names()
    assert screen_rows(job.record) == [{"start": 0.033, "text": LOOKALIKE_CAPITALS["text"], "ocr": "apple-vision"}]


def test_marked_frames_read_beside_the_words_wait_for_the_words_to_end_before_surya(job, tools):
    tools.frames, tools.vision, tools.surya = 3, MARKED_FRAMES, [CAPTION]
    beside = screen.Beside(job, FILE, {}, "")
    beside.language_known("en")
    deadline = time.monotonic() + 10
    while not job.record.events.record_file.exists() or not events(job.record, "ocr_picked"):
        assert time.monotonic() < deadline, "the frames were never read beside the words"
        time.sleep(0.05)
    time.sleep(0.3)
    assert "surya" not in tools.names()
    spoken(job.record, "en")
    assert screen.stage(job, FILE, {}, "", beside, printed=None)["ocr"] == "surya-2.5+apple-vision"
    assert tools.surya_read == [2, 1]


def test_when_surya_fails_on_marked_frames_vision_keeps_the_lines_it_read(job, tools):
    spoken(job.record, "en")
    tools.frames, tools.vision = 3, MARKED_FRAMES
    tools.surya = Failure("memory", "llama-server exited with 1")
    summary = screen.stage(job, FILE, {}, "", printed=None)
    assert (summary["reason"], summary["frames_kept"]) == ("ocr_failed", 2)
    assert "Opening hours" in job.record.screen_file.read_text()
    assert job.record.status()["gaps"] == [
        "screen not read, the Hebrew OCR failed: surya-2.5 memory: llama-server exited with 1"
    ]


def hebrew_off_gap(why):
    run = f"run `{command()} setup --with-hebrew`, then --reread-screen"
    return f"screen not read in Hebrew, {why} and Hebrew is off: {run}"


@pytest.fixture
def english_mmproj(job, tmp_path):
    model, mmproj = tmp_path / "mine" / "ocr.gguf", tmp_path / "mine" / "ocr-mmproj.gguf"
    model.parent.mkdir()
    model.touch()
    mmproj.touch()
    empty = hashlib.sha256(b"").hexdigest()
    models.save_pins(job.settings, str(model), pins.local(model, empty, 0, pins.local(mmproj, empty, 0)))
    job.record.settings = dataclasses.replace(job.settings, screen_model=str(model))
    return mmproj


ENGLISH_MODEL = "ocr.gguf@e3b0c442"
ENGLISH_BLOCK: screen.SuryaBlock = {"box": [100, 700, 900, 800], "lines": ["Opening hours 9 to 5"]}


@pytest.mark.parametrize(
    "with_hebrew, vision, read",
    [
        (False, {0: [seen("Opening hours")]}, [3]),
        (False, MARKED_FRAMES, [3]),
        (True, MARKED_FRAMES, [2, 3]),
    ],
    ids=["no_marks", "marks_hebrew_off", "marks_with_no_hebrew_for_the_hebrew_model"],
)
def test_an_english_screen_model_reads_every_frame_and_names_itself_on_its_lines(
    job, tools, english_mmproj, with_hebrew, vision, read
):
    job.record.settings = dataclasses.replace(job.settings, with_hebrew=with_hebrew)
    spoken(job.record, "en")
    tools.frames, tools.vision, tools.surya = 3, vision, [ENGLISH_BLOCK]
    assert screen.stage(job, FILE, {}, "", printed=None)["ocr"] == "surya-2.5+apple-vision"
    assert tools.surya_read == read
    assert screen_rows(job.record)[0] == {
        "start": 0.033,
        "text": "Opening hours 9 to 5",
        "ocr": "surya-2.5",
        "model": ENGLISH_MODEL,
    }
    assert (job.record.status() or {}).get("gaps", []) == []


def test_an_english_screen_model_that_fails_keeps_visions_lines_with_a_gap_naming_it(job, tools, english_mmproj):
    spoken(job.record, "en")
    tools.vision, tools.surya = {0: [seen("Opening hours")]}, Failure("memory", "python over 3500 MB")
    assert screen.stage(job, FILE, {}, "", printed=None)["reason"] == "ocr_failed"
    assert job.record.status()["gaps"] == [
        f"screen not read, screen_model {ENGLISH_MODEL} failed: surya-2.5 memory: python over 3500 MB"
    ]
    assert screen_rows(job.record) == [{"start": 0.033, "text": "Opening hours", "ocr": "apple-vision"}]


def test_a_screen_model_that_answers_not_in_surya_format_fails_the_read_naming_the_way_back(job, tools, english_mmproj):
    spoken(job.record, "en")
    tools.surya = Result(models.NOT_SURYA_ANSWER, "", "an answer with no block of Surya's: 'Opening hours'", 0)
    with pytest.raises(Failure) as failed:
        screen.stage(job, FILE, {}, "", printed=None)
    assert failed.value.reason == "not_set_up"
    assert failed.value.detail.startswith(
        f"screen_model {ENGLISH_MODEL} answered not in Surya's block format, so it is no Surya model: "
        f"`{command()} setup --screen-model default` goes back to the default."
    )


def test_a_screen_models_mmproj_changed_since_setup_fails_the_read(job, tools, english_mmproj):
    spoken(job.record, "en")
    english_mmproj.write_bytes(b"other weights")
    with pytest.raises(Failure, match=r"ocr-mmproj\.gguf changed since setup pinned it"):
        screen.stage(job, FILE, {}, "", printed=None)
    assert "surya" not in tools.names()


@pytest.mark.parametrize(
    "vision, metadata_text, gaps",
    [
        (MARKED_FRAMES, "", [hebrew_off_gap("Vision left the marks of unread Hebrew")]),
        ({0: [seen("Opening hours")]}, SHALOM, [hebrew_off_gap("the metadata has Hebrew letters")]),
        ({0: [seen("Opening hours")]}, "", []),
    ],
    ids=["marks", "metadata", "none_seen"],
)
def test_with_hebrew_off_vision_keeps_its_lines_and_hebrew_seen_on_screen_is_a_gap(
    job, tools, vision, metadata_text, gaps
):
    off = Job(Record(dataclasses.replace(job.settings, with_hebrew=False), "abc"), job.deadline, -1)
    spoken(off.record, "en")
    for file in (
        off.settings.llama_server,
        SURYA.at(off.settings.models).file,
        SURYA_MMPROJ.at(off.settings.models).file,
    ):
        file.unlink()
    tools.frames, tools.vision = len(vision), vision
    assert screen.stage(off, FILE, {}, metadata_text, printed=None)["ocr"] == "apple-vision"
    assert "surya" not in tools.names()
    assert "Opening hours" in off.record.screen_file.read_text()
    assert (off.record.status() or {})["gaps"] == gaps


OTHER_LOOK = [0.0, 1.0]
SAID_HERE = [{"start": 3.5, "end": 4.5, "text": "the quick brown fox"}]


SHARP = 18.0
BLURRED = 10.0


def frames_at(*shown):
    return [screen.Shown(f"{i * 2000:09d}.jpg", *frame) for i, frame in enumerate(shown)]


def same(*lines):
    return list(lines), SAME_LOOK, SHARP


def blurred(*lines):
    return list(lines), SAME_LOOK, BLURRED


def other(*lines):
    return list(lines), OTHER_LOOK, SHARP


@pytest.mark.parametrize(
    "shown, said, kept",
    [
        pytest.param([same(), same(), same("the quick brown fox")], SAID_HERE, [2], id="a_caption_over_the_same_face"),
        pytest.param([same(), same(), other("the quick brown fox")], SAID_HERE, [1, 2], id="a_slide_read_aloud"),
        pytest.param([same(), same(), other()], [], [1, 2], id="a_new_shot_with_no_new_text"),
        pytest.param([same(), same(), other("open daily nine to five")], [], [1, 2], id="a_new_place_with_a_new_sign"),
        pytest.param(
            [same("intro"), same("intro"), same("intro", "first new point")], [], [1, 2], id="a_slide_that_gains_a_line"
        ),
        pytest.param(
            [same("dennard"), same(), same("dennard scaling law")], [], [2], id="two_new_words_are_no_new_text"
        ),
        pytest.param(
            [same(), same(), same("the quick brown fox")],
            [{"start": 7.0, "end": 8.0, "text": "the quick brown fox"}],
            [1, 2],
            id="words_said_more_than_2_s_away_are_new_text",
        ),
        pytest.param(
            [same(), other(), other(), other()], [], [0, 3], id="a_shot_under_4_s_keeps_its_own_frame_not_the_next"
        ),
        pytest.param(
            [same(), same(), other(), same(), same()], [], [1, 2, 4], id="looking_back_is_looking_different_again"
        ),
        pytest.param(
            [
                same("intro"),
                same("intro"),
                same("intro", "first new point"),
                same("intro", "first new point", "and more"),
            ],
            [],
            [1, 3],
            id="a_slide_that_builds_within_4_s_keeps_its_fullest_frame",
        ),
        pytest.param(
            [same("prompt waiting"), same("prompt waiting", "compiled three modules"), other(), other()],
            [],
            [1, 3],
            id="a_build_under_4_s_before_a_new_shot_keeps_the_build",
        ),
        pytest.param(
            [same("prompt waiting"), *[same("prompt waiting", "compiled three modules")] * 5],
            [],
            [0, 5],
            id="a_build_that_stays_on_is_kept_once_after_what_it_built_on",
        ),
        pytest.param(
            [same("intro title slide"), same("second topic here"), other(), other()],
            [],
            [0, 3],
            id="a_new_slide_on_the_same_look_under_4_s_is_no_build",
        ),
        pytest.param(
            [same("caption over face"), same(), same()], [], [0], id="a_caption_that_goes_keeps_the_frame_with_it"
        ),
        pytest.param(
            [
                same("claude code figma"),
                same("claude code figma"),
                same("claude line all states of our encoding pushed to figma"),
                same("welcome"),
                other(),
            ],
            [],
            [1, 2, 4],
            id="a_stretch_keeps_its_frame_of_most_words_not_a_later_sparser_one",
        ),
        pytest.param(
            [same("alpha beta gamma"), same("alpha beta delta epsilon")],
            [],
            [1],
            id="a_frame_of_more_words_under_3_new_is_kept_though_it_drops_one",
        ),
        pytest.param(
            [same("tenon desk"), same("tenon desk"), same("tenon desk"), blurred("tenon desk")],
            [],
            [2],
            id="a_stretch_that_ends_blurred_or_faded_keeps_a_sharp_frame",
        ),
        pytest.param(
            [same(), same(), other(), same("final table rows")], [], [1, 2, 3], id="a_new_end_under_4_s_keeps_a_picture"
        ),
        pytest.param(
            [same(), same(), other(), same()], [], [1, 2], id="an_end_that_looks_different_with_no_new_words_keeps_none"
        ),
    ],
)
def test_a_picture_is_kept_for_each_stretch_where_something_new_is_shown(shown, said, kept):
    assert screen.pictures(frames_at(*shown), said) == kept


FOX = "brown fox jumps"


@pytest.mark.parametrize(
    "first, then, said, kept",
    [
        pytest.param(([], [0.0], SHARP), ([], [0.65], SHARP), [], [1], id="a_distance_of_0_65_looks_the_same"),
        pytest.param(([], [0.0], SHARP), ([], [0.66], SHARP), [], [0, 1], id="a_distance_of_0_66_looks_different"),
        pytest.param(same(), same(FOX), [{"start": 1.0, "end": 2.0, "text": FOX}], [1], id="said_2_s_before"),
        pytest.param(same(), same(FOX), [{"start": 1.0, "end": 1.9, "text": FOX}], [0, 1], id="said_2_1_s_before"),
        pytest.param(same(), same(FOX), [{"start": 6.0, "end": 7.0, "text": FOX}], [1], id="said_2_s_after"),
        pytest.param(same(), same(FOX), [{"start": 6.1, "end": 7.0, "text": FOX}], [0, 1], id="said_2_1_s_after"),
    ],
)
def test_the_rule_holds_at_its_edges(first, then, said, kept):
    shown = [screen.Shown("000000000.jpg", *first), screen.Shown("000004000.jpg", *then)]
    assert screen.pictures(shown, said) == kept


@pytest.mark.parametrize("distance, kept", [(0.65, [1, 2]), (0.66, [0, 2])])
def test_a_build_looks_the_same_up_to_a_distance_of_0_65(distance, kept):
    shown = frames_at(
        (["prompt waiting"], [0.0], SHARP),
        (["prompt waiting", "compiled three modules"], [distance], SHARP),
        ([], [5.0], SHARP),
    )
    assert screen.pictures(shown, []) == kept


@pytest.mark.parametrize(
    "later_s, kept",
    [
        pytest.param(3.9, [0, 1, 2], id="a_new_frame_3_9_s_on_is_4_s_sampled_a_video_frame_late"),
        pytest.param(3.8, [2], id="a_new_frame_3_8_s_on_is_too_soon"),
    ],
)
def test_a_stretch_lasts_at_least_4_s(later_s, kept):
    shown = [
        screen.Shown("000000000.jpg", *same()),
        screen.Shown(f"{round(later_s * 1000):09d}.jpg", *other()),
        screen.Shown("000020000.jpg", *same()),
    ]
    assert screen.pictures(shown, []) == kept


def test_a_blurred_frame_with_grain_is_less_sharp_than_a_sharp_one(tmp_path):
    stripes = Image.new("L", (720, 1280))
    stripes.putdata([255 if (x // 40) % 2 else 0 for _ in range(1280) for x in range(720)])
    grainy = Image.blend(stripes.filter(ImageFilter.GaussianBlur(8)), Image.effect_noise((720, 1280), 64), 0.2)
    stripes.save(tmp_path / "sharp.png")
    grainy.save(tmp_path / "grainy.png")
    assert screen._detail(tmp_path / "sharp.png") > screen._detail(tmp_path / "grainy.png")


def kept_frames(record):
    return [round((screen.start_of(frame) - 0.033) / 2) for frame in sorted(record.pictures.iterdir())]


@pytest.mark.parametrize(
    "count, other_from, must, apart",
    [
        pytest.param(40, None, {39}, 5, id="nothing_new_keeps_its_last_frame_and_7_more_spread_in_time"),
        pytest.param(20, 10, {9, 19}, 2, id="two_shots_keep_their_pictures_and_6_more_spread_in_time"),
        pytest.param(3, None, {0, 1, 2}, 1, id="a_video_of_8_frames_or_fewer_keeps_every_frame"),
    ],
)
def test_a_video_with_under_8_new_pictures_is_topped_up_to_8_spread_in_time(job, tools, count, other_from, must, apart):
    tools.frames = count
    if other_from is not None:
        tools.looks = dict.fromkeys(range(other_from, count), OTHER_LOOK)
    screen.stage(job, FILE, {}, "", printed=None)
    kept = kept_frames(job.record)
    assert len(kept) == min(8, count)
    assert must <= set(kept)
    assert min(b - a for a, b in itertools.pairwise(kept)) >= apart


def test_a_carousel_of_short_videos_is_topped_up_to_8_pictures_in_all_not_8_per_video():
    shown = [
        screen.Shown(f"item-{item}-{i * 2000:09d}.jpg", ["the same card"], SAME_LOOK, SHARP)
        for item in range(1, 7)
        for i in range(4)
    ]
    kept = screen._post_pictures(shown, {})
    assert len(kept) == 8
    assert {screen.item_of(Path(name)) for name in kept} == set(range(1, 7))


def test_each_video_of_a_post_tells_its_captions_by_its_own_speech(monkeypatch):
    monkeypatch.setattr(screen, "FEW_PICTURES", 1)
    caption = [[], [], ["the quick brown fox"]]
    shown = [
        screen.Shown(f"item-{item}-{i * 2000:09d}.jpg", lines, SAME_LOOK, SHARP)
        for item in (2, 3)
        for i, lines in enumerate(caption)
    ]
    said = {2: SAID_HERE}
    assert screen._post_pictures(shown, said) == [
        "item-2-000004000.jpg",
        "item-3-000002000.jpg",
        "item-3-000004000.jpg",
    ]


@pytest.mark.parametrize("confidence, kept", [(0.5, 8), (1.0, 10)])
def test_a_line_vision_is_unsure_of_does_not_make_a_new_picture(job, tools, confidence, kept):
    tools.frames = 20
    sure = [seen("Dennard scaling"), seen("transistors per chip")]
    unsure = {i: [seen(f"pxlbcz{i} qwrtv{i} zzkq{i}", confidence=confidence)] if i % 2 else [] for i in range(20)}
    tools.vision = {i: [*sure, *unsure[i]] for i in range(20)}
    assert screen.stage(job, FILE, {}, "", printed=None)["pictures_saved"] == kept


def test_a_video_read_beside_its_words_tells_its_new_text_from_the_speech_once_the_words_end(job, tools, monkeypatch):
    monkeypatch.setattr(screen, "FEW_PICTURES", 1)
    tools.frames = 20
    tools.vision = {3: [seen("the quick brown fox")]}
    beside = screen.Beside(job, FILE, {}, "")
    beside.language_known("en")
    assert tools.vision_read.wait(10)
    said = [{"start": at - 1, "end": at + 1, "text": "the quick brown fox"} for at in (6, 16, 26, 36)]
    spoken(job.record, segments=said)
    read = beside.take(hebrew=False)
    assert read is not None and read.summary["pictures_saved"] == 1


class Waited(threading.Event):
    def __init__(self):
        super().__init__()
        self.waits = 0

    def wait(self, timeout=None):
        self.waits += 1
        return super().wait(timeout)


def test_a_video_read_beside_its_words_waits_for_them_before_it_picks_its_pictures(job, tools):
    beside = screen.Beside(job, FILE, {}, "")
    beside._words_ended = words_ended = Waited()
    beside.language_known("en")
    assert beside.take(hebrew=False) is not None
    assert words_ended.waits == 1


def test_a_screen_read_called_off_beside_its_words_keeps_no_picture(job, tools):
    tools.frames = 5
    beside = screen.Beside(job, FILE, {}, "")
    beside.language_known("en")
    assert tools.vision_read.wait(10)
    beside.call_off()
    assert not job.record.staged_pictures.exists()


def test_a_hebrew_speech_records_pictures_follow_its_looks(job, tools, monkeypatch):
    monkeypatch.setattr(screen, "FEW_PICTURES", 1)
    spoken(job.record, "he")
    tools.frames, tools.surya = 10, [CAPTION]
    tools.looks = dict.fromkeys(range(5, 10), OTHER_LOOK)
    assert screen.stage(job, FILE, {}, "", printed=None)["pictures_saved"] == 2


def test_each_slide_is_kept_small_on_the_record(job, tools):
    tools.frames = 2
    tools.pictures = [Image.new("RGB", (1280, 720), "white"), Image.new("RGB", (1280, 720), "navy")]
    tools.vision = {0: [seen("first slide")], 1: [seen("second topic")]}
    assert screen.stage(job, FILE, {}, "", printed=None)["pictures_saved"] == 2
    kept = sorted(job.record.pictures.iterdir())
    assert [frame.name for frame in kept] == ["000000033.jpg", "000002033.jpg"]
    assert {Image.open(frame).size for frame in kept} == {(720, 405)}


def test_frames_over_the_cap_are_thinned_evenly(job, tools):
    job.record.settings = dataclasses.replace(job.settings, pictures_cap=2)
    tools.frames = 4
    tools.vision = {i: [seen(word)] for i, word in enumerate(["apples", "bridges", "carbon", "dolphins"])}
    assert screen.stage(job, FILE, {}, "", printed=None)["pictures_saved"] == 2
    assert [frame.name for frame in sorted(job.record.pictures.iterdir())] == ["000000033.jpg", "000004033.jpg"]


def test_with_keep_pictures_off_no_frame_is_kept_and_the_text_is_still_read(job, tools):
    job.record.settings = dataclasses.replace(job.settings, keep_pictures=False)
    tools.vision = {0: [seen("menu")]}
    summary = screen.stage(job, FILE, {}, "", printed=None)
    assert (summary["pictures_saved"], summary["frames_kept"]) == (0, 1)
    assert not job.record.pictures.exists()


def said_in(lang):
    return {
        "source": "whisper",
        "model": "ggml-model.bin",
        "lang": lang,
        "lang_from": "detected",
        "lines": [{"start": 0.0, "end": 4.0, "text": "hello"}],
        "garbled_chars": 0,
        "peak_footprint_mb": 1,
        "speech_s": 4.0,
        "language_p": 0.9,
        "confidence": 0.9,
    }


@pytest.fixture
def talk(job, tools, tmp_path):
    clip = tmp_path / "talk.mp4"
    clip.write_bytes(b"video")
    job.record.update(source={"kind": "file", "ref": str(clip)})
    tools.duration = 1200.0
    return Source("abc", "file", str(clip))


def chunks_heard(monkeypatch, heard):
    monkeypatch.setattr(
        "unreel.model.words.whisper_chunk",
        lambda job, media, scratch, start, end, lang, language_known: heard(int(start) // 600, language_known),
    )


@pytest.mark.parametrize(
    "lang, duration",
    [(None, 60.0), (None, 1200.0), ("en", 60.0)],
    ids=["english_named_in_the_log_of_its_one_chunk", "english_named_in_the_log_of_chunk_0_of_2", "english_given"],
)
def test_an_english_video_reads_its_screen_beside_its_first_chunk_and_saves_it_after_the_words(
    job, tools, talk, monkeypatch, lang, duration
):
    job.record.update(lang=lang)
    tools.duration = duration
    tools.frames = 2
    tools.vision = {0: [seen("menu")], 1: [seen("menu"), seen("price 45")]}
    during = []

    def heard(index, language_known):
        if index == 0:
            if lang is None:
                assert tools.names() == ["ffprobe"]
                language_known("en")
            assert tools.vision_read.wait(10)
            status = job.record.status()
            screen_saved = (status.get("screen"), job.record.screen_file.exists(), job.record.pictures.exists())
            during.append((status["stage"], *screen_saved))
        return said_in("en")

    chunks_heard(monkeypatch, heard)
    _pipeline(job, talk)
    assert during == [("words", None, False, False)]
    assert tools.vision_folders == ["batch"]
    assert screen_rows(job.record) == [
        {"start": 0.033, "text": "menu", "ocr": "apple-vision"},
        {"start": 2.033, "text": "price 45", "ocr": "apple-vision"},
    ]
    assert (job.record.status()["state"], job.record.status()["screen"]["frames_kept"]) == ("done", 2)
    assert [picture.name for picture in sorted(job.record.pictures.iterdir())] == ["000000033.jpg", "000002033.jpg"]
    assert len(events(job.record, "screen_beside")) == 1


@pytest.mark.parametrize("named, read_after_the_words", [("he", ["looks of frames", "frames2x"]), ("fr", ["frames"])])
def test_a_video_whose_first_chunk_is_named_other_than_english_reads_its_screen_only_after_the_words(
    job, tools, talk, monkeypatch, named, read_after_the_words
):
    during = []

    def heard(index, language_known):
        if index == 0:
            language_known(named)
        during.append(tools.names())
        return said_in(named)

    chunks_heard(monkeypatch, heard)
    _pipeline(job, talk)
    assert during == [["ffprobe"], ["ffprobe"]]
    assert tools.vision_folders == read_after_the_words
    assert events(job.record, "screen_beside") == []


def test_a_later_hebrew_chunk_drops_the_screen_read_beside_it_and_reads_it_the_hebrew_way_after_the_words(
    job, tools, talk, monkeypatch
):
    tools.surya = [CAPTION]
    tools.vision = {0: [seen("Opening hours", box=(100, 100, 500, 150))]}

    def heard(index, language_known):
        if index == 0:
            language_known("en")
            return said_in("en")
        assert tools.vision_read.wait(10)
        return said_in("he")

    chunks_heard(monkeypatch, heard)
    _pipeline(job, talk)
    beside_the_words = ["ffprobe", "ffmpeg", "unreel-ocr"]
    hebrew_after_them = ["ffprobe", "ffmpeg", "unreel-ocr", "surya", "ffmpeg", "unreel-ocr"]
    assert tools.names() == ["ffprobe", *beside_the_words, *hebrew_after_them]
    assert tools.vision_folders == ["batch", "looks of frames", "frames2x"]
    assert screen_rows(job.record) == [
        {"start": 0.033, "text": "שלום לכולם", "ocr": "surya-2.5", "model": SURYA_NAME},
        {"start": 0.033, "text": "Opening hours", "ocr": "apple-vision"},
    ]
    assert job.record.status()["screen"]["ocr"] == "surya-2.5+apple-vision"


def test_a_words_failure_kills_the_screen_tool_beside_them_and_fails_with_the_words_reason(
    job, tools, talk, monkeypatch, tmp_path
):
    def run(self, cmd, log, *args, **kwargs):
        if Path(cmd[0]) == job.settings.ocr_tool:
            return REAL_RUN(self, [sys.executable, "-c", "import time; time.sleep(60)"], log)
        return tools.run(cmd, log, *args, **kwargs)

    monkeypatch.setattr(Job, "run", run)
    job.turn_fd = os.open(tmp_path / "lock", os.O_CREAT | os.O_WRONLY)
    vision = []

    def heard(index, language_known):
        language_known("en")
        deadline = time.monotonic() + 10
        while not machine.child_file(1).exists():
            assert time.monotonic() < deadline, "the screen tool never started beside the words"
            time.sleep(0.05)
        vision.append(read_json(machine.child_file(1))["pid"])
        raise Failure("whisper_error", "whisper-cli exited with 1")

    chunks_heard(monkeypatch, heard)
    with pytest.raises(Failure) as caught:
        _pipeline(job, talk)
    os.close(job.turn_fd)
    assert (caught.value.reason, caught.value.detail) == ("whisper_error", "whisper-cli exited with 1")
    assert _start_time(vision[0]) is None
    assert not machine.child_file(1).exists()
    assert job.record.status().get("screen") is None
    assert not job.record.screen_file.exists()


def test_a_screen_failure_beside_the_words_waits_for_them_then_fails_with_its_own_reason(job, tools, talk, monkeypatch):
    tools.vision_skips = 1

    def heard(index, language_known):
        if index == 0:
            language_known("en")
            assert tools.vision_read.wait(10)
        return said_in("en")

    chunks_heard(monkeypatch, heard)
    with pytest.raises(Failure) as caught:
        _pipeline(job, talk)
    assert (caught.value.reason, caught.value.detail) == ("ocr_error", "read 0 of 1 frames")
    assert [chunk["index"] for chunk in words.load_chunks(job.record)] == [0, 1]


def test_once_the_words_end_the_screen_beside_them_reads_the_frames_left_in_one_go(job, tools, talk, monkeypatch):
    tools.duration, tools.frames = 60.0, 12
    real_vision, words_ended = screen._vision, []

    def vision(job, frames, count, ended, *, looks):
        words_ended.append(ended)
        return real_vision(job, frames, count, ended, looks=looks)

    first_read = threading.Event()
    read_at_once = []

    def run(self, cmd, log, *args, **kwargs):
        if Path(cmd[0]) == job.settings.ocr_tool:
            read_at_once.append(len(list(Path(cmd[-1]).glob("*.jpg"))))
            first_read.set()
            assert words_ended[0].wait(10)
        return tools.run(cmd, log, *args, **kwargs)

    def heard(index, language_known):
        language_known("en")
        assert first_read.wait(10)
        return said_in("en")

    monkeypatch.setattr(screen, "_vision", vision)
    monkeypatch.setattr(Job, "run", run)
    chunks_heard(monkeypatch, heard)
    _pipeline(job, talk)
    assert read_at_once == [5, 7]
    assert job.record.status()["screen"]["frames_sampled"] == 12


def test_vision_beside_the_words_reads_5_frames_at_a_time_then_all_the_rest_at_once_after_them(job, monkeypatch):
    frames = job.record.scratch / "frames"
    frames.mkdir()
    names = [f"{i * 5000:09d}.jpg" for i in range(17)]
    for name in names:
        (frames / name).write_text(f"slide {name}")
    words_ended = threading.Event()
    read_at_once = []

    def vision(self, cmd, log, *args, **kwargs):
        read = sorted(Path(cmd[-1]).glob("*.jpg"))
        read_at_once.append(len(read))
        if len(read_at_once) == 2:
            words_ended.set()
        return Result(0, jsonl({"file": f.name, "lines": [seen(f.read_text())]} for f in read), "", len(read) * MB)

    monkeypatch.setattr(Job, "run", vision)
    beside = screen._vision(job, frames, 17, words_ended, looks=True)
    after = screen._vision(job, frames, 17, None, looks=True)
    assert beside[0] == after[0] == {name: {"file": name, "lines": [seen(f"slide {name}")]} for name in names}
    assert read_at_once == [5, 5, 7, 17]
    assert (beside[1], after[1]) == (7 * MB, 17 * MB)


def picture(kind):
    out = io.BytesIO()
    Image.new("RGB", (8, 8)).save(out, format=kind)
    return out.getvalue()


def png():
    return picture("PNG")


@pytest.mark.parametrize(
    "made, name, kind",
    [
        (picture("JPEG"), "clip.mp4", "image"),
        (picture("PNG"), "clip.mp4", "image"),
        (picture("WEBP"), "clip.mp4", "image"),
        (picture("GIF"), "card.png", None),
        (picture("TIFF"), "card.png", None),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", "sound.webp", None),
        (picture("PDF"), "clip.mp4", "pdf"),
    ],
    ids=["jpeg", "png", "webp", "gif", "tiff", "riff_wave", "pdf"],
)
def test_a_file_is_an_image_or_a_pdf_by_its_bytes_whatever_its_name(tmp_path, made, name, kind):
    file = tmp_path / name
    file.write_bytes(made)
    assert screen.printed(file) == (None if kind is None else screen.Printed(file, kind))


def test_an_image_file_is_one_item_read_and_kept_as_a_picture_and_stays_where_it_was(job, tools, tmp_path):
    card = tmp_path / "card.png"
    card.write_bytes(png())
    source = Source("abc", "file", str(card))
    job.record.update(source={"kind": "file", "ref": str(card)})
    tools.vision = {0: [seen("COUNTS 3817 GULLS")]}
    _pipeline(job, source)
    record = job.record
    assert (record.status()["state"], record.status()["gaps"]) == ("done", ["no audio track: an image"])
    assert screen_rows(record) == [{"item": 1, "text": "COUNTS 3817 GULLS", "ocr": "apple-vision"}]
    assert [picture.name for picture in record.pictures.iterdir()] == ["item-1.jpg"]
    assert read_json(record.metadata_file)["source_type"] == "file"
    assert "ffprobe" not in tools.names()
    assert card.read_bytes() == png()


DIRECT = {"direct": True, "ext": "unknown_video", "webpage_url": "https://example.com/a", "title": "a"}


def test_a_direct_link_whose_bytes_are_no_image_is_a_video(job, tools, monkeypatch):
    (job.record.scratch / "info.json").write_text(json.dumps(DIRECT))
    job.record.update(source={"kind": "url", "ref": LINK.ref})
    spoken(job.record)
    monkeypatch.setattr("unreel.model.words.transcribe", lambda *_: None)
    tools.downloaded = b"video"
    _pipeline(job, LINK)
    assert job.record.status()["state"] == "done"
    assert read_json(job.record.metadata_file)["source_type"] == "video"


def test_an_image_link_downloads_once_and_is_read_as_one_item(job, tools):
    (job.record.scratch / "info.json").write_text(json.dumps(DIRECT))
    job.record.update(source={"kind": "url", "ref": LINK.ref})
    tools.downloaded = png()
    tools.vision = {0: [seen("COUNTS 3817 GULLS")]}
    _pipeline(job, LINK)
    assert job.record.status()["gaps"] == ["no audio track: an image"]
    assert read_json(job.record.metadata_file)["source_type"] == "image"
    assert screen_rows(job.record) == [{"item": 1, "text": "COUNTS 3817 GULLS", "ocr": "apple-vision"}]
    assert tools.names().count("yt-dlp") == 1


@pytest.mark.parametrize(
    "found",
    [WITH_VIDEO, {"webpage_url": LINK.ref}, {**DIRECT, "formats": [{"vcodec": "avc1"}]}],
    ids=["not_direct", "not_direct_no_formats", "named_video"],
)
def test_a_link_that_is_not_a_bare_direct_link_is_not_downloaded_to_tell_an_image(job, tools, found):
    assert screen.direct_printed(job, found) is None
    assert tools.names() == []


def test_a_direct_link_is_named_in_its_metadata_before_its_download(job, tools):
    (job.record.scratch / "info.json").write_text(json.dumps(DIRECT))
    job.record.update(source={"kind": "url", "ref": LINK.ref})
    tools.download_error = "ERROR: File is larger than max-filesize"
    with pytest.raises(Failure, match="max-filesize"):
        _pipeline(job, LINK)
    assert read_json(job.record.metadata_file)["title"] == "a"


WHITELIST_REFUSED = "[in#0 @ 0x8b7018000] Format not on whitelist 'jpeg_pipe,png_pipe,webp_pipe'\n"


def test_an_animated_image_is_unsupported_not_unreadable(job, tools, tmp_path):
    card = tmp_path / "card.png"
    card.write_bytes(png())
    tools.convert_error = WHITELIST_REFUSED
    with pytest.raises(Failure) as caught:
        screen.stage(job, Source("abc", "file", str(card)), {}, "", printed=screen.Printed(card, "image"))
    assert (caught.value.reason, "animated" in caught.value.detail) == ("unsupported", True)


def progress_at_ocr(job, tools, monkeypatch):
    seen_progress = []

    def run(cmd, *args, **kwargs):
        if Path(cmd[0]) == job.settings.ocr_tool:
            seen_progress.append(job.record.status()["progress"])
        return tools.run(cmd, *args, **kwargs)

    monkeypatch.setattr(Job, "run", staticmethod(run))
    return seen_progress


def test_a_post_waits_for_setup_when_the_vision_tool_is_from_another_source(job, tools, monkeypatch):
    found = {"_type": "playlist", "webpage_url": "https://www.instagram.com/p/AAAAAAAAAAA/", "entries": [{}]}
    (job.record.scratch / "info.json").write_text(json.dumps(found))
    ocr_swift_changed(monkeypatch)
    with pytest.raises(Failure) as caught:
        screen.stage(job, LINK, found, "", printed=None)
    assert (caught.value.reason, tools.names()) == ("not_set_up", [])


def test_a_carousel_reads_each_item_and_logs_the_largest_size_each_offered(job, tools, monkeypatch):
    sizes: list[list[int | None]] = [[640, None, 1080], [720]]
    entries = [{"thumbnails": [{"url": f"https://a.example/{w}", "width": w} for w in item]} for item in sizes]
    entries.append({})
    found = {"_type": "playlist", "webpage_url": "https://www.instagram.com/p/AAAAAAAAAAA/", "entries": entries}
    (job.record.scratch / "info.json").write_text(json.dumps(found))
    tools.frames = 3
    tools.vision = {0: [seen("one")], 1: [seen("two")]}
    progress = progress_at_ocr(job, tools, monkeypatch)
    screen.stage(job, LINK, found, "", printed=None)
    assert screen_rows(job.record) == [
        {"item": 1, "text": "one", "ocr": "apple-vision"},
        {"item": 2, "text": "two", "ocr": "apple-vision"},
    ]
    (event,) = events(job.record, "frames")
    assert event["largest_offered_px"] == [1080, 720, 0]
    assert progress == ["reading 3 items"]


def test_an_image_waits_for_headroom_then_is_read_once(job, tools, monkeypatch, tmp_path):
    card = tmp_path / "card.png"
    card.write_bytes(png())
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: tools.ran.append(("headroom", None, None)))
    progress = progress_at_ocr(job, tools, monkeypatch)
    screen.stage(job, Source("abc", "file", str(card)), {}, "", printed=screen.Printed(card, "image"))
    assert tools.names() == ["headroom", "ffmpeg", "unreel-ocr"]
    assert progress == ["reading 1 items"]


def test_an_image_waits_for_setup_when_the_vision_tool_is_from_another_source(job, tools, tmp_path, monkeypatch):
    card = tmp_path / "card.png"
    card.write_bytes(png())
    ocr_swift_changed(monkeypatch)
    with pytest.raises(Failure) as caught:
        screen.stage(job, Source("abc", "file", str(card)), {}, "", printed=screen.Printed(card, "image"))
    assert caught.value.reason == "not_set_up"


def read_pdf(job, tmp_path, pages):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, pages)
    job.record.update(source={"kind": "file", "ref": str(paper)})
    _pipeline(job, Source("abc", "file", str(paper)))
    return paper


TYPED = "a typed page of its own text"
LONG = "the long last page of the report"


def test_a_pdf_with_its_own_text_is_read_from_it_with_no_ocr_and_keeps_no_picture(job, tools, tmp_path, monkeypatch):
    ocr_swift_changed(monkeypatch)
    read_pdf(job, tmp_path, [["QUARTERLY REPORT 4729", "second line"], [LONG]])
    record = job.record
    assert (record.status()["state"], record.status()["gaps"]) == ("done", ["no audio track: a PDF"])
    assert screen_rows(record) == [
        {"item": 1, "text": "QUARTERLY REPORT 4729\nsecond line", "ocr": "text-layer"},
        {"item": 2, "text": LONG, "ocr": "text-layer"},
    ]
    assert tools.names() == ["pdf"]
    assert not record.pictures.exists()
    summary = read_json(record.metadata_file)["screen"]
    assert (summary["ocr"], summary["frames_sampled"], summary["frames_kept"]) == ("text-layer", 2, 2)


def test_only_a_scanned_page_of_a_pdf_is_read_by_the_ocr_and_kept_as_its_picture(job, tools, tmp_path, monkeypatch):
    tools.vision = {0: [seen("SCANNED 42")]}
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: tools.ran.append(("headroom", None, None)))
    progress = progress_at_ocr(job, tools, monkeypatch)
    read_pdf(job, tmp_path, [[TYPED], None])
    assert tools.names() == ["headroom", "headroom", "pdf", "unreel-ocr"]
    assert progress == ["reading 2 pages, 1 by the OCR"]
    (event,) = events(job.record, "frames")
    assert (event["sampled"], event["scanned"]) == (2, 1)
    record = job.record
    assert screen_rows(record) == [
        {"item": 1, "text": TYPED, "ocr": "text-layer"},
        {"item": 2, "text": "SCANNED 42", "ocr": "apple-vision"},
    ]
    assert [picture.name for picture in record.pictures.iterdir()] == ["item-2.jpg"]
    with Image.open(record.pictures / "item-2.jpg") as kept:
        assert min(kept.size) == screen.KEPT_SIDE * 200 // 300
    assert read_json(record.metadata_file)["screen"]["ocr"] == "text-layer+apple-vision"


def test_a_frame_left_from_an_earlier_read_is_not_read_again(job, tools, tmp_path):
    frames = job.record.scratch / "frames"
    frames.mkdir(parents=True)
    tool.frame(frames / "item-9.jpg", "stale")
    tools.frames = 5
    tools.vision = {0: [seen("SCANNED 42")], 1: [seen("STALE 9")]}
    read_pdf(job, tmp_path, [None])
    assert [row["item"] for row in screen_rows(job.record)] == [1]
    assert [picture.name for picture in job.record.pictures.iterdir()] == ["item-1.jpg"]


@pytest.mark.parametrize(
    "with_hebrew, ran, ocr, gaps",
    [
        (True, ["unreel-ocr", "surya", "ffmpeg", "unreel-ocr"], "text-layer+surya-2.5+apple-vision", []),
        (False, ["unreel-ocr"], "text-layer+apple-vision", ["the pages' own text has Hebrew letters"]),
    ],
    ids=["hebrew_on", "hebrew_off"],
)
def test_hebrew_in_a_pages_own_text_has_surya_read_the_scanned_pages_or_is_named_as_why_not(
    job, tools, tmp_path, monkeypatch, with_hebrew, ran, ocr, gaps
):
    job.record.settings = dataclasses.replace(job.settings, with_hebrew=with_hebrew)
    tools.surya = [CAPTION]
    real = tools.run

    def run(cmd, *args, **kwargs):
        if "unreel.model.pdf" not in cmd:
            return real(cmd, *args, **kwargs)
        tool.frame(Path(f"{cmd[cmd.index('unreel.model.pdf') + 2]}2.jpg"), "scan")
        return Result(
            0, json.dumps({"pages": 2, "characters": 31, "lines": [["שלום לכולם וברוכים הבאים לשיעור"], []]}), "", 0
        )

    monkeypatch.setattr(Job, "run", staticmethod(run))
    read_pdf(job, tmp_path, [None, None])
    assert tools.names() == ran
    assert read_json(job.record.metadata_file)["screen"]["ocr"] == ocr
    assert job.record.status()["gaps"] == ["no audio track: a PDF", *map(hebrew_off_gap, gaps)]


def test_a_scanned_page_is_rendered_with_its_shorter_side_at_screen_max_side(job, tools, tmp_path, monkeypatch):
    sizes: list[tuple[int, int]] = []
    real = tools.run

    def run(cmd, *args, **kwargs):
        if Path(cmd[0]) == job.settings.ocr_tool:
            sizes.extend(Image.open(frame).size for frame in sorted(Path(cmd[-1]).glob("*.jpg")))
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(Job, "run", staticmethod(run))
    read_pdf(job, tmp_path, [None])
    assert sizes == [(job.settings.screen_max_side, job.settings.screen_max_side * 300 // 200)]
    assert read_json(job.record.metadata_file)["screen"]["ocr"] == "apple-vision"


def test_a_scanned_pdf_waits_for_setup_when_the_vision_tool_is_from_another_source(job, tools, tmp_path, monkeypatch):
    ocr_swift_changed(monkeypatch)
    with pytest.raises(Failure) as caught:
        read_pdf(job, tmp_path, [None])
    assert caught.value.reason == "not_set_up"


BOTH = len(TYPED) + len(LONG)
PDF_LIMITS = [
    ("PDF_MAX_PAGES", 2, "the PDF has 2 pages, over the 1 unreel reads"),
    ("PDF_MAX_CHARACTERS", BOTH, f"the PDF's text is over the {BOTH - 1:,} characters unreel reads"),
]


@pytest.mark.parametrize("most, at, _", PDF_LIMITS, ids=["pages", "characters"])
def test_a_pdf_at_the_most_pages_or_characters_is_read(job, tools, tmp_path, monkeypatch, most, at, _):
    monkeypatch.setattr(screen, most, at)
    read_pdf(job, tmp_path, [[TYPED], [LONG]])
    assert job.record.status()["state"] == "done"


@pytest.mark.parametrize("most, at, detail", PDF_LIMITS, ids=["pages", "characters"])
def test_a_pdf_one_over_the_most_pages_or_characters_is_too_large(job, tools, tmp_path, monkeypatch, most, at, detail):
    monkeypatch.setattr(screen, most, at - 1)
    with pytest.raises(Failure) as caught:
        read_pdf(job, tmp_path, [[TYPED], [LONG]])
    assert (caught.value.reason, caught.value.detail) == ("too_large", detail)


def test_a_pdf_that_does_not_open_is_unreadable(job, tools, tmp_path):
    paper = tmp_path / "paper.pdf"
    paper.write_bytes(b"%PDF-1.4\nnot a pdf at all")
    with pytest.raises(Failure) as caught:
        screen.stage(job, Source("abc", "file", str(paper)), {}, "", printed=screen.Printed(paper, "pdf"))
    assert caught.value.reason == "unreadable_media"


def test_a_direct_link_to_a_pdf_is_a_pdf_record(job, tools, tmp_path):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [[TYPED]])
    (job.record.scratch / "info.json").write_text(json.dumps(DIRECT))
    job.record.update(source={"kind": "url", "ref": LINK.ref})
    tools.downloaded = paper.read_bytes()
    _pipeline(job, LINK)
    assert job.record.status()["gaps"] == ["no audio track: a PDF"]
    assert read_json(job.record.metadata_file)["source_type"] == "pdf"
    assert screen_rows(job.record) == [{"item": 1, "text": TYPED, "ocr": "text-layer"}]


def test_the_pdf_reader_prints_each_pages_own_text_and_renders_only_a_page_with_none(tmp_path, capsys):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [[TYPED, "a"], None])
    pdf.main(paper, str(tmp_path / "item-"), 300, 2, limits.PDF_MAX_CHARACTERS)
    assert json.loads(capsys.readouterr().out) == {
        "pages": 2,
        "characters": len(TYPED) + 1,
        "lines": [[TYPED, "a"], []],
    }
    assert [frame.name for frame in tmp_path.glob("*.jpg")] == ["item-2.jpg"]


def test_the_pdf_reader_caps_the_longer_side_of_an_odd_page(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pdf, "LONGEST_SIDE", 600)
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [None])
    pdf.main(paper, str(tmp_path / "item-"), 1000, 1, limits.PDF_MAX_CHARACTERS)
    with Image.open(tmp_path / "item-1.jpg") as rendered:
        assert rendered.size == (400, 600)


def test_the_pdf_reader_gives_only_the_count_when_it_is_over_the_most(tmp_path, capsys):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [None, None])
    pdf.main(paper, str(tmp_path / "item-"), 300, 1, limits.PDF_MAX_CHARACTERS)
    assert json.loads(capsys.readouterr().out) == {"pages": 2, "characters": 0, "lines": []}
    assert list(tmp_path.glob("*.jpg")) == []


def test_the_pdf_reader_leaves_out_the_page_whose_text_passes_the_most_characters(tmp_path, capsys):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [[TYPED], [LONG], [TYPED]])
    pdf.main(paper, str(tmp_path / "item-"), 300, 3, len(TYPED))
    assert json.loads(capsys.readouterr().out) == {"pages": 3, "characters": len(TYPED) + len(LONG), "lines": [[TYPED]]}


def test_a_page_is_read_from_its_own_text_from_20_letters_or_digits(tmp_path, capsys):
    paper = tmp_path / "paper.pdf"
    tool.pdf(paper, [["0123456789 abcdefghij"], ["0123456789 abcdefghi"]])
    pdf.main(paper, str(tmp_path / "item-"), 300, 2, limits.PDF_MAX_CHARACTERS)
    assert json.loads(capsys.readouterr().out)["lines"] == [["0123456789 abcdefghij"], []]
    assert [frame.name for frame in tmp_path.glob("*.jpg")] == ["item-2.jpg"]
