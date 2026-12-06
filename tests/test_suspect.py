import json
import os
import random
import time

import pytest

from unreel import cli
from unreel.job import _pipeline
from unreel.model.guard import Job
from unreel.model.suspect import (
    LONGEST_PHRASE,
    Cut,
    Repeat,
    confidence,
    cut_loops,
    language_p,
    longest_repeat,
    speech_s,
    suspect_marks,
)
from unreel.model.words import Probe
from unreel.settings import Settings
from unreel.source import Source
from unreel.store import Record, try_lock

GARDEN_TIPS = (
    "If your tomatoes split, you are watering them too much at once. "
    "In fact, a dry week followed by a flood is the usual cause. "
    "Now, if you can't water every day, that's fine. "
    "I made a table that shows how much water each plant needs in a week. "
    "Take a screenshot of this and keep it by the garden tap."
)
JAPANESE_DIALOGUE = (
    "今日はいい天気ですね 公園まで歩いて行こうか それともカフェでコーヒーを飲む "
    "私は散歩がいいな じゃあ行こう 帰りにパンを買って 夜は映画を見よう よろしくね"
)
KOREAN_LOOP = "아 " * 27 + "에"
SIX_THINGS_IN_ONE_BOX = "And the reason is that this box holds this, this, this, this, this, and this all at once."


def chunk(text, seconds, lang="en", index=0, **more):
    start = index * 600.0
    segments = [{"start": start, "end": start + min(seconds, 30.0), "text": text}] if text else []
    return {
        "index": index,
        "start": start,
        "end": start + seconds,
        "source": "whisper",
        "lang": lang,
        "lines": segments,
        **more,
    }


def rules(*chunks, hint=None):
    return [mark.rule for mark in suspect_marks(list(chunks), hint)]


@pytest.mark.parametrize(
    "text, seconds, expected",
    [
        *(
            pytest.param(text, seconds, expected, id=f"transcripts_of_the_shapes_seen_in_the_library-{i}")
            for i, (text, seconds, expected) in enumerate(
                [
                    ("Bye.", 55.0, ["few_words"]),
                    (GARDEN_TIPS, 19.4, []),
                    (JAPANESE_DIALOGUE, 77.0, []),
                    (KOREAN_LOOP, 52.0, ["few_words", "loop_cut"]),
                    (SIX_THINGS_IN_ONE_BOX, 6.0, []),
                    ("ありがとう" * 30, 60.0, ["few_words", "loop_cut"]),
                ]
            )
        ),
        *(
            pytest.param("no way " * times, 5.0, expected, id=f"a_phrase_is_a_loop_from_10_times_in_a_row-{times}")
            for times, expected in [(9, []), (10, ["loop_cut"])]
        ),
        pytest.param("iPhoneを買いました", 15.0, [], id="latin_letters_next_to_japanese_do_not_hide_its_words"),
    ],
)
def test_the_rules_a_transcript_breaks(text, seconds, expected):
    assert rules(chunk(text, seconds)) == expected


def test_a_loop_that_starts_inside_an_earlier_repeat_is_counted_in_full():
    assert cut_loops("yes no yes " + "no maybe " * 10) == ("yes no yes no maybe ", [Cut("no maybe", 10)])


def every_repeat(words):
    for size in range(1, LONGEST_PHRASE + 1):
        for at in range(len(words) - size + 1):
            times = 1
            while words[at + times * size : at + (times + 1) * size] == words[at : at + size]:
                times += 1
            yield Repeat(times, at, size)


def test_the_longest_repeat_is_the_most_copies_of_any_phrase_shortest_then_earliest():
    draw = random.Random(243)
    for _ in range(3000):
        words = []
        for _ in range(draw.randint(1, 4)):
            phrase = draw.choices("abc", k=draw.randint(1, LONGEST_PHRASE))
            words += phrase * draw.randint(1, 12)
        most = max(every_repeat(words), key=lambda r: (r.times, -r.size, -r.at))
        expected = most if most.times > 1 else Repeat(1, 0, 0)
        assert longest_repeat(words) == expected, words


HALF = len(JAPANESE_DIALOGUE) // 2


@pytest.mark.parametrize(
    "passaged, expected",
    [
        pytest.param(
            {**chunk("", 10.0), "lines": [{"start": float(i), "end": i + 1.0, "text": "no way"} for i in range(10)]},
            ["repeats"],
            id="a_loop_across_passages_is_marked_as_repeats",
        ),
        pytest.param(
            {
                **chunk("", 77.0, lang="ja"),
                "lines": [
                    {"start": 0.0, "end": 28.0, "text": JAPANESE_DIALOGUE[:HALF]},
                    {"start": 49.0, "end": 77.0, "text": JAPANESE_DIALOGUE[HALF:]},
                ],
            },
            [],
            id="a_dialogue_with_long_pauses_in_passages_of_its_own_is_not_suspect",
        ),
        *(
            pytest.param(
                {**chunk("", seconds), "lines": [{"start": 0.0, "end": seconds, "text": GARDEN_TIPS}]},
                expected,
                id=f"a_passage_is_stretched_over_10_s_of_silence-{seconds}",
            )
            for seconds, expected in [(40.0, []), (40.1, ["stretched"])]
        ),
    ],
)
def test_the_rules_passages_break(passaged, expected):
    assert rules(passaged) == expected


