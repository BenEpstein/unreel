import json
import math
import re
import time
from collections.abc import Callable
from difflib import SequenceMatcher
from itertools import islice
from pathlib import Path
from typing import Any, NamedTuple

from .. import machine
from ..sites import Site
from ..store import DETAIL_CHARS, GARBLED, Failure, Record, read_json, read_jsonl, write_json, write_jsonl
from . import limits, models, pins, suspect
from .guard import MB, Job, Result, hebrew_off, need_files

MERGE_TAIL_UNDER_S = 30
DUPLICATE_MIN_WORDS = 8
DUPLICATE_MOST_WORDS_PER_S = 10
DUPLICATE_SAME_SHARE = 0.5
DUPLICATE_SLACK_WORDS = 5
# ffmpeg picks a reader by the file's bytes, not its name, from hundreds, so it may open only these kinds.
KINDS = "mov,matroska,ogg,mp3,wav,aiff,flac,aac,mpegts"
ONLY_KINDS = ["-format_whitelist", KINDS]
NOT_A_KIND = re.compile(r"^\[([^\s@\]]+) @ 0x[0-9a-f]+\] Format not on whitelist", re.MULTILINE)
Chunk = dict[str, Any]
Line = dict[str, Any]
AUDIO = "bestaudio/best"
# A format with video, and sound unless yt-dlp says it has none. Plain `b` takes an audio only format when no format
# has both.
FROM_VIDEO = "b[vcodec!=?none]"


def download_format(site: Site) -> list[str]:
    return ["-f", FROM_VIDEO if site.words_from_video else AUDIO]


def caption_track(found: dict[str, Any], lang: str | None) -> tuple[str, bool] | None:
    spoken = lang or found.get("language")
    if not spoken:
        return None
    codes = suspect.codes(spoken)
    manual = found.get("subtitles") or {}
    automatic = found.get("automatic_captions") or {}
    for key in manual:
        if key.split("-")[0] in codes and key != "live_chat":
            return key, False
    for code in sorted(codes):
        if f"{code}-orig" in automatic:
            return f"{code}-orig", True
    # Automatic tracks without the -orig suffix can be machine translations, so they are
    # used only when yt-dlp labels no original track.
    if not any(key.endswith("-orig") for key in automatic):
        for code in sorted(codes):
            if code in automatic:
                return code, True
    return None


class Probe(NamedTuple):
    duration: float
    has_audio: bool
    has_video: bool


def probe(job: Job, media: Path, scratch: Path) -> Probe:
    shown = "format=format_name,duration:stream=codec_type:stream_disposition=attached_pic"
    result = job.run(
        [job.settings.ffprobe, "-v", "error", *ONLY_KINDS, "-show_entries", shown, "-of", "json", media],
        scratch / "probe",
    )
    if result.code != 0:
        if kind := NOT_A_KIND.search(result.err):
            raise Failure("unsupported", f"{media.name} is {kind[1]}, and unreel reads only {KINDS}")
        raise Failure("unreadable_media", result.err.strip()[-300:])
    data = json.loads(result.out)
    if "duration" not in data["format"]:
        raise Failure("unreadable_media", f"{media.name} reports no duration")
    duration = float(data["format"]["duration"])
    refuse_too_long(job, duration, media.name)
    kinds = {s["codec_type"] for s in data["streams"] if "codec_type" in s and not s["disposition"]["attached_pic"]}
    return Probe(duration, "audio" in kinds, "video" in kinds)


def refuse_too_long(job: Job, duration: float, what: str) -> None:
    """The length is what the file or the site says, and a crafted file can say trillions of seconds."""
    if duration > (most := job.settings.max_duration_s):
        raise Failure("too_large", f"{what} says it lasts {duration:.0f} s, over {most} s")


def plan(duration: float, chunk_seconds: int) -> list[tuple[float, float]]:
    count = max(1, math.ceil(duration / chunk_seconds))
    if count > 1 and duration - (count - 1) * chunk_seconds < MERGE_TAIL_UNDER_S:
        count -= 1
    starts = [float(i * chunk_seconds) for i in range(count)]
    return list(zip(starts, [*starts[1:], duration], strict=True))


def _cut(job: Job, media: Path, scratch: Path, start: float, end: float) -> Path:
    job.wait_for_headroom()
    wav = scratch / "chunk.wav"
    cut = job.run(
        [
            job.settings.ffmpeg,
            "-v",
            "error",
            "-y",
            "-ss",
            str(start),
            "-t",
            str(end - start),
            *ONLY_KINDS,
            "-i",
            media,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            wav,
        ],
        scratch / "ffmpeg",
    )
    if cut.code != 0:
        raise Failure("unreadable_media", cut.err.strip()[-300:])
    return wav


