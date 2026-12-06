"""yt-dlp's main in a fast end to end run. A read answers the next answer of the run's recording, in the order it was
recorded. A download writes the run's made media: the media, a direct link's image or PDF showing the screen's first
text, item n's image showing the screen's nth text, the texts repeating when the items outnumber them, or the captions
of what is said, and logs what it was for."""

import json
import os
import sys
from pathlib import Path
from typing import Any

import tool

RECORDINGS = Path(__file__).resolve().parents[1] / "recordings"
ANSWERS = "answers.json"
MEDIA = "media.json"
DOWNLOADS = "downloads.jsonl"


def recording(name: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((RECORDINGS / f"{name}.json").read_text())
    return found


def next_answer(link: str) -> dict[str, Any]:
    file = Path(os.environ["HOME"]) / ANSWERS
    left: list[dict[str, Any]] = json.loads(file.read_text())
    if not left or left[0]["link"] != link:
        sys.exit(f"the fake yt-dlp was asked for {link}, and the recording's next answer is for {left[:1]}")
    file.write_text(json.dumps(left[1:]))
    return left[0]


def after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def downloaded(args: list[str], out: str) -> str:
    if "--write-thumbnail" in args:
        return "images"
    if "--write-subs" in args or "--write-auto-subs" in args:
        return "captions"
    return Path(out).name.split(".")[0]


def main(args: list[str]) -> None:
    if "--dump-single-json" in args:
        found = next_answer(args[-1])
        print(found["err"], end="", file=sys.stderr)
        print(found["out"] if isinstance(found["out"], str) else json.dumps(found["out"]))
        sys.exit(found["code"])
    info = json.loads(Path(after(args, "--load-info-json")).read_text())
    made = tool.made(Path(os.environ["HOME"]) / MEDIA)
    out = after(args, "-o")
    with (Path(os.environ["HOME"]) / DOWNLOADS).open("a") as downloads:
        downloads.write(f"{downloaded(args, out)}\n")
    if "--write-thumbnail" in args:
        items = info.get("entries")
        total = len(items or [info])
        width = len(str(len(items))) if items else 1
        for n in range(1, total + 1):
            index = f"{n:0{width}d}" if items else "1"
            path = out.replace("%(playlist_index|1)s", index).replace("%(ext)s", "jpg")
            assert "%(" not in path, f"unexpected thumbnail template: {out}"
            tool.frame(Path(path), made["screen"][(n - 1) % len(made["screen"])][2])
    elif "--write-subs" in args or "--write-auto-subs" in args:
        events = [
            {"tStartMs": round(start * 1000), "dDurationMs": round((end - start) * 1000), "segs": [{"utf8": text}]}
            for start, end, text in made["said"]
        ]
        Path(f"{out}.{after(args, '--sub-langs')}.json3").write_text(json.dumps({"events": events}))
    elif info.get("direct") and info["webpage_url"].endswith(".pdf"):
        # yt-dlp names a PDF's ext unknown_video, as any it does not allow.
        tool.pdf(Path(out.replace("%(ext)s", info["ext"])), [[made["screen"][0][2]] * 2])
    elif info.get("direct") and info["ext"] in ("jpg", "jpeg", "png", "webp"):
        tool.frame(Path(out.replace("%(ext)s", info["ext"])), made["screen"][0][2])
    else:
        Path(out.replace("%(ext)s", info.get("ext") or "mp4")).write_text(json.dumps(made))