@pytest.mark.parametrize(
    "spoken, hint, expected",
    [
        *(
            pytest.param(
                chunk("", 40.0, speech_s=heard),
                None,
                expected,
                id=f"no_words_is_suspect_only_when_speech_was_detected-{heard}",
            )
            for heard, expected in [(12.5, ["no_words"]), (0.0, []), (None, [])]
        ),
        *(
            pytest.param(
                chunk(GARDEN_TIPS, 19.4, lang=heard),
                hint,
                expected,
                id=f"language_is_compared_with_the_hint-{heard}-{hint}",
            )
            for heard, hint, expected in [
                ("ko", "en", ["language"]),
                ("iw", "he", []),
                ("en", "en-US", []),
                ("ko", None, []),
            ]
        ),
        pytest.param(
            chunk("", 40.0, lang="en", speech_s=0.0),
            "he",
            [],
            id="a_chunk_with_no_speech_has_no_language_to_compare",
        ),
    ],
)
def test_no_words_and_language_are_suspect_only_against_speech_and_a_hint(spoken, hint, expected):
    assert rules(spoken, hint=hint) == expected


def test_site_captions_are_not_judged():
    captions = {"source": "captions", "lang": "en", "lines": [{"start": 0.0, "end": 900.0, "text": "Bye."}]}
    assert suspect_marks([captions], "en") == []


def test_a_suspect_mark_names_the_chunk_and_its_span():
    (mark,) = suspect_marks([chunk(GARDEN_TIPS, 19.4, index=0), chunk("Thank you.", 600.0, index=1)], None)
    assert (mark.rule, mark.chunk, mark.measured, mark.limit) == ("few_words", 1, 0.2, 20)
    assert mark.note.startswith("600 to 1200 s: 2 words in 600 s of audio")


@pytest.mark.parametrize(
    "line, seconds",
    [
        ("whisper_vad: total duration of speech segments: 1.27 seconds", 1.27),
        ("whisper_vad_segments_from_probs: Final speech segments after filtering: 0", 0.0),
        ("whisper_print_timings:     load time =   376.46 ms", None),
    ],
)
def test_speech_seconds_come_from_real_whisper_log_lines(line, seconds):
    assert speech_s(f"whisper_vad: VAD is enabled, processing speech segments only\n{line}\n") == seconds


def test_language_probability_comes_from_a_real_whisper_log_line():
    assert language_p("whisper_full_with_state: auto-detected language: en (p = 0.963283)\n") == 0.963
    assert language_p("whisper_print_timings:     load time =   376.46 ms\n") is None


def finished(settings, id, text, seconds, gaps=()):
    record = Record(settings, id)
    record.chunks.mkdir(parents=True)
    heard = chunk(text, seconds)
    (record.chunks / "0000.json").write_text(json.dumps(heard, ensure_ascii=False))
    record.transcript_file.write_text("".join(json.dumps(seg) + "\n" for seg in heard["lines"]))
    record.update(
        state="done", stage="record", lang=None, gaps=list(gaps), error=None, source={"kind": "url", "ref": id}
    )
    return record


def test_a_suspect_job_still_ends_done_with_the_suspect_mark_in_its_gaps_and_log(tmp_path, monkeypatch, events):
    record = Record(Settings(library=tmp_path / "library"), "abc")
    record.chunks.mkdir(parents=True)
    media = tmp_path / "a.opus"
    media.write_bytes(b"audio")
    record.update(state="running", attempts=1, lang=None, gaps=[], source={"kind": "file", "ref": str(media)})
    (record.chunks / "0000.json").write_text(json.dumps(chunk("Bye.", 55.0)))
    monkeypatch.setattr("unreel.job.words.probe", lambda *_: Probe(55.0, has_audio=True, has_video=False))
    monkeypatch.setattr("unreel.job.words.transcribe", lambda *_: None)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    _pipeline(Job(record, time.monotonic() + 60, -1), Source("abc", "file", str(media)))
    status = record.status()
    assert status is not None
    assert status["state"] == "done"
    assert status["gaps"] == ["suspect: 0 to 55 s: 1 word in 55 s of audio. Likely music, or speech that was missed"]
    (event,) = events(record, "suspect")
    assert (event["rule"], event["chunk"], event["measured"], event["limit"]) == ("few_words", 0, 1.1, 20)


