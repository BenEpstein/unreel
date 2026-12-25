"""The benchmark: a fixed set of files run through the same job as `unreel '<link>'`, timed and judged.

Run with `uv run --locked python hooks/benchmark.py <command>`, from the checkout whose code it measures.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from time import sleep
from typing import Any, NamedTuple, TypedDict

import accuracy
import fetch_link
from unreel import cli, machine
from unreel import settings as settings_module
from unreel.job import stop
from unreel.machine import unwind_on_sigterm
from unreel.model import models, pins
from unreel.settings import Settings
from unreel.source import is_url, source_for
from unreel.store import (
    Failure,
    Record,
    fold,
    is_locked,
    read_json,
    read_jsonl,
    records,
    try_lock,
    write_json,
)

SAMPLE_EVERY_S = 1.0
LOCK_POLL_S = 0.02
PRESSURE_PATIENCE_S = 10
LONG_MINUTES = 10
GPU_BOUND_FROM = 80
CPU_BOUND_FROM = 0.9
TOO_SHORT_TO_READ_S = 0.5
Start = Callable[[Settings, Path, str | None], Record]


class BenchmarkFile(TypedDict):
    name: str
    file: str
    id: str
    audio_s: float
    lang: str | None
    repeats: int
    kit: accuracy.Cut | None
    origin: str | None


class Spread(TypedDict):
    median: float
    min: float
    max: float
    spread: float | None


class Stage(TypedDict):
    outcome: str
    wall_s: float
    wall_per_audio: float
    peak_mb: int | None
    step: str | None
    cores: float | None
    machine_gpu: float | None


class Screen(TypedDict):
    sha: str
    lines: int


class Run(TypedDict):
    state: str
    failure: str | None
    detail: str | None
    wall_s: float | None
    wall_per_audio: float | None
    stages: dict[str, Stage]
    peak_mb: int | None
    chunks: dict[str, Any] | None
    guards: list[dict[str, Any]]
    gaps: list[str]
    segments: int
    words: int
    text_sha: str
    screen: Screen | None
    machine: dict[str, Any]
    reference: dict[str, Any]


class Sample(NamedTuple):
    at: datetime
    pressure: int
    swap_mb: float
    load: float
    machine_gpu: int | None


class Watched(NamedTuple):
    record: Record
    samples: list[Sample]
    stopped: str | None


def manifest_file(settings: Settings) -> Path:
    return settings.benchmark / "manifest.json"


def benchmark_files(settings: Settings) -> list[BenchmarkFile]:
    file = manifest_file(settings)
    if not file.exists():
        raise SystemExit(f"no benchmark set in {settings.benchmark}. Add files with `hooks/benchmark.py add`")
    found: list[BenchmarkFile] = read_json(file)
    return found


def add(
    settings: Settings,
    name: str,
    source: str,
    lang: str | None,
    repeats: int,
    cut: accuracy.Cut | None,
    origin: str | None,
) -> BenchmarkFile:
    with _one_benchmark(settings):
        manifest = manifest_file(settings)
        known: list[BenchmarkFile] = read_json(manifest) if manifest.exists() else []
        link = is_url(source)
        kept = settings.benchmark / "media" / f"{name}{fetch_link.SUFFIX if link else Path(source).suffix}"
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", name)
            or any(benchmark_file["name"] == name for benchmark_file in known)
            or kept.exists()
        ):
            raise SystemExit(
                f"{name}: a benchmark file name is lower case letters, digits, dots and dashes, and is used once"
            )
        with fetch_link.fetched(settings, source) if link else nullcontext(Path(source)) as file:
            probed = subprocess.run(
                [settings.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", file],
                capture_output=True,
                text=True,
            )
            length = probed.stdout.strip()
            if probed.returncode != 0 or not re.fullmatch(r"\d+(\.\d+)?", length) or not float(length):
                said = (probed.stderr or probed.stdout).strip()[-300:]
                raise SystemExit(f"ffprobe finds no length for {file}: {said}")
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, kept)
        benchmark_file: BenchmarkFile = {
            "name": name,
            "file": kept.name,
            "id": source_for(str(kept)).id,
            "audio_s": round(float(length), 2),
            "lang": lang,
            "repeats": repeats,
            "kit": cut,
            "origin": origin,
        }
        write_json(manifest, [*known, benchmark_file])
        return benchmark_file


def _plain(settings: Settings) -> dict[str, Any]:
    return {name: str(value) if isinstance(value, Path) else value for name, value in asdict(settings).items()}


def use_benchmark_library(settings: Settings, other_models: dict[pins.Role, str] | None = None) -> Settings:
    named = {role: pins.default(role) for role in pins.ROLES} | (other_models or {})
    library = models.with_models(replace(settings, library=settings.benchmark_library, with_hebrew=True), named)
    for role in pins.ROLES:
        try:
            models.model(library, role)
        except Failure as failure:
            raise SystemExit(f"--model {role}: {failure.detail}. A benchmark run never sets a model up") from None
    # Checkouts on older code share this folder and write their own names into it, so each run starts it empty.
    while held := [record.id for record in records(library) if is_locked(record.lock_file)]:
        print(f"waiting: the worker of an earlier benchmark run still holds {held[0]}", flush=True)
        sleep(5)
    if library.library.exists():
        shutil.rmtree(library.library)
    library.library.mkdir(parents=True)
    file = settings.benchmark / "settings.toml"
    file.write_text(settings_module.as_toml(_plain(library)))
    os.environ["UNREEL_SETTINGS"] = str(file)
    return settings_module.load()


def lock_file(settings: Settings) -> Path:
    return settings.benchmark / ".lock"


@contextmanager
def _one_benchmark(settings: Settings) -> Iterator[None]:
    settings.benchmark.mkdir(parents=True, exist_ok=True)
    lock = try_lock(lock_file(settings))
    if lock is None:
        raise SystemExit("another benchmark run is running")
    try:
        yield
    finally:
        os.close(lock)


def pressure_level() -> int:
    return int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"], text=True))


def not_quiet(settings: Settings) -> str | None:
    if lock_file(settings).exists() and is_locked(lock_file(settings)):
        return "another benchmark command holds the benchmark set"
    if (level := pressure_level()) != 1:
        return f"memory pressure is above normal, level {level}"
    return None


def sample() -> Sample:
    level = pressure_level()
    swap = subprocess.check_output(["/usr/sbin/sysctl", "-n", "vm.swapusage"], text=True)
    used = re.search(r"used = ([\d.]+)M", swap)
    if not used:
        raise SystemExit(f"cannot read the swap in use from: {swap}")
    gpu = subprocess.check_output(["/usr/sbin/ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], text=True)
    busy = [int(n) for n in re.findall(r'"Device Utilization %"=(\d+)', gpu)]
    return Sample(datetime.now().astimezone(), level, float(used[1]), os.getloadavg()[0], max(busy, default=None))


def _supervise(record: Record) -> tuple[list[Sample], str | None]:
    library = record.settings
    samples: list[Sample] = []
    stopped = None
    tight_since: float | None = None
    try:
        while is_locked(record.lock_file):
            samples.append(sample())
            now = time.monotonic()
            tight_since = None if samples[-1].pressure == 1 else (tight_since or now)
            if stopped is None and tight_since is not None and now - tight_since > PRESSURE_PATIENCE_S:
                stopped = f"memory pressure stayed above normal for over {PRESSURE_PATIENCE_S} s"
                stop(library)
            while is_locked(record.lock_file) and time.monotonic() - now < SAMPLE_EVERY_S:
                sleep(LOCK_POLL_S)
    finally:
        if is_locked(record.lock_file):
            stop(library)
            while is_locked(record.lock_file):
                sleep(0.2)
    return samples, stopped


def measure(watched: Watched, audio_s: float, references: list[accuracy.Reference]) -> Run:
    record, samples = watched.record, watched.samples
    events = read_jsonl(record.events.record_file)
    stages: dict[str, dict[str, Any]] = {}
    tools: dict[str, list[dict[str, Any]]] = {}
    open_stage: str | None = None
    turn = ended = None
    chunks = [event for event in events if event["event"] == "chunk"]
    for event in events:
        match event["event"]:
            case "stage_start":
                open_stage = event["stage"]
                stages[open_stage] = {"began": event["ts"]}
            case "tool" if (stage := event.get("stage", open_stage)) is not None:
                tools.setdefault(stage, []).append(event)
            case "stage_end" if open_stage is not None:
                stages[open_stage].update(ended=event["ts"], wall_s=event["duration_s"], outcome=event["outcome"])
                open_stage = None
            case "worker_turn":
                turn = datetime.fromisoformat(event["ts"])
            case "worker_end":
                ended = datetime.fromisoformat(event["ts"])
    wall_s = _between(turn, ended) if turn and ended else None
    status = record.status()
    assert status is not None
    done = status["state"] == "done"
    lines = read_jsonl(record.transcript_file) if done else []
    text = fold(" ".join(seg["text"] for seg in lines))
    return {
        "state": status["state"],
        "failure": None if done else (status["error"]["reason"] if status["state"] == "failed" else "worker_died"),
        "detail": status["error"] and status["error"]["detail"],
        "wall_s": wall_s,
        "wall_per_audio": None if wall_s is None else round(wall_s / audio_s, 4),
        "stages": {
            name: _stage(stage, tools.get(name, []), samples, audio_s)
            for name, stage in stages.items()
            if "ended" in stage
        },
        "peak_mb": most_at_once_mb([tool for stage in tools.values() for tool in stage]),
        "chunks": {
            "count": len(chunks),
            "wall_per_audio": spread([round(chunk["wall_s"] / chunk["audio_s"], 4) for chunk in chunks]),
            "peak_mb": spread([chunk["peak_mb"] for chunk in chunks]),
        }
        if len(chunks) > 1
        else None,
        "guards": [
            {key: value for key, value in event.items() if key not in ("ts", "id", "event")}
            for event in events
            if event["event"] == "guard"
        ],
        "gaps": status["gaps"],
        "segments": len(lines),
        "words": len(text.split()),
        "text_sha": sha(text.encode()),
        "screen": _screen(record.screen_file) if done else None,
        "machine": {
            "samples": len(samples),
            "pressure_above_normal": sum(s.pressure != 1 for s in samples),
            "swap_mb": [min(s.swap_mb for s in samples), max(s.swap_mb for s in samples)] if samples else None,
            "load": [round(min(s.load for s in samples), 2), round(max(s.load for s in samples), 2)]
            if samples
            else None,
        },
        "reference": accuracy.count_errors(references, record.id, lines)._asdict(),
    }


def _between(earlier: datetime, later: datetime) -> float:
    return round((later - earlier).total_seconds(), 2)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


class ScreenLine(NamedTuple):
    start: float
    ocr: str
    text: str


def names_its_ocr(file: Path) -> bool:
    return all("ocr" in line for line in read_jsonl(file))


def screen_lines(file: Path) -> list[ScreenLine]:
    if not names_its_ocr(file):
        raise SystemExit(f"{file}: its screen text names no OCR")
    return [
        ScreenLine(line["start"], line["ocr"], text)
        for line in read_jsonl(file)
        for text in map(fold, line["text"].split("\n"))
        if text
    ]


def _screen(file: Path) -> Screen:
    return {"sha": sha(file.read_bytes()), "lines": len(screen_lines(file))}


def most_at_once_mb(tools: list[dict[str, Any]]) -> int | None:
    """A tool's start is its end less its wall time, each rounded, so two tools a thread ran back to back can seem to
    overlap by a few ms: each thread, named by the event's `stage`, counts one tool at a time."""
    spans = []
    for tool in tools:
        end = datetime.fromisoformat(tool["ts"]).timestamp()
        spans.append((tool.get("stage"), end - tool["wall_s"], end, tool["peak_mb"]))

    def held(moment: float) -> int:
        threads: dict[str | None, int] = {}
        for thread, start, end, peak in spans:
            if start <= moment < end:
                threads[thread] = max(threads.get(thread, 0), peak)
        return sum(threads.values())

    return max((held(start) for _, start, _, _ in spans), default=None)


