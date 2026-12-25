import json
import os
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from program import program

import accuracy
import benchmark
import fetch_link
from unreel import machine, setup
from unreel.settings import Settings
from unreel.source import source_for
from unreel.store import Record, is_locked, read_json, try_lock, write_json, write_jsonl

T0 = datetime.fromisoformat("2026-11-23T07:00:00.000+02:00")


def at(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def sample(seconds, gpu, pressure=1):
    return benchmark.Sample(T0 + timedelta(seconds=seconds), pressure, 1900.0, 2.0, gpu)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("UNREEL_SETTINGS", "restored after the test")
    monkeypatch.setattr(benchmark, "SAMPLE_EVERY_S", 0)
    monkeypatch.setattr(benchmark, "sample", lambda: sample(0, 50))
    return Settings(library=tmp_path / "library", tools=tmp_path / "tools", min_free_disk_gb=7)


def write_events(record, events):
    record.folder.mkdir(parents=True, exist_ok=True)
    logged = [{"ts": at(second), "id": record.id, "event": event, **fields} for second, event, fields in events]
    record.events.record_file.write_text("".join(json.dumps(event) + "\n" for event in logged))


SLIDES = [{"start": 0.0, "text": "Climb A\nWhy screens", "ocr": "apple-vision"}]


def finished(record, text="one two three", words_s=8.0, screen=SLIDES):
    write_events(
        record,
        [
            (1, "worker_turn", {"waited_s": 1.0}),
            (1, "stage_start", {"stage": "words"}),
            (1, "tool", {"label": "ffmpeg", "wall_s": 1.0, "cpu_s": 0.9, "peak_mb": 40}),
            (2, "tool", {"label": "whisper", "wall_s": words_s - 2, "cpu_s": (words_s - 2) / 4, "peak_mb": 1900}),
            (1 + words_s, "stage_end", {"stage": "words", "outcome": "ok", "duration_s": words_s}),
            (1 + words_s, "stage_start", {"stage": "screen"}),
            (1 + words_s, "tool", {"label": "ocr", "wall_s": 2.0, "cpu_s": 3.0, "peak_mb": 270}),
            (3 + words_s, "stage_end", {"stage": "screen", "outcome": "ok", "duration_s": 2.0}),
            (3 + words_s, "worker_end", {"state": "done", "duration_s": 3.0 + words_s}),
        ],
    )
    record.update(state="done", error=None, gaps=[])
    record.transcript_file.write_text(json.dumps({"start": 0.0, "end": 5.0, "text": text}) + "\n")
    write_jsonl(record.screen_file, screen)


def finished_run(library, file, lang):
    record = Record(library, source_for(str(file)).id)
    finished(record)
    return record


def test_one_run_is_read_from_the_event_log(settings):
    record = Record(settings, "abc")
    finished(record)
    samples = [sample(0.5, 5), sample(3, 90), sample(5, 96), sample(8, 94), sample(10, 20)]
    run = benchmark.measure(benchmark.Watched(record, samples, None), 40.0, [])
    assert (run["state"], run["failure"], run["wall_s"], run["wall_per_audio"]) == ("done", None, 10.0, 0.25)
    assert run["stages"]["words"] == {
        "outcome": "ok",
        "wall_s": 8.0,
        "wall_per_audio": 0.2,
        "peak_mb": 1900,
        "step": "whisper",
        "cores": 0.25,
        "machine_gpu": 94,
    }
    assert (run["stages"]["screen"]["cores"], run["stages"]["screen"]["machine_gpu"]) == (1.5, 20)
    assert (run["words"], run["segments"], run["chunks"]) == (3, 1, None)


@pytest.mark.parametrize(
    "ocr_ends, ocr_stage, peak_mb",
    [(13.0, None, 2062), (7.0, "screen", 2262)],
    ids=["after_the_words", "beside_the_words"],
)
def test_a_tool_beside_the_words_counts_in_its_own_stage_and_the_job_holds_both(settings, ocr_ends, ocr_stage, peak_mb):
    record = Record(settings, "abc")
    ocr = {"label": "ocr", "wall_s": 4.0, "cpu_s": 2.0, "peak_mb": 200} | ({"stage": ocr_stage} if ocr_stage else {})
    write_events(
        record,
        [
            (1, "worker_turn", {"waited_s": 0.0}),
            (1, "stage_start", {"stage": "words"}),
            *([(ocr_ends, "tool", ocr)] if ocr_stage else []),
            (9, "tool", {"label": "whisper", "wall_s": 8.0, "cpu_s": 2.0, "peak_mb": 2062}),
            (9, "stage_end", {"stage": "words", "outcome": "ok", "duration_s": 8.0}),
            (9, "stage_start", {"stage": "screen"}),
            *([] if ocr_stage else [(ocr_ends, "tool", ocr)]),
            (ocr_ends, "stage_end", {"stage": "screen", "outcome": "ok", "duration_s": ocr_ends - 9}),
            (ocr_ends, "worker_end", {"state": "done", "duration_s": ocr_ends - 1}),
        ],
    )
    record.update(state="done", error=None, gaps=[])
    record.transcript_file.write_text(json.dumps({"start": 0.0, "end": 5.0, "text": "one"}) + "\n")
    write_jsonl(record.screen_file, SLIDES)
    run = benchmark.measure(benchmark.Watched(record, [], None), 40.0, [])
    assert (run["stages"]["words"]["peak_mb"], run["stages"]["screen"]["peak_mb"], run["peak_mb"]) == (
        2062,
        200,
        peak_mb,
    )


def test_two_tools_of_one_thread_whose_rounded_times_overlap_are_not_counted_at_once():
    ends = ["2026-12-01T08:00:10.000+02:00", "2026-12-01T08:00:14.003+02:00"]
    tools = [{"ts": ends[0], "wall_s": 10.0, "peak_mb": 2000}, {"ts": ends[1], "wall_s": 4.01, "peak_mb": 200}]
    assert benchmark.most_at_once_mb(tools) == 2000


def test_a_long_benchmark_file_reports_the_spread_between_its_chunks(settings):
    record = Record(settings, "abc")
    finished(record)
    with record.events.record_file.open("a") as log:
        for wall, peak in ((60.0, 4300), (120.0, 4700), (90.0, 5000)):
            chunk = {"ts": at(1), "id": "abc", "event": "chunk", "audio_s": 600.0, "wall_s": wall, "peak_mb": peak}
            log.write(json.dumps(chunk) + "\n")
    chunks = benchmark.measure(benchmark.Watched(record, [], None), 1800.0, [])["chunks"]
    assert chunks is not None
    assert chunks["count"] == 3
    assert chunks["wall_per_audio"] == {"median": 0.15, "min": 0.1, "max": 0.2, "spread": 0.667}
    assert (chunks["peak_mb"]["median"], chunks["peak_mb"]["max"]) == (4700, 5000)


def test_a_failed_run_keeps_its_reason_and_its_guard_events(settings):
    record = Record(settings, "abc")
    write_events(
        record,
        [
            (0, "worker_turn", {"waited_s": 0.0}),
            (0, "stage_start", {"stage": "words"}),
            (5, "guard", {"rule": "memory_limit", "measured_mb": 3100, "limit_mb": 3000}),
            (5, "stage_end", {"stage": "words", "outcome": "failed", "duration_s": 5.0}),
            (5, "worker_end", {"state": "failed", "duration_s": 5.0}),
        ],
    )
    record.update(state="failed", error={"reason": "memory", "detail": "over"}, gaps=[])
    run = benchmark.measure(benchmark.Watched(record, [], None), 40.0, [])
    assert (run["state"], run["failure"], run["segments"]) == ("failed", "memory", 0)
    assert run["guards"] == [{"rule": "memory_limit", "measured_mb": 3100, "limit_mb": 3000}]


@pytest.mark.parametrize(
    "step, cores, gpu, named",
    [
        ("whisper", 0.3, 93, "GPU (93% busy, whisper)"),
        ("ffmpeg", 1.8, 2, "CPU (1.8 cores busy in ffmpeg, GPU 2% busy)"),
        ("ocr", 0.6, 40, "not found: ocr kept 0.6 cores busy, GPU 40% busy"),
        ("probe", 0.1, None, "not found: probe kept 0.1 cores busy, no GPU sample"),
        (None, None, None, None),
    ],
)
def test_the_limiter_is_named_only_when_something_was_full(step, cores, gpu, named):
    assert benchmark.limiter(step, cores, gpu) == named


def make_set(settings, benchmark_files):
    media = settings.benchmark / "media"
    media.mkdir(parents=True)
    manifest = []
    for name, repeats in benchmark_files:
        (media / f"{name}.mp4").write_bytes(name.encode())
        manifest.append(
            {
                "name": name,
                "file": f"{name}.mp4",
                "id": source_for(str(media / f"{name}.mp4")).id,
                "audio_s": 40.0,
                "lang": None,
                "repeats": repeats,
                "kit": None,
                "origin": None,
            }
        )
    write_json(benchmark.manifest_file(settings), manifest)
    return manifest


def test_rounds_interleave_the_benchmark_files_and_every_run_starts_from_nothing(settings):
    make_set(settings, [("reel", 3), ("lecture", 1)])
    order = []

    def start(library, file, lang):
        record = Record(library, source_for(str(file)).id)
        assert not record.folder.exists()
        order.append(file.stem)
        finished(record, words_s=8.0 + 2 * order.count(file.stem))
        return record

    result, file = benchmark.run(settings, None, None, start)
    assert order == ["reel", "lecture", "reel", "reel"]
    reel, lecture = result["items"]
    assert (reel["runs"], reel["done"], lecture["runs"], reel["failures"]) == (3, 3, 1, [])
    assert reel["stages"]["words"]["wall_per_audio"] == {"median": 0.3, "min": 0.25, "max": 0.35, "spread": 0.333}
    assert (reel["stages"]["words"]["step"], reel["stages"]["words"]["cores"]) == ("whisper", 0.25)
    assert (reel["reference"]["files"], reel["reference"]["wer"]) == (0, None)
    assert read_json(file)["runs"]["reel"][2]["stages"]["words"]["wall_s"] == 14.0
    assert json.loads((file.parent / "reel.3.jsonl").read_text())["text"] == "one two three"
    assert (file.parent / "lecture.1.events.jsonl").exists()
    text = benchmark.report(result, file)
    assert "reel: 40.0 s of audio, 3 runs" in text
    assert "wall/audio 0.300 (0.250 to 0.350), spread 33%" in text
    assert "limiter: not found: whisper kept 0.2 cores busy, no GPU sample" in text
    assert "error rate no reference" in text


def test_a_worker_that_died_is_a_named_failure_and_what_ran_before_it_is_kept(settings):
    make_set(settings, [("reel", 3)])
    calls = []

    def start(library, file, lang):
        record = Record(library, source_for(str(file)).id)
        calls.append(file.stem)
        if len(calls) == 2:
            write_events(record, [(0, "worker_start", {"pid": 1})])
            record.update(state="running", error=None, gaps=[])
        else:
            finished(record)
        return record

    result, file = benchmark.run(settings, None, None, start)
    (reel,) = result["items"]
    assert (reel["runs"], reel["done"], reel["failures"]) == (3, 2, ["worker_died"])
    assert "3 runs, FAILED 1: worker_died" in benchmark.report(result, file)


def test_a_result_is_on_disk_after_every_run(settings):
    make_set(settings, [("reel", 2)])
    seen: list[int] = []

    def start(library, file, lang):
        seen.extend(
            len(read_json(saved)["runs"]["reel"]) for saved in (settings.benchmark / "results").glob("*/*.json")
        )
        return finished_run(library, file, lang)

    benchmark.run(settings, None, None, start)
    assert seen == [1]
    (saved,) = (settings.benchmark / "results").glob("*/*.json")
    assert len(read_json(saved)["runs"]["reel"]) == 2


def test_setup_refuses_between_two_benchmark_files(settings, tmp_path, monkeypatch):
    make_set(settings, [("reel", 2)])
    monkeypatch.setattr(setup, "_install", lambda *_: pytest.fail("setup installed under a benchmark"))
    refused = []

    def start(library, file, lang):
        assert not is_locked(machine.turn_file())
        with pytest.raises(SystemExit, match="a benchmark is alive") as caught:
            setup.setup(Settings(library=tmp_path / "other-library", tools=settings.tools))
        refused.append(caught.value)
        return finished_run(library, file, lang)

    benchmark.run(settings, None, None, start)
    assert len(refused) == 2


@pytest.mark.parametrize(
    "words_s, shown, not_shown",
    [
        pytest.param(8.0, ["3 words, one finished run"], ["spread"], id="one_finished_run_claims_no_spread"),
        pytest.param(0.3, ["  words      wall 0.3 s\n"], [], id="a_stage_too_short_to_read_shows_only_its_wall_time"),
    ],
)
def test_the_report_of_one_finished_run(settings, words_s, shown, not_shown):
    make_set(settings, [("reel", 1)])

    def start(library, file, lang):
        record = Record(library, source_for(str(file)).id)
        finished(record, words_s=words_s)
        return record

    text = benchmark.report(*benchmark.run(settings, None, None, start))
    assert [line for line in shown if line not in text] == []
    assert [word for word in not_shown if word in text] == []


def test_runs_go_into_the_benchmark_library_with_hebrew_and_the_default_models_and_every_other_setting_kept(settings):
    make_set(settings, [("reel", 1)])
    libraries = []

    def start(library, file, lang):
        models = (library.speech_model, library.hebrew_speech_model)
        libraries.append((library.library, library.tools, library.min_free_disk_gb, library.with_hebrew, models))
        return finished_run(library, file, lang)

    switched = replace(settings, speech_model="/elsewhere/ggml-small.bin")
    benchmark.run(switched, None, None, start)
    defaults = (Settings().speech_model, Settings().hebrew_speech_model)
    assert libraries == [(settings.benchmark / "library", settings.tools, 7, True, defaults)]
    assert not settings.library.exists()
    assert os.environ["UNREEL_SETTINGS"] == str(settings.benchmark / "settings.toml")


def test_each_run_starts_from_an_empty_benchmark_library_once_no_worker_holds_it(settings, monkeypatch):
    old = settings.benchmark / "library"
    (old / ".work").mkdir(parents=True)
    (old / "run.jsonl").write_text("")
    record = Record(replace(settings, library=old), "abc")
    record.folder.mkdir()
    lock = try_lock(record.lock_file)
    assert lock is not None
    held = [lock]
    waited = []

    def sleep(_):
        waited.append(1)
        os.close(held.pop())

    monkeypatch.setattr(benchmark, "sleep", sleep)
    library = benchmark.use_benchmark_library(settings)
    assert (library.library, list(library.library.iterdir()), waited) == (old, [], [1])


def test_a_changed_media_file_stops_the_benchmark(settings):
    make_set(settings, [("reel", 1)])
    (settings.benchmark / "media" / "reel.mp4").write_bytes(b"another cut")
    with pytest.raises(SystemExit, match="the set changed"):
        benchmark.run(settings, None, None, lambda *_: pytest.fail("ran"))


def test_only_and_repeats_choose_what_runs(settings):
    make_set(settings, [("reel", 3), ("lecture", 1)])
    order = []

    def start(library, file, lang):
        order.append(file.stem)
        return finished_run(library, file, lang)

    benchmark.run(settings, ["lecture"], 2, start)
    assert order == ["lecture", "lecture"]
    with pytest.raises(SystemExit, match="no such benchmark file"):
        benchmark.run(settings, ["talk"], None, start)


@pytest.fixture
def locked_record(settings, monkeypatch):
    library = benchmark.use_benchmark_library(settings)
    record = Record(library, "abc")
    record.folder.mkdir(parents=True)
    lock = try_lock(record.lock_file)
    assert lock is not None
    held = [lock]

    def stop(stopped):
        assert stopped.library == library.library
        os.close(held.pop())

    monkeypatch.setattr(benchmark, "stop", stop)
    monkeypatch.setattr(benchmark, "sleep", lambda _: None)
    return record, held


def test_memory_pressure_that_stays_stops_the_worker(settings, locked_record, monkeypatch):
    record, held = locked_record
    monkeypatch.setattr(benchmark, "PRESSURE_PATIENCE_S", 0)
    monkeypatch.setattr(benchmark, "sample", lambda: sample(0, 50, pressure=2))
    _, stopped = benchmark._supervise(record)
    assert stopped is not None
    assert "memory pressure" in stopped
    assert not held


def test_one_moment_of_memory_pressure_stops_nothing(settings, locked_record, monkeypatch):
    record, held = locked_record
    monkeypatch.setattr(benchmark, "PRESSURE_PATIENCE_S", 0)
    levels = [2, 1, 1]

    def take():
        level = levels.pop(0)
        if not levels:
            os.close(held.pop())
        return sample(0, 50, pressure=level)

    monkeypatch.setattr(benchmark, "sample", take)
    samples, stopped = benchmark._supervise(record)
    assert (len(samples), stopped) == (3, None)


FAKE_UNREEL = """import pathlib, sys
pathlib.Path(__file__).with_name("argv").write_text(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "--refuse":
    sys.exit("unreel: that file is gone")
print('{"id": "abc", "state": "running"}')
"""


def test_the_benchmark_starts_a_job_with_the_checkouts_own_unreel(settings, tmp_path, monkeypatch):
    unreel = tmp_path / "bin" / "unreel"
    unreel.parent.mkdir()
    program(unreel, FAKE_UNREEL)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "bin" / "python"))
    assert benchmark.get(settings, Path("/set/reel.mp4"), "he").id == "abc"
    assert (tmp_path / "bin" / "argv").read_text() == "/set/reel.mp4 --wait 0 --lang he\n"
    with pytest.raises(SystemExit, match="unreel --refuse exit 1: unreel: that file is gone"):
        benchmark.get(settings, Path("--refuse"), None)


