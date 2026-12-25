import html
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from string import Template
from typing import Any, Literal, NamedTuple

from unreel.settings import Settings
from unreel.store import fold, read_json, write_json

NOT_CHECKED = "NOT CHECKED"
FIRST_LINE = f"{NOT_CHECKED}. Delete this line when the text below matches the audio."
INSTRUCTIONS = Path(__file__).with_name("accuracy_instructions.txt")
INSTRUCTIONS_NAME = "00-read-me-first.txt"
PASSAGE_S = 40
CLIP_PAD_S = 0.3
LINE_CUT_MARGIN_S = 15
FULL_FFMPEG_MISSING = "no ffmpeg on PATH: the benchmark's tools need a full one, such as Homebrew's. unreel's own reads"

Line = dict[str, Any]
Cut = Literal["whole", "passages"]


class Draft(NamedTuple):
    name: str
    id: str
    media: Path
    audio_s: float
    cut: Cut
    segments: list[Line]


class Reference(NamedTuple):
    file: str
    id: str
    whole: bool
    start: float
    end: float
    text: str | None
    problem: str | None


class ErrorCount(NamedTuple):
    files: int
    checked: int
    unusable: list[str]
    ref_words: int
    word_errors: int


def folder(settings: Settings) -> Path:
    return settings.benchmark / "kit"


def distance(reference: Sequence[str], heard: Sequence[str], *, best_stretch_of_heard: bool = False) -> int:
    costs = [0] * (len(heard) + 1) if best_stretch_of_heard else list(range(len(heard) + 1))
    for i, wanted in enumerate(reference, 1):
        above, costs = costs, [i]
        for j, got in enumerate(heard, 1):
            costs.append(min(above[j] + 1, costs[j - 1] + 1, above[j - 1] + (wanted != got)))
    return min(costs) if best_stretch_of_heard else costs[-1]


def passages(draft: list[Line], target_s: float = PASSAGE_S) -> list[tuple[int, int]]:
    spans = []
    first = 0
    for i, line in enumerate(draft):
        if line["end"] - draft[first]["start"] >= target_s or i == len(draft) - 1:
            spans.append((first, i + 1))
            first = i + 1
    return spans


def _clip(media: Path, start: float, end: float, out: Path) -> None:
    ffmpeg = shutil.which("ffmpeg") or sys.exit(FULL_FFMPEG_MISSING)
    cmd: list[str | Path] = [ffmpeg, "-v", "error", "-y", "-ss", str(start), "-t", str(end - start)]
    cmd += ["-i", media, "-vn", "-ac", "1", "-c:a", "aac", "-b:a", "64k", out]
    cut = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if cut.returncode != 0:
        raise SystemExit(f"ffmpeg could not cut {out.name} from {media}: {cut.stderr.strip()[-300:]}")


def _pieces(draft: Draft) -> list[tuple[str, float, float, int, int]]:
    lines = draft.segments
    if draft.cut == "whole":
        return [(draft.name, 0.0, draft.audio_s, 0, len(lines))]
    return [
        (
            f"{draft.name}-{number:02d}",
            0.0 if first == 0 else lines[first]["start"] - CLIP_PAD_S,
            draft.audio_s if last == len(lines) else lines[last - 1]["end"] + CLIP_PAD_S,
            first,
            last,
        )
        for number, (first, last) in enumerate(passages(lines), 1)
    ]


def _write(settings: Settings, draft: Draft) -> list[dict[str, Any]]:
    home = folder(settings)
    entries = []
    for name, start, end, first, last in _pieces(draft):
        _clip(draft.media, start, end, home / f"{name}.m4a")
        text = "\n".join(line["text"] for line in draft.segments[first:last] if line["text"])
        (home / f"{name}.txt").write_text(f"{FIRST_LINE}\n\n{text}\n")
        entries.append(
            {
                "file": f"{name}.txt",
                "id": draft.id,
                "whole": draft.cut == "whole",
                "start": round(start, 2),
                "end": round(end, 2),
            }
        )
    return entries


def build(settings: Settings, drafts: list[Draft]) -> dict[str, Any]:
    home = folder(settings)
    if home.exists() and any(home.iterdir()):
        raise SystemExit(
            f"{home} is not empty. It may hold texts a person corrected, and it is the only copy of them: "
            "move the folder away before writing new drafts"
        )
    if not drafts:
        raise SystemExit(
            "no benchmark file is marked for the references. Mark one with `hooks/benchmark.py add --reference`"
        )
    home.mkdir(parents=True, exist_ok=True)
    index = [entry for draft in drafts for entry in _write(settings, draft)]
    write_json(home / "index.json", index)
    return _instructed(home, index)


def _instructed(home: Path, entries: list[dict[str, Any]]) -> dict[str, Any]:
    minutes = sum(entry["end"] - entry["start"] for entry in entries) / 60
    if not (instructions := home / INSTRUCTIONS_NAME).exists():
        said = Template(INSTRUCTIONS.read_text()).substitute(files=len(entries), minutes=round(minutes), folder=home)
        instructions.write_text(said)
    return {
        "references": str(home),
        "files": len(entries),
        "audio_minutes": round(minutes, 1),
        "read": INSTRUCTIONS_NAME,
    }