def test_recheck_marks_old_records_once_and_drops_suspect_marks_that_no_longer_hold(tmp_path, events):
    settings = Settings(library=tmp_path)
    music = finished(settings, "music", "Bye.", 55.0, gaps=["no audio track"])
    talk = finished(settings, "talk", GARDEN_TIPS, 19.4, gaps=["suspect: a mark from an older rule"])
    Record(settings, "failed").folder.mkdir()
    Record(settings, "failed").update(state="failed", gaps=[])

    first = cli.recheck(settings)
    assert first == {"checked": 2, "busy": 0, "repaired": 0, "suspect": 1, "changed": 2, "rules": {"few_words": 1}}
    assert talk.status()["gaps"] == []
    assert [event["note"] for event in events(talk, "suspect_dropped")] == ["a mark from an older rule"]
    assert music.status()["gaps"] == [
        "no audio track",
        "suspect: 0 to 55 s: 1 word in 55 s of audio. Likely music, or speech that was missed",
    ]

    assert cli.recheck(settings) == {**first, "changed": 0}
    assert len(events(music, "suspect")) == 1


def test_recheck_leaves_a_record_a_job_holds_alone(tmp_path):
    music = finished(Settings(library=tmp_path), "music", "Bye.", 55.0)
    held = try_lock(music.lock_file)
    assert held is not None
    try:
        assert cli.recheck(Settings(library=tmp_path)) == {
            "checked": 0,
            "busy": 1,
            "repaired": 0,
            "suspect": 0,
            "changed": 0,
            "rules": {},
        }
    finally:
        os.close(held)
    assert music.status()["gaps"] == []


def test_recheck_expects_the_language_the_site_names_when_the_call_named_none(tmp_path):
    settings = Settings(library=tmp_path)
    talk = finished(settings, "talk", GARDEN_TIPS, 19.4)
    talk.metadata_file.write_text(json.dumps({"language": "he"}))
    assert cli.recheck(settings)["rules"] == {"language": 1}


def test_list_and_status_show_the_suspect_records(tmp_path):
    settings = Settings(library=tmp_path)
    finished(settings, "music", "Bye.", 55.0)
    finished(settings, "talk", GARDEN_TIPS, 19.4)
    cli.recheck(settings)
    (row,) = cli.listing(settings, None, True)
    assert (row["id"], row["suspect"]) == (
        "music",
        ["0 to 55 s: 1 word in 55 s of audio. Likely music, or speech that was missed"],
    )
    assert [row["suspect"] for row in cli.listing(settings, None, False) if row["id"] == "talk"] == [[]]
    assert cli.status(settings)["suspect"] == 1


def lecture_break(speech_s=None):
    passage = {"start": 7552.96, "end": 7791.34, "text": GARDEN_TIPS * 4}
    return {**chunk("", 600.0, index=12, speech_s=speech_s), "lines": [passage]}


def test_a_passage_over_a_lecture_break_is_marked_with_the_silence_it_must_hold():
    (mark,) = suspect_marks([lecture_break()], None)
    assert (mark.rule, mark.chunk, mark.measured, mark.limit) == ("stretched", 12, 208.4, 10)
    assert mark.note == (
        "7553 s: one line runs 238 s. Whisper hears at most 30 s at a time, "
        "so at least 208 s of it is audio the speech detector called silent"
    )


def test_a_suspect_mark_of_a_posts_video_names_its_item():
    (few,) = suspect_marks([chunk("Thank you.", 600.0, item=3)], None)
    assert few.note.startswith("item 3, 0 to 600 s: 2 words in 600 s of audio")
    (stretched,) = suspect_marks([{**lecture_break(), "item": 3}], None)
    assert stretched.note.startswith("item 3, 7553 s: one line runs 238 s")


def test_the_silence_in_a_passage_is_at_most_what_the_detector_cut_from_the_chunk():
    (mark,) = suspect_marks([lecture_break(speech_s=420.0)], None)
    assert mark.measured == 180.0
    assert rules(lecture_break(speech_s=595.0)) == []


def test_the_note_never_claims_more_silence_than_the_floor():
    passage = {"start": 0.0, "end": 40.6, "text": GARDEN_TIPS}
    (mark,) = suspect_marks([{**chunk("", 40.6), "lines": [passage]}], None)
    assert (mark.measured, "at least 10 s" in mark.note) == (10.6, True)


def test_confidence_is_the_mean_over_text_tokens_only():
    segment = {
        "text": " Bye.",
        "tokens": [
            {"text": "[_BEG_]", "id": 50365, "p": 0.9, "t_dtw": -1},
            {"text": " Bye", "id": 4621, "p": 0.5, "t_dtw": -1},
            {"text": ".", "id": 13, "p": 0.4, "t_dtw": -1},
            {"text": "[_TT_96]", "id": 50461, "p": 0.2, "t_dtw": -1},
        ],
    }
    assert confidence([segment]) == 0.45
    assert confidence([]) is None