def test_a_benchmark_stopped_early_starts_no_more_runs(settings, monkeypatch):
    make_set(settings, [("reel", 3)])
    why = "memory pressure stayed above normal for over 10 s"
    monkeypatch.setattr(benchmark, "_supervise", lambda record: ([], why))
    started = []

    def start(library, file, lang):
        started.append(file.stem)
        return finished_run(library, file, lang)

    _, file = benchmark.run(settings, None, None, start)
    assert (started, read_json(file)["stopped"]) == (["reel"], why)


def test_a_benchmark_stopped_while_unreel_starts_the_job_stops_the_job(settings, monkeypatch):
    make_set(settings, [("reel", 1)])
    stopped = []
    monkeypatch.setattr(benchmark, "stop", lambda library: stopped.append(library.library))

    def interrupted(library, media, lang):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        benchmark.run(settings, None, None, interrupted)
    assert stopped == [settings.benchmark / "library"]


def test_a_benchmark_that_dies_takes_its_worker_with_it(settings, locked_record, monkeypatch):
    record, held = locked_record

    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(benchmark, "sample", interrupted)
    with pytest.raises(KeyboardInterrupt):
        benchmark._supervise(record)
    assert not held


def test_add_copies_the_file_and_names_it_by_its_bytes(settings, tmp_path, monkeypatch):
    class Probed:
        returncode, stdout, stderr = 0, "600.02\n", ""

    monkeypatch.setattr("benchmark.subprocess.run", lambda *args, **kwargs: Probed())
    source = tmp_path / "passage.opus"
    source.write_bytes(b"ten minutes")
    first = benchmark.add(settings, "slice", str(source), "he", 3, "passages", "lecture 3")
    second = benchmark.add(settings, "slice-again", str(source), "he", 3, None, None)
    assert (first["file"], first["id"], first["audio_s"]) == ("slice.opus", source_for(str(source)).id, 600.02)
    assert (second["file"], second["id"]) == ("slice-again.opus", first["id"])
    assert [item["name"] for item in benchmark.benchmark_files(settings)] == ["slice", "slice-again"]
    with pytest.raises(SystemExit, match="used once"):
        benchmark.add(settings, "slice", str(source), "he", 3, None, None)


