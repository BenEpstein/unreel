"""ffprobe, ffmpeg, whisper-cli and unreel-ocr for the fast tests.

The media is made: a JSON file that says how long it lasts, what is said when and what the screen shows when. The fake
tools read it and answer as the real ones do, and whisper-cli logs the model it was asked for. A test can make a tool
odd: it fails, holds until the test releases it, or eats memory until the guard ends it.

Each call of a fake tool is a new process, so PIL and pypdfium2 load only in the calls that use them.
"""

import base64
import io
import json
import os
import re
import shutil
import struct
import sys
import time
from array import array
from pathlib import Path
from typing import Literal, TypedDict

ASKED = "models.jsonl"
ODD = "odd.json"
RELEASE = "release"
EATEN_MB = 600
# A held tool the test never releases ends on its own, so none outlives a test whose stop failed.
HELD_S = 120
# A valid 64x36 gray JPEG; frame() inserts a standard COM (0xFFFE) segment so fake ffmpeg/ocr skip importing PIL.
GRAY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0"
    "Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjL/wAARCAAkAEADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQID"
    "AAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlq"
    "c3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3"
    "+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEI"
    "FEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImK"
    "kpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigD/2Q=="
)

Odd = Literal["fails", "holds", "eats memory"]


class Made(TypedDict):
    duration: float
    video: bool
    audio: bool
    lang: str
    said: list[tuple[float, float, str]]
    screen: list[tuple[float, float, str]]


class Cut(Made):
    cut: tuple[float, float]


def made(path: str | Path) -> Made:
    media: Made = json.loads(Path(path).read_text())
    return media


def after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def ffprobe(args: list[str]) -> None:
    media = made(args[-1])
    kinds = [kind for kind in ("audio", "video") if media[kind]]
    streams = [{"codec_type": kind, "disposition": {"attached_pic": 0}} for kind in kinds]
    print(
        json.dumps({"format": {"format_name": "mov,mp4,m4a", "duration": str(media["duration"])}, "streams": streams})
    )


def frame(file: Path, text: str) -> None:
    comment = text.encode()
    file.write_bytes(GRAY_JPEG[:2] + b"\xff\xfe" + struct.pack(">H", len(comment) + 2) + comment + GRAY_JPEG[2:])


def _jpeg_comment(file: Path) -> bytes:
    data = file.read_bytes()
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"not a JPEG: {file}")
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker in (0xDA, 0xD9):
            break
        size = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        if marker == 0xFE:
            return data[pos + 4 : pos + 2 + size]
        pos += 2 + size
    return b""


def _text_page(lines: list[str]) -> bytes:
    shown = " ".join(f"({line}) Tj 0 -30 Td" for line in lines)
    content = f"BT /F1 24 Tf 72 720 Td {shown} ET"
    page = "/MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >>"
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R {page} >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, at = b"%PDF-1.4\n", []
    for n, part in enumerate(parts, start=1):
        at.append(len(out))
        out += f"{n} 0 obj\n{part}\nendobj\n".encode()
    table = "".join(f"{offset:010d} 00000 n \n" for offset in at)
    end = f"trailer\n<< /Size {len(parts) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n"
    return out + f"xref\n0 {len(parts) + 1}\n0000000000 65535 f \n{table}{end}".encode()


def pdf(file: Path, pages: list[list[str] | None]) -> None:
    """A PDF of a page of its own text per list of lines, and a scanned page, an image with no text, per None."""
    import pypdfium2
    from PIL import Image

    made = pypdfium2.PdfDocument.new()
    for lines in pages:
        if lines is None:
            scan = io.BytesIO()
            Image.new("RGB", (200, 300), "white").save(scan, format="PDF")
            page = scan.getvalue()
        else:
            page = _text_page(lines)
        made.import_pages(pypdfium2.PdfDocument(page))
    made.save(file)


def shown_at(media: Made, at: float) -> str:
    return "\n".join(text for start, end, text in media["screen"] if start <= at < end)


def ffmpeg(args: list[str]) -> None:
    out = Path(args[-1])
    if out.suffix == ".wav":
        start = float(after(args, "-ss"))
        out.write_text(json.dumps({**made(after(args, "-i")), "cut": (start, start + float(after(args, "-t")))}))
        return
    if "-frames:v" in args:
        if after(args, "-format_whitelist") != "jpeg_pipe,png_pipe,webp_pipe":
            sys.exit(f"the fake ffmpeg opens a downloaded image as jpeg, png or webp alone, not {args}")
        shutil.copyfile(after(args, "-i"), out)
        return
    every = re.search(r"selected_n\*(\d+)", after(args, "-vf")) if "-vf" in args else None
    if every is None or "%" not in out.name:
        sys.exit(f"the fake ffmpeg cuts sound, samples frames and takes an image only, not {args}")
    media, at = made(after(args, "-i")), 0.0
    while at < media["duration"]:
        frame(out.parent / (out.name % round(at * 1000)), shown_at(media, at))
        at += int(every[1])


def whisper_cli(args: list[str]) -> None:
    wav: Cut = json.loads(Path(after(args, "-f")).read_text())
    lang = after(args, "-l")
    with (Path(os.environ["HOME"]) / ASKED).open("a") as asked:
        asked.write(json.dumps({"model": Path(after(args, "-m")).name, "lang": lang}) + "\n")
    if lang == "auto":
        print(f"whisper_full_with_state: auto-detected language: {wav['lang']} (p = 0.97)", file=sys.stderr, flush=True)
    start, end = wav["cut"]
    heard = [
        {"offsets": {"from": round((said - start) * 1000), "to": round((until - start) * 1000)}, "text": f" {text}"}
        | {"tokens": [{"text": f" {text}", "p": 0.9}]}
        for said, until, text in wav["said"]
        if start <= said < end
    ]
    language = wav["lang"] if lang == "auto" else lang
    Path(f"{after(args, '-of')}.json").write_text(
        json.dumps({"result": {"language": language}, "transcription": heard})
    )


def unreel_ocr(args: list[str]) -> None:
    same_look = base64.b64encode(array("f", [1.0, 0.0]).tobytes()).decode()
    for file in sorted(Path(args[-1]).glob("*.jpg")):
        row: dict[str, object] = {"file": file.name}
        if "--looks" in args:
            row["look"] = same_look
        if "--text" in args:
            texts = _jpeg_comment(file).decode().splitlines()
            row["lines"] = [
                {"text": text, "box": [100, 100 + 100 * n, 900, 180 + 100 * n], "confidence": 1.0}
                for n, text in enumerate(texts)
            ]
        print(json.dumps(row))


TOOLS = {"ffprobe": ffprobe, "ffmpeg": ffmpeg, "whisper-cli": whisper_cli, "unreel-ocr": unreel_ocr}


def held(home: Path) -> None:
    end = time.monotonic() + HELD_S
    while not (home / RELEASE).exists():
        if time.monotonic() > end:
            sys.exit(f"held {HELD_S} s and never released")
        time.sleep(0.05)


def run(name: str, args: list[str]) -> None:
    home = Path(os.environ["HOME"])
    odd: dict[str, Odd] = json.loads((home / ODD).read_text()) if (home / ODD).exists() else {}
    match odd.get(name):
        case "fails":
            sys.exit(f"{name}: the test made it fail")
        case "holds":
            held(home)
        case "eats memory":
            _eaten = b"x" * (EATEN_MB << 20)
            held(home)
    TOOLS[name](args)