def whisper_chunk(
    job: Job,
    media: Path,
    scratch: Path,
    start: float,
    end: float,
    lang: str | None,
    language_known: Callable[[str], None] | None = None,
) -> Chunk:
    s = job.settings
    need_files(s.whisper_cli)
    if s.with_hebrew:
        models.present(s, "hebrew_speech")
    models.checked(job, pins.VAD.at(s.models), f"{machine.command()} setup")
    role = _role(job, lang)
    models.loaded(job, role)
    wav = _cut(job, media, scratch, start, end)
    try:
        heard, model = _hear(job, wav, lang, language_known)
        language_p = suspect.language_p(heard.err)
        peak = heard.peak_footprint
        if lang is None and suspect.language(heard.err) == "he":
            role = "hebrew_speech"
            heard, model = _hear(job, wav, "he")
            peak = max(peak, heard.peak_footprint)
        data = _transcript(wav.with_suffix(".json"), heard)
    except Failure as failure:
        raise _on_the_model(job, role, failure) from None
    lines = [
        {
            "start": round(start + t["offsets"]["from"] / 1000, 2),
            "end": round(start + t["offsets"]["to"] / 1000, 2),
            "text": t["text"].strip(),
        }
        for t in data["transcription"]
        if t["text"].strip()
    ]
    return {
        "source": "whisper",
        "model": model.name,
        "lang": data["result"]["language"],
        "lang_from": "given" if lang else "detected",
        "lines": lines,
        "garbled_chars": garbled(lines),
        "peak_footprint_mb": peak // MB,
        "speech_s": suspect.speech_s(heard.err),
        "language_p": language_p,
        "confidence": suspect.confidence(data["transcription"]),
    }


def garbled(lines: list[Line]) -> int:
    return sum(line["text"].count("\ufffd") for line in lines)


def _duplicates(lines: list[Line]) -> tuple[list[Line], list[Line]]:
    """whisper.cpp keeps a window that ran out of tokens before its closing timestamp, as a segment of no length
    that its VAD mapping stretches to 0.1 s, then decodes the same audio again from where that segment starts."""
    kept, dropped = [], []
    for i, line in enumerate(lines):
        words = suspect.split_words(suspect.cut_loops(line["text"])[0])
        if (
            len(words) >= DUPLICATE_MIN_WORDS
            and (line["end"] - line["start"]) * DUPLICATE_MOST_WORDS_PER_S < len(words)
            and i + 1 < len(lines)
            and lines[i + 1]["start"] < line["end"]
        ):
            after = (word for s in lines[i + 1 :] for word in suspect.split_words(suspect.cut_loops(s["text"])[0]))
            following = list(islice(after, len(words) + DUPLICATE_SLACK_WORDS))
            matcher = SequenceMatcher(None, words, following, autojunk=False)
            same = sum(block.size for block in matcher.get_matching_blocks())
            if same >= DUPLICATE_SAME_SHARE * len(words):
                dropped.append({**line, "words": len(words), "same_words": same})
                continue
        kept.append(line)
    return kept, dropped


def drop_duplicates(record: Record, lines: list[Line]) -> list[Line]:
    kept, dropped = _duplicates(lines)
    for duplicate in dropped:
        record.events.emit("duplicate_dropped", **duplicate)
    return kept


def transcript(chunks: list[Chunk]) -> list[Line]:
    return [
        line if chunk["source"] == "captions" else {**line, "text": suspect.cut_loops(line["text"])[0]}
        for chunk in chunks
        for line in chunk["lines"]
    ]


def _drop_duplicates_in_chunks(record: Record, chunks: list[Chunk]) -> list[Chunk]:
    changed = []
    for chunk in chunks:
        if chunk["source"] != "whisper":
            continue
        kept = drop_duplicates(record, chunk["lines"])
        if len(kept) < len(chunk["lines"]):
            chunk["lines"] = kept
            chunk["garbled_chars"] = garbled(kept)
            changed.append(chunk)
    return changed


def _save(
    record: Record, chunks: list[Chunk], metadata: dict[str, Any], changed: list[Chunk]
) -> list[suspect.SuspectMark]:
    lines = transcript(chunks)
    if chunks and not lines:
        record.add_gap("no speech found")
    record.replace_gaps("garbled", [])
    if garbled_chars := sum(chunk.get("garbled_chars", 0) for chunk in chunks):
        record.add_gap(f"{garbled_chars} {GARBLED}")
    if chunks:
        metadata["transcript"] = {
            "source": chunks[0]["source"],
            "langs": sorted({chunk["lang"] for chunk in chunks}),
            "lines": len(lines),
            "chunks": len(chunks),
        }
        if peaks := [chunk["peak_footprint_mb"] for chunk in chunks if "peak_footprint_mb" in chunk]:
            metadata["transcript"]["peak_footprint_mb"] = max(peaks)
        if named := sorted({chunk["model"] for chunk in chunks if "model" in chunk}):
            metadata["transcript"]["models"] = named
    marks = suspect.sync_suspect_marks(record, chunks)
    write_jsonl(record.transcript_file, lines)
    write_json(record.metadata_file, metadata)
    for chunk in changed:
        write_json(chunk_file(record, chunk["index"], chunk.get("item")), chunk)
    return marks


def write(record: Record, metadata: dict[str, Any]) -> int:
    chunks = load_chunks(record)
    _save(record, chunks, metadata, _drop_duplicates_in_chunks(record, chunks))
    return sum(len(chunk["lines"]) for chunk in chunks)