def test_a_link_under_a_name_already_used_is_refused_before_anything_is_fetched(settings, tmp_path, monkeypatch):
    class Probed:
        returncode, stdout, stderr = 0, "53.0\n", ""

    monkeypatch.setattr("benchmark.subprocess.run", lambda *args, **kwargs: Probed())
    source = tmp_path / "save.mp4"
    source.write_bytes(b"a reel")
    benchmark.add(settings, "reel-en-save", str(source), None, 3, "whole", None)
    monkeypatch.setattr(fetch_link, "fetched", lambda *args: pytest.fail("fetched a link it could not add"))
    with pytest.raises(SystemExit, match="used once"):
        benchmark.add(settings, "reel-en-save", "https://www.instagram.com/reel/abc/", None, 3, "whole", None)


def test_add_takes_nothing_it_cannot_measure(settings, tmp_path, monkeypatch):
    class Probed:
        returncode, stdout, stderr = 0, "N/A\n", ""

    monkeypatch.setattr("benchmark.subprocess.run", lambda *args, **kwargs: Probed())
    source = tmp_path / "notes.txt"
    source.write_text("not media")
    with pytest.raises(SystemExit, match="no length"):
        benchmark.add(settings, "notes", str(source), None, 3, None, None)
    assert not (settings.benchmark / "media" / "notes.txt").exists()
    assert not benchmark.manifest_file(settings).exists()