CUE = re.compile(r"^(?:(\d+):)?(\d\d):(\d\d\.\d+) --> (?:(\d+):)?(\d\d):(\d\d\.\d+)")
WORD_TIME = re.compile(r"<\d\d:\d\d:\d\d\.\d+>")
TAG = re.compile(r"<[^>]*>")
SOUND = re.compile(r"\[[^\]]*\]|\([^)]*\)")
EDGE_S = 0.5


def captions(vtt: str, start_s: float, end_s: float) -> str:
    if WORD_TIME.search(vtt):
        raise SystemExit(
            "these captions time every word, as only YouTube's automatic ones do: use captions people wrote"
        )
    kept: list[str] = []
    for block in re.split(r"\n\s*\n", vtt.replace("\r\n", "\n").strip()):
        lines = block.splitlines()
        timed = [n for n, line in enumerate(lines) if "-->" in line]
        if not timed:
            continue
        cue = CUE.match(lines[timed[0]])
        if len(timed) > 1 or not cue:
            raise SystemExit(f"not a WebVTT cue: {block[:200]!r}")
        h1, m1, s1, h2, m2, s2 = cue.groups()
        begin, end = int(h1 or 0) * 3600 + int(m1) * 60 + float(s1), int(h2 or 0) * 3600 + int(m2) * 60 + float(s2)
        for edge in (start_s, end_s):
            if begin < edge - EDGE_S and end > edge + EDGE_S:
                raise SystemExit(
                    f"the cue {lines[timed[0]]} crosses {edge:g} s: cut the benchmark file where a cue starts"
                )
        if start_s <= (begin + end) / 2 < end_s:
            said = (SOUND.sub("", html.unescape(TAG.sub("", line))).strip() for line in lines[timed[0] + 1 :])
            kept += [text for text in said if text]
    return "\n".join(kept)


def add_drafts(settings: Settings, draft: Draft) -> dict[str, Any]:
    home = folder(settings)
    index = home / "index.json"
    if not index.exists():
        raise SystemExit(f"{home} has no references yet: write the drafts first with `hooks/benchmark.py references`")
    entries = read_json(index)
    taken = [name for name, *_ in _pieces(draft) if (home / f"{name}.txt").exists() or (home / f"{name}.m4a").exists()]
    if taken or any(entry["id"] == draft.id for entry in entries):
        raise SystemExit(
            f"the references have {draft.name} already, and it may be a person's work: nothing was changed"
        )
    added = _write(settings, draft)
    write_json(index, [*entries, *added])
    return _instructed(home, added)


def add_whole(settings: Settings, name: str, id: str, audio_s: float, text: str) -> dict[str, Any]:
    home = folder(settings)
    index = home / "index.json"
    entries = read_json(index) if index.exists() else []
    file = home / f"{name}.txt"
    if file.exists() or any(entry["id"] == id for entry in entries):
        raise SystemExit(f"the references have {name} already, and it may be a person's work: nothing was changed")
    home.mkdir(parents=True, exist_ok=True)
    file.write_text(f"{text}\n")
    entry = {"file": file.name, "id": id, "whole": True, "start": 0.0, "end": audio_s}
    write_json(index, [*entries, entry])
    return entry


def references(settings: Settings) -> list[Reference]:
    home = folder(settings)
    index = home / "index.json"
    found = []
    for entry in read_json(index) if index.exists() else []:
        written = (home / entry["file"]).read_text(encoding="utf-8-sig")
        text: str | None = written
        problem = None
        if NOT_CHECKED in written:
            text = None
        elif "{" in written or "}" in written:
            text, problem = None, f"{entry['file']} still holds a {{ | }} mark"
        found.append(Reference(entry["file"], entry["id"], entry["whole"], entry["start"], entry["end"], text, problem))
    return found


def count_errors(references: list[Reference], id: str, lines: list[Line]) -> ErrorCount:
    mine = [reference for reference in references if reference.id == id]
    ref_words = word_errors = 0
    for reference in mine:
        if reference.text is None:
            continue
        start, end = reference.start - LINE_CUT_MARGIN_S, reference.end + LINE_CUT_MARGIN_S
        near = [line for line in lines if reference.whole or (line["end"] > start and line["start"] < end)]
        heard = fold(" ".join(line["text"] for line in near))
        wanted = fold(reference.text)
        ref_words += len(wanted.split())
        word_errors += distance(wanted.split(), heard.split(), best_stretch_of_heard=not reference.whole)
    return ErrorCount(
        files=len(mine),
        checked=sum(reference.text is not None for reference in mine),
        unusable=[reference.problem for reference in mine if reference.problem],
        ref_words=ref_words,
        word_errors=word_errors,
    )