def recheck(record: Record) -> tuple[bool, list[suspect.SuspectMark]]:
    chunks = load_chunks(record)
    fixed = _drop_duplicates_in_chunks(record, chunks)
    if fixed or transcript(chunks) != read_jsonl(record.transcript_file):
        return True, _save(record, chunks, record.metadata(), fixed)
    return False, suspect.sync_suspect_marks(record, chunks)


def _hear(
    job: Job, wav: Path, lang: str | None, language_known: Callable[[str], None] | None = None
) -> tuple[Result, pins.Model]:
    """With no language given, whisper-cli logs the one it detects before it decodes, and a run that names Hebrew
    ends there: only the Hebrew model's text is kept."""
    s = job.settings
    scratch = wav.parent
    model = models.loaded(job, _role(job, lang))
    out = wav.with_suffix("")
    out.with_suffix(".json").unlink(missing_ok=True)
    log = scratch / "whisper"

    def named_and_hebrew() -> bool:
        named = suspect.language(log.with_suffix(".err").read_bytes().decode(errors="replace"))
        if named and language_known:
            language_known(named)
        return named == "he"

    heard = job.run(
        [
            s.whisper_cli,
            "-m",
            model.file,
            "-f",
            wav,
            "-l",
            lang or "auto",
            "-bs",
            "5",
            "-bo",
            "5",
            "-mc",
            "0",
            "-t",
            str(s.whisper_threads),
            "-ojf",
            "-of",
            out,
            "--vad",
            "-vm",
            pins.VAD.at(s.models).file,
            "-vsd",
            "500",
        ],
        log,
        watch=None if lang else named_and_hebrew,
    )
    if heard.code != 0 and not heard.ended_by_watch:
        raise Failure("whisper_error", heard.err.strip()[-300:])
    return heard, model


def _on_the_model(job: Job, role: pins.SpeechRole, failure: Failure) -> Failure:
    if failure.reason not in ("memory", "whisper_error"):
        return failure
    model = models.model(job.settings, role)
    if model == pins.DEFAULTS[role].at(job.settings.models):
        return failure
    back = f"`{machine.command()} setup {pins.flag(role)} default` goes back to the default"
    lead = f"{pins.setting(role)} {model.name}, {back}: "
    return Failure(failure.reason, lead + failure.detail[len(lead) - DETAIL_CHARS :])


def _role(job: Job, lang: str | None) -> pins.SpeechRole:
    if lang != "he":
        return "speech"
    if not job.settings.with_hebrew:
        raise hebrew_off()
    return "hebrew_speech"


def _transcript(file: Path, heard: Result) -> dict[str, Any]:
    if not file.exists():
        raise Failure("whisper_error", f"exited 0 without writing a transcript: {heard.err.strip()[-200:]}")
    data: dict[str, Any] = json.loads(file.read_bytes().decode(errors="replace"))
    return data


def transcribe(
    job: Job,
    media: Path,
    duration: float,
    lang: str | None,
    language_known: Callable[[str], None] | None = None,
    item: int | None = None,
) -> None:
    record = job.record
    where = {} if item is None else {"item": item}
    chunks = plan(duration, limits.CHUNK_SECONDS)
    for i, (start, end) in enumerate(chunks):
        file = chunk_file(record, i, item)
        if file.exists():
            prior = read_json(file)
            if (prior["start"], prior["end"]) != (start, end):
                raise Failure(
                    "chunk_layout",
                    f"{file} covers {prior['start']} to {prior['end']}, expected {start} to {end}. "
                    f"Delete {record.chunks} to start over",
                )
            record.events.emit("chunk_skipped", **where, index=i, of=len(chunks))
            continue
        record.update(progress=f"{i}/{len(chunks)}")
        first = lang or (read_json(chunk_file(record, 0, item))["lang"] if i else None)
        if first and language_known:
            language_known(first)
        began = time.monotonic()
        chunk = whisper_chunk(job, media, record.scratch, start, end, lang, None if first else language_known)
        wall_s = round(time.monotonic() - began, 1)
        chunk["lines"] = [{**where, **line} for line in chunk["lines"]]
        write_json(file, {"index": i, **where, "start": start, "end": end, **chunk, "wall_s": wall_s})
        record.events.emit(
            "chunk",
            **where,
            index=i,
            of=len(chunks),
            audio_s=round(end - start, 2),
            wall_s=wall_s,
            peak_mb=chunk["peak_footprint_mb"],
            lines=len(chunk["lines"]),
            model=chunk["model"],
            lang=chunk["lang"],
            lang_from=chunk["lang_from"],
            garbled_chars=chunk["garbled_chars"],
            speech_s=chunk["speech_s"],
            language_p=chunk["language_p"],
            confidence=chunk["confidence"],
        )


def chunk_file(record: Record, index: int, item: int | None = None) -> Path:
    return record.chunks / (f"{index:04d}.json" if item is None else f"item-{item:03d}-{index:04d}.json")


def load_chunks(record: Record) -> list[Chunk]:
    return [read_json(f) for f in sorted(record.chunks.glob("*.json"))]