@pytest.mark.parametrize(
    "reference, heard, best_stretch, edits",
    [
        ("k i t t e n", "s i t t i n g", False, 3),
        ("f l a w", "l a w n", False, 2),
        ("the cat sat on the mat", "the cat sit on mat", False, 2),
        ("sat on", "the cat sat on the mat", True, 0),
        ("sat in", "the cat sat on the mat", True, 1),
        ("sat on", "the cat sat on the mat", False, 4),
        ("a b c", "x y z", True, 3),
        ("", "a b c", False, 3),
        ("", "a b c", True, 0),
    ],
)
def test_edit_distance(reference, heard, best_stretch, edits):
    assert accuracy.distance(reference.split(), heard.split(), best_stretch_of_heard=best_stretch) == edits


def lines_of(*spans):
    return [{"start": start, "end": end, "text": text} for start, end, text in spans]


def test_a_passage_ends_at_the_first_line_that_reaches_its_length():
    draft = lines_of((0, 30, "a b"), (30, 50, "c d"), (50, 95, "e f"))
    assert accuracy.passages(draft, target_s=25) == [(0, 1), (1, 3)]


def drafts(settings, cut="passages"):
    draft = lines_of((1.0, 30.0, "one two"), (30.0, 50.0, "three four"), (50.0, 70.0, "five six"))
    return [accuracy.Draft("lecture", "abc", settings.benchmark / "media" / "lecture.opus", 75.0, cut, draft)]


