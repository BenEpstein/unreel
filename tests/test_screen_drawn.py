import contextlib
import hashlib
import json
import math
import os
import platform
import subprocess
import tempfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from unreel.model import screen
from unreel.settings import OCR_BUILD, OCR_SOURCE

HEBREW_FONT = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
BUILDS = Path(tempfile.gettempdir()) / "unreel-ocr-tests"


@pytest.fixture(scope="session")
def vision_tool():
    """One build per source and compiler, never replaced: macOS checks a new program for seconds when it first runs."""
    compiler = subprocess.run(["swiftc", "--version"], check=True, capture_output=True, text=True).stdout
    tool = BUILDS / hashlib.sha256(f"{OCR_BUILD}\n{compiler}".encode()).hexdigest()
    if not tool.exists():
        BUILDS.mkdir(exist_ok=True)
        mine = tool.with_name(f"{tool.name}.{os.getpid()}")
        subprocess.run(["swiftc", "-O", "-o", mine, OCR_SOURCE], check=True, capture_output=True)
        with contextlib.suppress(FileExistsError):
            os.link(mine, tool)
        mine.unlink()
    return tool


def vision_read(tool, frames):
    rows = [json.loads(line) for line in subprocess.check_output([tool, "--text", frames], text=True).splitlines()]
    return {row["file"]: row["lines"] for row in rows}


def test_vision_gives_each_frame_a_look_that_tells_a_new_picture_from_the_same_one(tmp_path, vision_tool):
    frames = tmp_path / "frames"
    frames.mkdir()
    slide = Image.new("RGB", (1280, 720), "white")
    ImageDraw.Draw(slide).text(
        (80, 300), "Fresh bread every day", fill="black", font=ImageFont.truetype(HEBREW_FONT, 72)
    )
    slide.save(frames / "000000000.jpg")
    slide.save(frames / "000002000.jpg")
    Image.new("RGB", (1280, 720), "navy").save(frames / "000004000.jpg")
    rows = [
        json.loads(line) for line in subprocess.check_output([vision_tool, "--looks", frames], text=True).splitlines()
    ]
    assert all(sorted(row) == ["file", "look"] for row in rows)
    first, again, navy = (screen._look(row) for row in rows)
    assert math.dist(first, again) == 0
    assert math.dist(first, navy) > screen.LOOKS_DIFFERENT


def test_vision_refuses_a_call_that_asks_for_nothing(tmp_path, vision_tool):
    done = subprocess.run([vision_tool, tmp_path], capture_output=True, text=True)
    assert (done.returncode, done.stderr.startswith("usage: unreel-ocr")) == (1, True)


def test_a_drawn_hebrew_caption_over_an_english_slide_keeps_both(tmp_path, vision_tool):
    frames = tmp_path / "frames"
    frames.mkdir()
    slide = Image.new("RGB", (720, 1280), "white")
    draw = ImageDraw.Draw(slide)
    draw.text(
        (60, 120),
        "Baking at home",
        fill="black",
        font=ImageFont.truetype(HEBREW_FONT, 64, layout_engine=ImageFont.Layout.BASIC),
    )
    draw.text(
        (60, 260),
        "Fresh bread every day",
        fill="black",
        font=ImageFont.truetype(HEBREW_FONT, 44, layout_engine=ImageFont.Layout.BASIC),
    )
    draw.rectangle((0, 1000, 720, 1140), fill="yellow")
    # Pillow without raqm lays letters out left to right, so the caption is written reversed to read right to left.
    draw.text(
        (80, 1020),
        "לחם טרי בכל בוקר"[::-1],
        fill="black",
        font=ImageFont.truetype(HEBREW_FONT, 56, layout_engine=ImageFont.Layout.BASIC),
    )
    slide.save(frames / "000000000.jpg", quality=95)
    (lines,) = vision_read(vision_tool, frames).values()
    surya_saw: list[screen.SuryaBlock] = [{"box": [0, 781, 1000, 891], "lines": ["לחם טרי בכל בוקר"]}]
    assert [text for text, _ in screen.merge(lines, surya_saw)] == [
        "לחם טרי בכל בוקר",
        "Baking at home",
        "Fresh bread every day",
    ]


HEBREW_UI = "/System/Library/Fonts/ArialHB.ttc"
HEBREW_BOLD = "/System/Library/Fonts/SFHebrew.ttf"
LATIN = "/System/Library/Fonts/Helvetica.ttc"
SLIDE, REEL = (1280, 720), (720, 1280)
# screen.HEBREW_LOOKALIKES is what Vision reads Hebrew as on macOS 26. macOS 15 reads these stills' lines in mixed
# case, as no mark, so a silent Hebrew slide or chat goes to Vision alone there: an open gap below macOS 26.
MARKED_FROM_MACOS_26 = pytest.mark.skipif(
    int(platform.mac_ver()[0].split(".")[0]) < 26, reason="Vision before macOS 26 reads this Hebrew in mixed case"
)