def _stage(stage: dict[str, Any], tools: list[dict[str, Any]], samples: list[Sample], audio_s: float) -> Stage:
    began, ended = datetime.fromisoformat(stage["began"]), datetime.fromisoformat(stage["ended"])
    wall: dict[str, float] = {}
    cpu: dict[str, float] = {}
    for tool in tools:
        wall[tool["label"]] = wall.get(tool["label"], 0.0) + tool["wall_s"]
        cpu[tool["label"]] = cpu.get(tool["label"], 0.0) + tool["cpu_s"]
    step = max(wall, key=lambda name: wall[name], default=None)
    gpu = [s.machine_gpu for s in samples if began <= s.at <= ended and s.machine_gpu is not None]
    return {
        "outcome": stage["outcome"],
        "wall_s": stage["wall_s"],
        "wall_per_audio": round(stage["wall_s"] / audio_s, 4),
        "peak_mb": max((tool["peak_mb"] for tool in tools), default=None),
        "step": step,
        "cores": round(cpu[step] / wall[step], 2) if step and wall[step] else None,
        "machine_gpu": statistics.median(gpu) if gpu else None,
    }


def limiter(step: str | None, cores: float | None, machine_gpu: float | None) -> str | None:
    if step is None or cores is None:
        return None
    if machine_gpu is not None and machine_gpu >= GPU_BOUND_FROM:
        return f"GPU ({machine_gpu:.0f}% busy, {step})"
    seen = "no GPU sample" if machine_gpu is None else f"GPU {machine_gpu:.0f}% busy"
    if cores >= CPU_BOUND_FROM:
        return f"CPU ({cores:.1f} cores busy in {step}, {seen})"
    return f"not found: {step} kept {cores:.1f} cores busy, {seen}"