@pytest.fixture
def clips(monkeypatch):
    cut = []

    def clip(media, start, end, out):
        cut.append((out.name, start, end))
        out.write_bytes(b"audio")

    monkeypatch.setattr(accuracy, "_clip", clip)
    return cut


def test_the_references_are_a_clip_and_an_unchecked_draft_per_passage(settings, clips):
    built = accuracy.build(settings, drafts(settings))
    folder = accuracy.folder(settings)
    assert (built["files"], built["audio_minutes"]) == (2, 1.3)
    assert clips == [("lecture-01.m4a", 0.0, 50.3), ("lecture-02.m4a", 49.7, 75.0)]
    first = (folder / "lecture-01.txt").read_text()
    assert first == "NOT CHECKED. Delete this line when the text below matches the audio.\n\none two\nthree four\n"
    assert read_json(folder / "index.json")[0] == {
        "file": "lecture-01.txt",
        "id": "abc",
        "whole": False,
        "start": 0.0,
        "end": 50.3,
    }
    said = (folder / accuracy.INSTRUCTIONS_NAME).read_text()
    assert "holds 2 clips, about 1 minutes" in said and str(folder) in said


def test_a_second_build_never_overwrites_what_a_person_corrected(settings, clips):
    accuracy.build(settings, drafts(settings))
    corrected = accuracy.folder(settings) / "lecture-02.txt"
    corrected.write_text("five six")
    (accuracy.folder(settings) / "index.json").unlink()
    with pytest.raises(SystemExit, match="only copy"):
        accuracy.build(settings, drafts(settings))
    assert corrected.read_text() == "five six"