def still(size, background, lines):
    picture = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(picture)
    for font, px, (x, y), text, colour in lines:
        rtl = bool(screen.HEBREW_LETTERS.search(text))
        # Pillow without raqm lays letters out left to right, so Hebrew is written reversed to read right to left.
        draw.text(
            (x, y),
            text[::-1] if rtl else text,
            font=ImageFont.truetype(font, px),
            fill=colour,
            anchor="ra" if rtl else "la",
            stroke_width=3 if colour == "white" else 0,
            stroke_fill="black",
        )
    return picture


STILLS = {
    "he-slide": (
        SLIDE,
        "white",
        [
            (HEBREW_UI, 64, (1220, 60), "מבוא לרשתות נוירונים", "black"),
            (HEBREW_UI, 44, (1220, 200), "שכבה נסתרת מחשבת סכום משוקלל", "black"),
            (HEBREW_UI, 44, (1220, 310), "פונקציית הפעלה מוסיפה אי ליניאריות", "black"),
        ],
    ),
    "he-caption": (
        REEL,
        (70, 90, 120),
        [
            (HEBREW_BOLD, 60, (680, 200), "שלושה דברים שלא ידעתם", "white"),
            (HEBREW_BOLD, 52, (680, 1000), "על הבינה המלאכותית", "white"),
        ],
    ),
    "he-chat": (
        REEL,
        (20, 20, 24),
        [
            (HEBREW_UI, 40, (680, 150 + 160 * i), text, "white")
            for i, text in enumerate(
                ["מה קורה, מתי נפגשים?", "אני בדרך, עוד עשר דקות", "תביא את המחשב בבקשה", "סגור, נתראה בכניסה"]
            )
        ],
    ),
    "en-slide": (
        SLIDE,
        "white",
        [
            (LATIN, 64, (60, 60), "Introduction to Neural Networks", "black"),
            (LATIN, 44, (60, 200), "A hidden layer computes a weighted sum", "black"),
            (LATIN, 44, (60, 310), "The activation adds non linearity", "black"),
        ],
    ),
    "en-caption": (
        REEL,
        (70, 90, 120),
        [
            (LATIN, 60, (60, 200), "Three things you", "white"),
            (LATIN, 60, (60, 280), "did not know", "white"),
            (LATIN, 52, (60, 1000), "about AI agents", "white"),
        ],
    ),
    "no-text": (REEL, (120, 140, 90), []),
    "mixed-slide": (
        SLIDE,
        (240, 244, 250),
        [
            (LATIN, 60, (60, 60), "Kubernetes Pod Lifecycle", "black"),
            (LATIN, 40, (60, 180), "Pending, Running, Succeeded", "black"),
            (HEBREW_UI, 40, (1220, 400), "הרצאה שלוש, מערכות מבוזרות", "black"),
        ],
    ),
    "mixed-caption": (
        REEL,
        (70, 90, 120),
        [
            (LATIN, 60, (60, 200), "Morning routine", "white"),
            (HEBREW_BOLD, 52, (680, 1000), "קפה לפני הכל", "white"),
        ],
    ),
}


@pytest.mark.parametrize(
    "shown, hebrew",
    [
        pytest.param(["he-slide", "he-chat"], "marks", marks=MARKED_FROM_MACOS_26),
        (["he-caption", "no-text", "he-caption"], "marks"),
        pytest.param(["he-chat"], "marks", marks=MARKED_FROM_MACOS_26),
        (["mixed-slide", "en-slide", "mixed-slide"], "marks"),
        (["mixed-caption", "en-caption", "mixed-caption"], "marks"),
        (["en-slide", "en-caption", "no-text", "en-slide"], None),
    ],
    ids=["hebrew_slides", "hebrew_reel", "one_hebrew_post_image", "mixed_slides", "mixed_reel", "english"],
)
def test_vision_on_drawn_stills_sends_hebrew_to_surya_and_english_to_vision_alone(tmp_path, vision_tool, shown, hebrew):
    frames = tmp_path / "frames"
    frames.mkdir()
    for i, name in enumerate(shown):
        still(*STILLS[name]).save(frames / f"{i * 2000:09d}.jpg", quality=92)
    read = vision_read(vision_tool, frames)
    assert screen.hebrew_seen([read[name] for name in sorted(read)], "") == hebrew
