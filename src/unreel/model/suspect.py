import math
import re
from typing import Any, NamedTuple

from ..store import SUSPECT, Record, fold, suspect_notes

FEW_WORDS_PER_MIN = 20
REPEATS = 10
LONGEST_PHRASE = 8
WINDOW_S = 30
STRETCHED_SILENCE_S = 10
THAI = r"\u0e00-\u0e7f"
KANA = r"\u3040-\u30ff"
CJK = r"\u3400-\u9fff"
ONE_WORD_PER_CHARACTER = THAI + KANA + CJK
WORD = re.compile(rf"[{ONE_WORD_PER_CHARACTER}]|(?:(?![{ONE_WORD_PER_CHARACTER}])\w)+")
WORD_AND_SPACE = re.compile(rf"[{ONE_WORD_PER_CHARACTER}]\s*|[^\s{ONE_WORD_PER_CHARACTER}]+\s*")
SPEECH = re.compile(r"total duration of speech segments: ([\d.]+) seconds")
NO_SPEECH = "Final speech segments after filtering: 0"
LANGUAGE = re.compile(r"auto-detected language: (\w+) \(p = ([\d.]+)\)")
TIMESTAMP_OR_MARKER = "[_"
HEBREW = frozenset({"he", "iw"})


class Repeat(NamedTuple):
    times: int
    at: int
    size: int


class Cut(NamedTuple):
    phrase: str
    times: int


class SuspectMark(NamedTuple):
    rule: str
    chunk: int
    note: str
    measured: float | str
    limit: float | str


def speech_s(whisper_log: str) -> float | None:
    if found := SPEECH.search(whisper_log):
        return float(found[1])
    return 0.0 if NO_SPEECH in whisper_log else None


def language(whisper_log: str) -> str | None:
    found = LANGUAGE.search(whisper_log)
    return found[1] if found else None


def language_p(whisper_log: str) -> float | None:
    found = LANGUAGE.search(whisper_log)
    return round(float(found[2]), 3) if found else None


def confidence(transcription: list[dict[str, Any]]) -> float | None:
    ps = [t["p"] for line in transcription for t in line["tokens"] if not t["text"].startswith(TIMESTAMP_OR_MARKER)]
    return round(sum(ps) / len(ps), 3) if ps else None


def longest_repeat(words: list[str]) -> Repeat:
    best = Repeat(1, 0, 0)
    for size in range(1, LONGEST_PHRASE + 1):
        at = 0
        while at + size <= len(words):
            times = 1
            while words[at + times * size : at + (times + 1) * size] == words[at : at + size]:
                times += 1
            if times > best.times:
                best = Repeat(times, at, size)
            at += (times - 1) * size + 1
    return best


def cut_loops(text: str) -> tuple[str, list[Cut]]:
    """whisper.cpp judges a 30 s window by the entropy of its last 32 tokens only, so a loop inside the window
    never sends it back to decode at a higher temperature."""
    pieces = WORD_AND_SPACE.findall(text)
    cuts = []
    while (repeat := longest_repeat([fold(piece) for piece in pieces])).times >= REPEATS:
        cuts.append(Cut(" ".join(split_words("".join(pieces[repeat.at : repeat.at + repeat.size]))), repeat.times))
        del pieces[repeat.at : repeat.at + (repeat.times - 1) * repeat.size]
    return ("".join(pieces) if cuts else text), cuts


def split_words(text: str) -> list[str]:
    found: list[str] = WORD.findall(fold(text))
    return found


def is_hebrew(lang: str) -> bool:
    return lang.split("-")[0] in HEBREW


def codes(lang: str) -> frozenset[str]:
    return HEBREW if is_hebrew(lang) else frozenset({lang.split("-")[0]})


def suspect_marks(chunks: list[dict[str, Any]], hint: str | None) -> list[SuspectMark]:
    found = []
    for chunk in chunks:
        if chunk["source"] == "captions":
            continue
        index: int = chunk["index"]
        seconds = chunk["end"] - chunk["start"]
        item = f"item {chunk['item']}, " if "item" in chunk else ""
        span = f"{item}{chunk['start']:.0f} to {chunk['end']:.0f} s"
        heard = [(line, *cut_loops(line["text"])) for line in chunk["lines"]]
        tokens = split_words(" ".join(kept for _, kept, _ in heard))
        words = len(tokens)
        speech = chunk.get("speech_s")
        if not words and speech:
            found.append(
                SuspectMark(
                    "no_words", index, f"{span}: {speech:.1f} s of speech was detected and no words came out", speech, 0
                )
            )
        if words and words / seconds * 60 < FEW_WORDS_PER_MIN:
            counted = "1 word" if words == 1 else f"{words} words"
            note = f"{span}: {counted} in {seconds:.0f} s of audio. Likely music, or speech that was missed"
            found.append(SuspectMark("few_words", index, note, round(words / seconds * 60, 1), FEW_WORDS_PER_MIN))
        repeat = longest_repeat(tokens)
        if repeat.times >= REPEATS:
            phrase = " ".join(tokens[repeat.at : repeat.at + repeat.size])
            note = f'{span}: "{phrase}" comes {repeat.times} times in a row'
            found.append(SuspectMark("repeats", index, note, repeat.times, REPEATS))
        for line, _, cuts in heard:
            for cut in cuts:
                size = len(cut.phrase.split())
                note = (
                    f'{item}{line["start"]:.0f} s: "{cut.phrase}", {size} {"word" if size == 1 else "words"}, came '
                    f"{cut.times} times in a row in one line. The transcript keeps 1, {cut.times - 1} were cut"
                )
                found.append(SuspectMark("loop_cut", index, note, cut.times, REPEATS))
            lasts = line["end"] - line["start"]
            silent = lasts - WINDOW_S if speech is None else min(lasts - WINDOW_S, seconds - speech)
            if silent > STRETCHED_SILENCE_S:
                note = (
                    f"{item}{line['start']:.0f} s: one line runs {lasts:.0f} s. Whisper hears at most {WINDOW_S} s "
                    f"at a time, so at least {math.floor(silent)} s of it is audio the speech detector called silent"
                )
                found.append(SuspectMark("stretched", index, note, round(silent, 1), STRETCHED_SILENCE_S))
        if words and hint and codes(chunk["lang"]) != codes(hint):
            found.append(
                SuspectMark(
                    "language", index, f"{span}: heard as {chunk['lang']}, expected {hint}", chunk["lang"], hint
                )
            )
    return found


def sync_suspect_marks(record: Record, chunks: list[dict[str, Any]]) -> list[SuspectMark]:
    status = record.status()
    assert status is not None
    found = suspect_marks(chunks, status["lang"] or record.metadata().get("language"))
    old = suspect_notes(status)
    new = [mark.note for mark in found]
    for mark in found:
        if mark.note not in old:
            record.events.emit("suspect", **mark._asdict())
    for note in old:
        if note not in new:
            record.events.emit("suspect_dropped", note=note)
    record.replace_gaps("suspect", [SUSPECT + note for note in new])
    return found