def test_drafts_of_nothing_are_not_built(settings, clips):
    with pytest.raises(SystemExit, match="no benchmark file"):
        accuracy.build(settings, [])
    assert not accuracy.folder(settings).exists()


def test_only_a_file_a_person_checked_counts_as_a_reference(settings, clips):
    accuracy.build(settings, drafts(settings))
    folder = accuracy.folder(settings)
    heard = lines_of((1.0, 30.0, "one too"), (30.0, 50.0, "three for"), (50.0, 70.0, "five six"))
    assert accuracy.count_errors(accuracy.references(settings), "abc", heard) == (2, 0, [], 0, 0)

    (folder / "lecture-01.txt").write_text("one {two | too}\nthree four\n")
    (folder / "lecture-02.txt").write_text("﻿five, six seven.\n", encoding="utf-8")
    scored = accuracy.count_errors(accuracy.references(settings), "abc", heard)
    assert (scored.checked, scored.unusable) == (1, ["lecture-01.txt still holds a { | } mark"])
    assert (scored.ref_words, scored.word_errors) == (3, 1)

    (folder / "lecture-01.txt").write_text("One two,\nthree four.\n")
    scored = accuracy.count_errors(accuracy.references(settings), "abc", heard)
    assert (scored.checked, scored.ref_words, scored.word_errors) == (2, 7, 3)
    assert accuracy.count_errors(accuracy.references(settings), "another item", heard) == (0, 0, [], 0, 0)

    (folder / "lecture-01.txt").write_text("One two,\nthree four.\n\nNOT CHECKED, I gave up here\n")
    assert accuracy.count_errors(accuracy.references(settings), "abc", heard).checked == 1


CAPTIONS = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:04.500 align:start position:0%
Hello <c>and</c> welcome

00:00:20.000 --> 00:00:23.000
to Tom &amp; Jerry
at the talk