def spread(values: Sequence[float]) -> Spread:
    median = statistics.median(values)
    return {
        "median": median,
        "min": min(values),
        "max": max(values),
        "spread": round((max(values) - min(values)) / median, 3) if median else None,
    }


def _median(values: list[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return statistics.median(known) if known else None


def summary(benchmark_file: BenchmarkFile, runs: list[Run]) -> dict[str, Any]:
    done = [run for run in runs if run["state"] == "done" and run["wall_s"] is not None]
    stages: dict[str, Any] = {}
    for name in dict.fromkeys(name for run in done for name in run["stages"]):
        seen = [run["stages"][name] for run in done if name in run["stages"]]
        peaks = [stage["peak_mb"] for stage in seen if stage["peak_mb"] is not None]
        stages[name] = {
            "wall_s": spread([stage["wall_s"] for stage in seen]),
            "wall_per_audio": spread([stage["wall_per_audio"] for stage in seen]),
            "peak_mb": spread(peaks) if peaks else None,
            "step": seen[0]["step"],
            "cores": _median([stage["cores"] for stage in seen]),
            "machine_gpu": _median([stage["machine_gpu"] for stage in seen]),
        }
    return {
        "name": benchmark_file["name"],
        "lang": benchmark_file["lang"],
        "audio_s": benchmark_file["audio_s"],
        "runs": len(runs),
        "done": len(done),
        "failures": [run["failure"] for run in runs if run["state"] != "done"],
        "wall_s": spread([run["wall_s"] for run in done if run["wall_s"] is not None]) if done else None,
        "wall_per_audio": spread([run["wall_per_audio"] for run in done if run["wall_per_audio"] is not None])
        if done
        else None,
        "stages": stages,
        "chunks": [run["chunks"] for run in done if run["chunks"]],
        "words": sorted({run["words"] for run in done}),
        "segments": sorted({run["segments"] for run in done}),
        "distinct_texts": len({run["text_sha"] for run in done}),
        "screen_lines": sorted({run["screen"]["lines"] for run in done if run["screen"]}),
        "distinct_screens": len({run["screen"]["sha"] for run in done if run["screen"]}),
        "gaps": sorted({gap for run in done for gap in run["gaps"]}),
        "guards": sum(len(run["guards"]) for run in runs),
        "pressure_above_normal": sum(run["machine"]["pressure_above_normal"] for run in runs),
        "reference": _reference_summary(runs[0]["reference"], [run["reference"] for run in done]),
    }


def _reference_summary(first: dict[str, Any], scored: list[dict[str, Any]]) -> dict[str, Any]:
    rated = bool(first["checked"] and first["ref_words"] and scored)
    silent = bool(first["checked"] and not first["ref_words"] and scored)
    return {
        "files": first["files"],
        "checked": first["checked"],
        "unusable": first["unusable"],
        "ref_words": first["ref_words"],
        "wer": spread([round(run["word_errors"] / run["ref_words"], 4) for run in scored]) if rated else None,
        "extra_words": spread([run["word_errors"] for run in scored]) if silent else None,
    }


def _machine(runs: dict[str, list[Run]]) -> dict[str, Any] | None:
    sampled = [run["machine"] for of_item in runs.values() for run in of_item if run["machine"]["samples"]]
    if not sampled:
        return None
    return {
        "samples": sum(m["samples"] for m in sampled),
        "pressure_above_normal": sum(m["pressure_above_normal"] for m in sampled),
        "swap_mb": [min(m["swap_mb"][0] for m in sampled), max(m["swap_mb"][1] for m in sampled)],
        "load": [min(m["load"][0] for m in sampled), max(m["load"][1] for m in sampled)],
    }


def transcript_copy(out: Path, name: str, round_: int) -> Path:
    return out / f"{name}.{round_}.jsonl"


def screen_copy(out: Path, name: str, round_: int) -> Path:
    return out / f"{name}.{round_}.screen.jsonl"


def run(
    settings: Settings,
    only: list[str] | None,
    repeats: int | None,
    start: Start,
    long: str | None = None,
    other_models: dict[pins.Role, str] | None = None,
) -> tuple[dict[str, Any], Path]:
    chosen = [
        benchmark_file for benchmark_file in benchmark_files(settings) if not only or benchmark_file["name"] in only
    ]
    unknown = set(only or []) - {benchmark_file["name"] for benchmark_file in chosen}
    if unknown or not chosen:
        raise SystemExit(f"no such benchmark file in the set: {sorted(unknown)}")
    rounds = max(benchmark_file["repeats"] if repeats is None else repeats for benchmark_file in chosen)
    schedule = [
        (round_, benchmark_file)
        for round_ in range(1, rounds + 1)
        for benchmark_file in chosen
        if round_ <= (benchmark_file["repeats"] if repeats is None else repeats)
    ]
    last = _last_wall_s(settings)
    minutes = round(
        sum(last.get(benchmark_file["name"], benchmark_file["audio_s"]) for _, benchmark_file in schedule) / 60
    )
    if minutes > LONG_MINUTES and not long:
        raise SystemExit(
            f"this benchmark run would hold the Mac for about {minutes} minutes, over {LONG_MINUTES}. A proof takes "
            "about a minute: `hooks/benchmark.py run --only talk-20-ted --repeats 1`, or "
            "`hooks/check.py prove`. "
            "A longer run needs a reason, shown to everyone in `unreel status`: --long '<why>'"
        )
    unwind_on_sigterm()
    plan = {"jobs": len(schedule), "minutes": minutes, "long": long}
    with _one_benchmark(settings), machine.announce("benchmark", settings.benchmark_library, **plan):
        for benchmark_file in chosen:
            media = settings.benchmark / "media" / benchmark_file["file"]
            if source_for(str(media)).id != benchmark_file["id"]:
                name = benchmark_file["name"]
                raise SystemExit(f"{benchmark_file['file']} is not the file that was added as {name}: the set changed")
        references = accuracy.references(settings)
        library = use_benchmark_library(settings, other_models)
        started = time.strftime("%Y-%m-%dT%H-%M-%S")
        out = settings.benchmark / "results" / started
        out.mkdir(parents=True)
        before = sample()
        runs: dict[str, list[Run]] = {benchmark_file["name"]: [] for benchmark_file in chosen}
        result: dict[str, Any] = {}
        for round_, benchmark_file in schedule:
            print(f"round {round_} of {rounds}: {benchmark_file['name']}", flush=True)
            watched = _run_once(settings, library, benchmark_file, start)
            record, stopped = watched.record, watched.stopped
            measured = measure(watched, benchmark_file["audio_s"], references)
            shutil.copyfile(record.events.record_file, out / f"{benchmark_file['name']}.{round_}.events.jsonl")
            if measured["state"] == "done":
                shutil.copyfile(record.transcript_file, transcript_copy(out, benchmark_file["name"], round_))
                shutil.copyfile(record.screen_file, screen_copy(out, benchmark_file["name"], round_))
            runs[benchmark_file["name"]].append(measured)
            result = {
                "started": started,
                "set": str(settings.benchmark),
                "stopped": stopped,
                "machine_before": before._asdict() | {"at": before.at.isoformat(timespec="seconds")},
                "machine": _machine(runs),
                "settings": _plain(library),
                "models": {
                    role: found if isinstance(found := models.model(library, role), str) else found.name
                    for role in pins.ROLES
                },
                "not_the_defaults": sorted(other_models or {}),
                "items": [
                    summary(benchmark_file, runs[benchmark_file["name"]])
                    for benchmark_file in chosen
                    if runs[benchmark_file["name"]]
                ],
                "runs": runs,
            }
            write_json(out / "result.json", result)
            if stopped:
                break
        return result, out / "result.json"


def _last_wall_s(settings: Settings) -> dict[str, float]:
    last: dict[str, float] = {}
    for result in sorted((settings.benchmark / "results").glob("*/result.json")):
        last |= {done["name"]: done["wall_s"]["median"] for done in read_json(result)["items"] if done["wall_s"]}
    return last


def _run_once(real: Settings, library: Settings, benchmark_file: BenchmarkFile, start: Start) -> Watched:
    record = Record(library, benchmark_file["id"])
    for left_over in (record.folder, record.scratch):
        if left_over.exists():
            shutil.rmtree(left_over)
    try:
        record = start(library, real.benchmark / "media" / benchmark_file["file"], benchmark_file["lang"])
    except BaseException:
        stop(library)
        raise
    if record.id != benchmark_file["id"]:
        raise SystemExit(f"unreel started {record.id}, not {benchmark_file['name']}'s {benchmark_file['id']}")
    samples, stopped = _supervise(record)
    return Watched(record, samples, stopped)


def get(library: Settings, media: Path, lang: str | None) -> Record:
    command: list[str | Path] = [Path(sys.executable).with_name("unreel"), media, "--wait", "0"]
    command += ["--lang", lang] if lang else []
    done = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise SystemExit(f"unreel {media.name} exit {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}")
    return Record(library, json.loads(done.stdout)["id"])


def _named(settings: Settings, name: str) -> BenchmarkFile:
    found = [benchmark_file for benchmark_file in benchmark_files(settings) if benchmark_file["name"] == name]
    if not found:
        raise SystemExit(f"no benchmark file {name} in the set: add its media first with `hooks/benchmark.py add`")
    [benchmark_file] = found
    return benchmark_file


def add_captions(settings: Settings, name: str, file: Path, start_s: float) -> dict[str, Any]:
    with _one_benchmark(settings):
        benchmark_file = _named(settings, name)
        end_s = start_s + benchmark_file["audio_s"]
        if not (text := accuracy.captions(file.read_text(), start_s, end_s)):
            raise SystemExit(f"{file} holds no caption from {start_s:g} s to {end_s:g} s")
        return accuracy.add_whole(settings, name, benchmark_file["id"], benchmark_file["audio_s"], text)


def _draft(settings: Settings, benchmark_file: BenchmarkFile, out: Path) -> accuracy.Draft:
    file = transcript_copy(out, benchmark_file["name"], 1)
    if not file.exists():
        raise SystemExit(f"the run {out} has no transcript of {benchmark_file['name']}")
    if benchmark_file["kit"] is None:
        raise SystemExit(
            f"{benchmark_file['name']} is not marked for the references, and only a new file can be: add its media "
            "under another name with `hooks/benchmark.py add <name> <file> --reference passages`, then run that"
        )
    media = settings.benchmark / "media" / benchmark_file["file"]
    return accuracy.Draft(
        benchmark_file["name"],
        benchmark_file["id"],
        media,
        benchmark_file["audio_s"],
        benchmark_file["kit"],
        read_jsonl(file),
    )


def _results(settings: Settings) -> list[Path]:
    results = sorted((settings.benchmark / "results").glob("*/result.json"))
    if not results:
        raise SystemExit("no benchmark run yet: the drafts are made from its transcripts. Run one first")
    return results


def build_drafts(settings: Settings) -> dict[str, Any]:
    with _one_benchmark(settings):
        out = _results(settings)[-1].parent
        manifest = benchmark_files(settings)
        return accuracy.build(
            settings,
            [_draft(settings, benchmark_file, out) for benchmark_file in manifest if benchmark_file["kit"] is not None],
        )


def add_drafts_for(settings: Settings, name: str) -> dict[str, Any]:
    with _one_benchmark(settings):
        benchmark_file = _named(settings, name)
        ran = [result.parent for result in _results(settings) if transcript_copy(result.parent, name, 1).exists()]
        if not ran:
            raise SystemExit(f"no benchmark run of {name} yet: its draft is made from one. Run it first")
        return accuracy.add_drafts(settings, _draft(settings, benchmark_file, ran[-1]))


def _range(found: Spread, unit: str = "", scale: float = 1, digits: int = 3) -> str:
    def shown(value: float) -> str:
        return f"{value * scale:,.{digits}f}"

    if found["min"] == found["max"]:
        return f"{shown(found['median'])}{unit}"
    return f"{shown(found['median'])}{unit} ({shown(found['min'])} to {shown(found['max'])})"


def _count(n: int, thing: str) -> str:
    return f"{n} {thing}" if n == 1 else f"{n} {thing}s"


def report(result: dict[str, Any], file: Path) -> str:
    before = result["machine_before"]
    lines = [
        f"benchmark run, started {result['started']}",
        *(
            [f"NOT the default models, never compared with the baseline: {result['models']}"]
            if result["not_the_defaults"]
            else []
        ),
        f"machine before the first run: load {before['load']:.2f}, memory pressure level {before['pressure']} "
        f"(1 is normal), swap in use {before['swap_mb']:,.0f} MB",
        "wall/audio and peak memory are the median over the finished runs, with the lowest and highest in brackets",
    ]
    for benchmark_file in result["items"]:
        failed = (
            f", FAILED {len(benchmark_file['failures'])}: {', '.join(benchmark_file['failures'])}"
            if benchmark_file["failures"]
            else ""
        )
        runs = _count(benchmark_file["runs"], "run")
        lines += ["", f"{benchmark_file['name']}: {benchmark_file['audio_s']:,.1f} s of audio, {runs}{failed}"]
        if not benchmark_file["done"]:
            continue
        several = benchmark_file["done"] > 1
        timed: list[tuple[str, Spread, Spread, Spread | None, str | None]]
        timed = [("whole job", benchmark_file["wall_per_audio"], benchmark_file["wall_s"], None, None)]
        timed += [
            (
                name,
                stage["wall_per_audio"],
                stage["wall_s"],
                stage["peak_mb"],
                limiter(stage["step"], stage["cores"], stage["machine_gpu"]),
            )
            for name, stage in benchmark_file["stages"].items()
        ]
        for name, ratio, wall, peak, bound in timed:
            if wall["median"] < TOO_SHORT_TO_READ_S:
                lines.append(f"  {name:<10} wall {_range(wall, ' s', digits=1)}")
                continue
            noise = f", spread {ratio['spread']:.0%}" if several and ratio["spread"] is not None else ""
            memory = f"  peak {_range(peak, ' MB', digits=0)}" if peak else ""
            lines.append(
                f"  {name:<10} wall/audio {_range(ratio)}{noise}  wall {_range(wall, ' s', digits=1)}{memory}"
                + (f"  limiter: {bound}" if bound else "")
            )
        for chunks in [] if several else benchmark_file["chunks"]:
            lines.append(
                f"  chunks     {chunks['count']} in one run: wall/audio {_range(chunks['wall_per_audio'])}, "
                f"peak {_range(chunks['peak_mb'], ' MB', digits=0)}"
            )
        texts = _sameness(benchmark_file["words"], "words", benchmark_file["distinct_texts"], "texts", several)
        lines.append(f"  text       {texts}")
        screens = _sameness(
            benchmark_file["screen_lines"], "lines", benchmark_file["distinct_screens"], "screen texts", several
        )
        lines.append(f"  screen     {screens}")
        for gap in benchmark_file["gaps"]:
            lines.append(f"  gap        {gap}")
        if benchmark_file["guards"] or benchmark_file["pressure_above_normal"]:
            lines.append(
                f"  machine    {benchmark_file['guards']} guard events, "
                f"memory pressure above normal in {benchmark_file['pressure_above_normal']} samples"
            )
        lines.append(f"  error rate {_error_rate(benchmark_file['reference'])}")
    if machine := result["machine"]:
        lines += [
            "",
            f"machine during the runs, one sample a second: memory pressure above normal in "
            f"{machine['pressure_above_normal']} of {machine['samples']} samples, swap in use "
            f"{machine['swap_mb'][0]:,.0f} to {machine['swap_mb'][1]:,.0f} MB, "
            f"load {machine['load'][0]:.2f} to {machine['load'][1]:.2f}",
        ]
    if result["stopped"]:
        lines += ["", f"STOPPED EARLY: {result['stopped']}"]
    lines += ["", f"every run: {file}"]
    return "\n".join(lines)


def _sameness(counts: list[int], unit: str, distinct: int, kind: str, several: bool) -> str:
    seen = "the same in every run" if distinct == 1 else f"{distinct} {kind}"
    return f"{'/'.join(str(n) for n in counts)} {unit}, {seen if several else 'one finished run'}"


def _error_rate(reference: dict[str, Any]) -> str:
    waiting = reference["files"] - reference["checked"]
    left = f", {_count(waiting, 'reference file')} not checked yet" if waiting else ""
    left += "".join(f", {problem}" for problem in reference["unusable"])
    files = _count(reference["files"], "reference file")
    over = f"over {reference['checked']} of {files}, {reference['ref_words']} reference words"
    if reference["wer"]:
        return f"words {_range(reference['wer'], '%', 100, 1)}, {over}{left}"
    if reference["extra_words"]:
        extra = _range(reference["extra_words"], digits=0)
        return f"{extra} words written where the reference has none, {over}{left}"
    return f"no reference{left}"


def role_model(text: str) -> tuple[pins.Role, str]:
    role, _, value = text.partition("=")
    for known in pins.ROLES:
        if role == known and value:
            return known, value
    raise argparse.ArgumentTypeError(f"{text!r} is not ROLE=MODEL, with ROLE one of {', '.join(pins.ROLES)}")


def at_least_one(text: str) -> int:
    count = int(text)
    if count < 1:
        raise ValueError(text)
    return count


def main() -> int:
    parser = argparse.ArgumentParser(prog="benchmark.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run", help="run the set: time, memory, failures and error rate per benchmark file")
    p.add_argument(
        "--only", action="append", metavar="NAME", help="run this benchmark file only. May be given more than once"
    )
    p.add_argument(
        "--repeats", type=at_least_one, help="runs per benchmark file, in place of the number stored with each"
    )
    p.add_argument("--long", metavar="WHY", help="why this run may hold the Mac over 10 minutes, shown in status")
    p.add_argument(
        "--model",
        action="append",
        type=role_model,
        metavar="ROLE=MODEL",
        help=f"measure another model, set up already, for a role: {', '.join(pins.ROLES)}. May be given once a role",
    )
    p = sub.add_parser("add", help="copy a media file into the set, or fetch a link's as a save reads it")
    p.add_argument("name")
    p.add_argument("source", help="a media file, or a link that unreel fetches as a save does")
    p.add_argument("--lang", choices=cli.LANGS, help="spoken language, when a read would name it")
    p.add_argument("--repeats", type=at_least_one, default=3, help="runs per benchmark run (default 3)")
    p.add_argument("--reference", choices=["whole", "passages"], help="how its reference is cut, if it has one")
    p.add_argument("--origin", help="where the file came from, kept in the manifest")
    p = sub.add_parser("references", help="write the drafts from the newest run. Refuses when references exist")
    p.add_argument("--add", metavar="NAME", help="add one benchmark file's drafts, from its newest run")
    p = sub.add_parser("captions", help="add captions people wrote, a .vtt file, as a benchmark file's reference")
    p.add_argument("name", help="the benchmark file, already in the set, whose audio the captions cover")
    p.add_argument("file", type=Path, help="the captions as WebVTT")
    p.add_argument(
        "--start", type=float, default=0.0, help="where the benchmark file's audio starts in the captions, in s"
    )
    args = parser.parse_args()
    settings = settings_module.load()

    match args.command:
        case "add":
            added = add(settings, args.name, args.source, args.lang, args.repeats, args.reference, args.origin)
            print(json.dumps(added, ensure_ascii=False))
        case "references":
            built = add_drafts_for(settings, args.add) if args.add else build_drafts(settings)
            print(json.dumps(built, ensure_ascii=False, indent=1))
        case "captions":
            print(json.dumps(add_captions(settings, args.name, args.file, args.start), ensure_ascii=False))
        case "run":
            other_models = dict(args.model or [])
            if len(other_models) < len(args.model or []):
                raise SystemExit("--model names one model a role")
            result, file = run(settings, args.only, args.repeats, get, args.long, other_models)
            print(report(result, file))
            return (
                1 if result["stopped"] or any(benchmark_file["failures"] for benchmark_file in result["items"]) else 0
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