00:00:41.000 --> 00:00:44.000
after the slice
"""


def test_captions_people_wrote_join_the_references_as_a_whole_reference_and_touch_nothing_else(
    settings, clips, tmp_path
):
    accuracy.build(settings, drafts(settings))
    folder = accuracy.folder(settings)
    before = {file.name: file.read_bytes() for file in folder.iterdir()}
    make_set(settings, [("talk", 1)])
    (vtt := tmp_path / "talk.en.vtt").write_text(CAPTIONS)

    benchmark.add_captions(settings, "talk", vtt, start_s=0.0)
    assert (folder / "talk.txt").read_text() == "Hello and welcome\nto Tom & Jerry\nat the talk\n"
    assert {name: (folder / name).read_bytes() for name in before if name != "index.json"} == {
        name: data for name, data in before.items() if name != "index.json"
    }
    [talk] = [reference for reference in accuracy.references(settings) if reference.file == "talk.txt"]
    heard = lines_of((0.0, 40.0, "hello and welcome to tom jerry at the talk"))
    assert accuracy.count_errors([talk], talk.id, heard).word_errors == 0
    assert len(accuracy.references(settings)) == len(json.loads(before["index.json"])) + 1
    with pytest.raises(SystemExit, match="the references have talk already"):
        benchmark.add_captions(settings, "talk", vtt, start_s=0.0)


@pytest.mark.parametrize(
    "vtt, start_s, end_s, words",
    [
        pytest.param(
            CAPTIONS,
            20.0,
            60.0,
            "to Tom & Jerry\nat the talk\nafter the slice",
            id="a_slice_from_later_in_a_talk_takes_the_captions_of_its_own_span",
        ),
        pytest.param(
            "WEBVTT\n\n1\n00:01.000 --> 00:03.000\nhello [Music]\n\nNOTE a translator's note\n\n"
            "2\n00:04.000 --> 00:06.000\nthere (Laughter)\n",
            0.0,
            10.0,
            "hello\nthere",
            id="cue_numbers_notes_and_sound_tags_never_become_reference_words",
        ),
    ],
)
def test_the_reference_words_are_the_captions_of_the_span_alone(vtt, start_s, end_s, words):
    assert accuracy.captions(vtt, start_s=start_s, end_s=end_s) == words


@pytest.mark.parametrize(
    "vtt, named",
    [
        ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nhi<00:00:01.500><c> all</c>\n", "automatic ones"),
        ("WEBVTT\n\n00:00:08.000 --> 00:00:12.000\nacross the end\n", "crosses 10 s"),
        ("WEBVTT\n\n1:00 --> 1:02\nbroken time\n", "not a WebVTT cue"),
    ],
)
def test_captions_that_cannot_be_a_fair_reference_are_refused(vtt, named):
    with pytest.raises(SystemExit, match=named):
        accuracy.captions(vtt, start_s=0.0, end_s=10.0)


def test_drafts_added_to_references_that_began_with_captions_bring_the_instructions(settings, clips):
    accuracy.add_whole(settings, "talk", "def", 60.0, "one two")
    accuracy.add_drafts(settings, drafts(settings)[0])
    assert "holds 2 clips, about 1 minutes" in (accuracy.folder(settings) / accuracy.INSTRUCTIONS_NAME).read_text()


def test_captions_for_a_benchmark_file_the_references_already_cover_are_refused(settings, clips, tmp_path):
    accuracy.build(settings, drafts(settings))
    with pytest.raises(SystemExit, match="the references have lecture already"):
        accuracy.add_whole(settings, "lecture", "abc", 75.0, "one two")


def test_a_whole_clip_is_scored_against_all_of_its_text(settings, clips):
    accuracy.build(settings, drafts(settings, cut="whole"))
    file = accuracy.folder(settings) / "lecture.txt"
    assert clips == [("lecture.m4a", 0.0, 75.0)]
    heard = lines_of((0.0, 5.0, "thanks for watching"), (5.0, 9.0, "one too three"))
    file.write_text("one two three four")
    scored = accuracy.count_errors(accuracy.references(settings), "abc", heard)
    assert (scored.ref_words, scored.word_errors) == (4, 5)

    file.write_text("")
    scored = accuracy.count_errors(accuracy.references(settings), "abc", heard)
    assert (scored.checked, scored.ref_words, scored.word_errors) == (1, 0, 6)


def scored_run(words, errors):
    return accuracy.ErrorCount(2, 2, [], words, errors)._asdict()


def test_the_report_gives_the_error_rate_only_where_a_reference_exists():
    none = accuracy.ErrorCount(17, 0, [], 0, 0)._asdict()
    summary = benchmark._reference_summary(none, [none])
    assert benchmark._error_rate(summary) == "no reference, 17 reference files not checked yet"
    no_kit = accuracy.ErrorCount(0, 0, [], 0, 0)._asdict()
    assert benchmark._error_rate(benchmark._reference_summary(no_kit, [no_kit])) == "no reference"
    some = benchmark._reference_summary(scored_run(200, 20), [scored_run(200, 20), scored_run(200, 30)])
    assert benchmark._error_rate(some) == (
        "words 12.5% (10.0 to 15.0), over 2 of 2 reference files, 200 reference words"
    )
    silent = benchmark._reference_summary(scored_run(0, 4), [scored_run(0, 4)])
    assert benchmark._error_rate(silent).startswith("4 words written where the reference has none")


def test_the_drafts_are_cut_from_the_newest_run(settings, clips):
    manifest = make_set(settings, [("lecture", 3), ("reel", 3), ("talk", 3)])
    manifest[0]["kit"], manifest[1]["kit"] = "passages", "whole"
    write_json(benchmark.manifest_file(settings), manifest)
    for stamp, said in (("2026-11-22T01-00-00", "old"), ("2026-11-23T01-00-00", "new")):
        out = settings.benchmark / "results" / stamp
        out.mkdir(parents=True)
        write_json(out / "result.json", {})
        for name, heard in (("lecture", "a b"), ("reel", "hello")):
            (out / f"{name}.1.jsonl").write_text(json.dumps({"start": 0, "end": 1, "text": f"{said} {heard}"}) + "\n")
    built = benchmark.build_drafts(settings)
    folder = accuracy.folder(settings)
    assert built["files"] == 2
    assert (folder / "lecture-01.txt").read_text().endswith("\n\nnew a b\n")
    assert (folder / "reel.txt").read_text().endswith("\n\nnew hello\n")


@pytest.mark.parametrize("worker_dies, code", [(False, 0), (True, 1)])
def test_the_exit_code_of_a_run(settings, run_cli, monkeypatch, worker_dies, code):
    make_set(settings, [("reel", 1)])

    def start(library, media, lang):
        record = Record(library, source_for(str(media)).id)
        if worker_dies:
            write_events(record, [(0, "worker_start", {"pid": 1})])
            record.update(state="running", error=None, gaps=[])
        else:
            finished(record)
        return record

    monkeypatch.setattr(benchmark, "get", start)
    assert run_cli(settings, "run", main=benchmark.main) == code


def test_only_one_benchmark_runs_at_a_time(settings):
    make_set(settings, [("reel", 1)])
    held = try_lock(settings.benchmark / ".lock")
    assert held is not None
    with pytest.raises(SystemExit, match="another benchmark run is running"):
        benchmark.run(settings, None, None, lambda *_: pytest.fail("ran"))
    os.close(held)


def test_a_plan_over_ten_minutes_needs_a_reason_and_status_shows_it(settings):
    make_set(settings, [("lecture", 1)])
    manifest = benchmark.benchmark_files(settings)
    manifest[0]["audio_s"] = 14022.62
    write_json(benchmark.manifest_file(settings), manifest)
    with pytest.raises(SystemExit, match=r"about 234 minutes, over 10\. .*--only talk-20-ted"):
        benchmark.run(settings, ["lecture"], 1, lambda *_: pytest.fail("ran"))
    shown: list[dict[str, object]] = []

    def start(library, file, lang):
        shown.extend(machine.alive_runs("benchmark"))
        return finished_run(library, file, lang)

    benchmark.run(settings, ["lecture"], 1, start, long="claims a speed number")
    assert [(run["minutes"], run["long"]) for run in shown] == [(234, "claims a speed number")]


def test_the_plan_counts_a_benchmark_file_at_the_time_its_last_run_took(settings):
    make_set(settings, [("lecture", 1)])
    manifest = benchmark.benchmark_files(settings)
    manifest[0]["audio_s"] = 14022.62
    write_json(benchmark.manifest_file(settings), manifest)
    earlier = settings.benchmark / "results" / "2026-11-24T23-33-17" / "result.json"
    earlier.parent.mkdir(parents=True)
    write_json(earlier, {"items": [{"name": "lecture", "wall_s": {"median": 300.0}}]})
    shown: list[dict[str, object]] = []

    def start(library, file, lang):
        shown.extend(machine.alive_runs("benchmark"))
        return finished_run(library, file, lang)

    result, _ = benchmark.run(settings, None, 1, start)
    assert [item["name"] for item in result["items"]] == ["lecture"]
    assert [run["minutes"] for run in shown] == [5]


def stored_run(settings, screens, repeats, name):
    def start(library, file, lang):
        record = Record(library, source_for(str(file)).id)
        if screens[0] is None:
            screens.pop(0)
            write_events(record, [(0, "worker_start", {"pid": 1})])
            record.update(state="running", error=None, gaps=[])
        else:
            finished(record, screen=screens.pop(0))
        return record

    result, file = benchmark.run(settings, None, repeats, start)
    kept = file.parent.rename(file.parent.with_name(name))
    return result, kept / file.name


def test_every_run_keeps_its_screen_text_and_the_report_says_whether_it_changed(settings):
    make_set(settings, [("talk", 1)])
    title_again = [*SLIDES, {"start": 10.0, "text": "Climb A", "ocr": "apple-vision"}]
    result, file = stored_run(settings, [SLIDES, title_again], 2, "changed")
    first, second = result["runs"]["talk"]
    assert (first["screen"]["lines"], second["screen"]["lines"]) == (2, 3)
    assert first["screen"]["sha"] != second["screen"]["sha"]
    assert (file.parent / "talk.2.screen.jsonl").read_text().count("Climb A") == 2
    assert "  screen     2/3 lines, 2 screen texts\n" in benchmark.report(result, file)
    same, again = stored_run(settings, [SLIDES, SLIDES], 2, "same")
    assert "  screen     2 lines, the same in every run\n" in benchmark.report(same, again)


def test_a_new_benchmark_files_drafts_join_the_references_and_touch_nothing_a_person_wrote(settings, clips):
    accuracy.build(settings, drafts(settings))
    folder = accuracy.folder(settings)
    (folder / "lecture-01.txt").write_text("one two, as a person heard it\n")
    before = {file.name: file.read_bytes() for file in folder.iterdir() if file.name != "index.json"}
    lecture = lines_of((1.0, 30.0, "שלום כיתה"), (30.0, 50.0, "היום נדבר"), (50.0, 70.0, "על מחשבים"))
    public = accuracy.Draft(
        "public-lecture", "def", settings.benchmark / "media" / "public.opus", 75.0, "passages", lecture
    )

    added = accuracy.add_drafts(settings, public)
    assert (added["files"], added["read"]) == (2, accuracy.INSTRUCTIONS_NAME)
    assert {name: (folder / name).read_bytes() for name in before} == before
    assert (folder / "public-lecture-01.txt").read_text() == f"{accuracy.FIRST_LINE}\n\nשלום כיתה\nהיום נדבר\n"
    new = [reference for reference in accuracy.references(settings) if reference.id == "def"]
    assert [(reference.file, reference.text) for reference in new] == [
        ("public-lecture-01.txt", None),
        ("public-lecture-02.txt", None),
    ]
    with pytest.raises(SystemExit, match="the references have public-lecture already"):
        accuracy.add_drafts(settings, public)
    with pytest.raises(SystemExit, match="the references have lecture already"):
        accuracy.add_drafts(settings, public._replace(name="lecture", id="ghi"))
    assert (folder / "lecture-01.txt").read_bytes() == before["lecture-01.txt"]
