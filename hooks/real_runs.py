import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from difflib import SequenceMatcher
from pathlib import Path
from typing import IO, Any, Literal, NotRequired, TypedDict, cast, final

import benchmark
import public
from unreel import machine
from unreel import settings as unreel_settings
from unreel.model import pins
from unreel.store import fold, read_json, read_jsonl, write_json

CHECKOUT = Path(__file__).resolve().parents[1]
VENV_PYTHON = Path(".venv/bin/python")
VERIFY = Path(".claude/skills/verify/verify.py")
MAC_POLL_S = 10
MAC_WAIT_S = 1800
FOLDER = Path("~/.cache/unreel/check/model").expanduser()
MODEL_RUN_FILES = ("reel-en-nasa", "reel-music-spring", "reel-he-wiki", "talk-20-ted", "lecture-he-commons")
SIZE_FILES = ("reel-he-wiki", "talk-20-ted", "lecture-he-commons")
SHOWN = 5
MOST_WORDS = 8
NOT_QUOTED = re.compile(r"\bND\b|never kept in git")
NOT_THE_CHANGE = {"stopped", "no_headroom", "not_set_up"}

Outcome = Literal["pass", "fail", "not_started", "blocked", "no_video"]
NOT_PROVEN: tuple[Outcome, ...] = ("not_started", "blocked", "no_video")


class LinkRead(TypedDict):
    name: str
    outcome: Outcome
    seen: str | None


class Measured(TypedDict):
    """A benchmark file's run: only `state` and `failure` unless it is done."""

    state: str
    failure: str | None
    wall_s: NotRequired[float]
    load: NotRequired[list[float] | None]
    peak_mb: NotRequired[int]
    screen_peak_mb: NotRequired[int | None]
    transcript_sha: NotRequired[str]
    screen_sha: NotRequired[str]


@final
class Ran(TypedDict):
    items: dict[str, Measured]


@final
class NotRun(TypedDict):
    not_run: str


Runs = Ran | NotRun


def clean_env() -> dict[str, str]:
    dropped = ("UNREEL_SETTINGS", "VIRTUAL_ENV")
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in dropped}


# The check's lock, which every command under it holds too: a killed check frees it once they end.
LOCK: list[int] = []


def sleep(seconds: float) -> None:
    time.sleep(seconds)


def busy() -> str | None:
    return machine.holder() or benchmark.not_quiet(unreel_settings.load())


def wait_for_the_mac() -> None:
    deadline = time.monotonic() + MAC_WAIT_S
    said = None
    while (holder := busy()) and time.monotonic() < deadline:
        if holder != said:
            print(f"check: waiting up to {MAC_WAIT_S} s for the Mac: {holder}", flush=True)
            said = holder
        sleep(MAC_POLL_S)


def machine_problem(at: Path) -> str | None:
    done = subprocess.run(
        [at / VENV_PYTHON, at / VERIFY, "doctor"],
        capture_output=True,
        text=True,
        cwd=at,
        env=clean_env(),
        pass_fds=LOCK,
    )
    try:
        problems: list[str] = json.loads(done.stdout)["problems"]
    except (json.JSONDecodeError, KeyError) as error:
        raise SystemExit(f"check: verify.py doctor gave no report ({error}): {done.stderr.strip()}") from error
    return "; ".join(problem.split(": {")[0] for problem in problems) or None


def not_ready(at: Path) -> str | None:
    wait_for_the_mac()
    return busy() or machine_problem(at)


def run_files(names: list[str], at: Path) -> Runs:
    if problem := not_ready(at):
        return {"not_run": f"machine not ready: {problem}"}
    only = [arg for name in names for arg in ("--only", name)]
    command = [
        str(at / VENV_PYTHON),
        str(at / "hooks" / "benchmark.py"),
        "run",
        *only,
        "--repeats",
        "1",
        "--long",
        "check.py",
    ]
    done = subprocess.run(command, capture_output=True, text=True, env=clean_env(), pass_fds=LOCK)
    if not (found := re.search(r"^every run: (.+)$", done.stdout, re.MULTILINE)):
        return {"not_run": f"benchmark.py exit {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}"}
    return read_runs(Path(found[1]))


def read_runs(result: Path) -> Runs:
    found = read_json(result)
    if found["stopped"]:
        return {"not_run": f"the benchmark run stopped early: {found['stopped']}"}
    items: dict[str, Measured] = {}
    for name, [run] in found["runs"].items():
        if run["state"] != "done":
            items[name] = {"state": run["state"], "failure": run["failure"]}
            continue
        screen = run["stages"].get("screen")
        items[name] = {
            "state": "done",
            "failure": None,
            "wall_s": run["wall_s"],
            "load": run["machine"]["load"],
            "peak_mb": run["peak_mb"],
            "screen_peak_mb": screen["peak_mb"] if screen else None,
            "transcript_sha": kept(benchmark.transcript_copy(result.parent, name, 1), kept_transcript),
            "screen_sha": kept(benchmark.screen_copy(result.parent, name, 1), kept_screen),
        }
    return {"items": items}


def kept(file: Path, where: Callable[[str], Path]) -> str:
    sha = benchmark.sha(file.read_bytes())
    target = where(sha)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(file, target)
    return sha


def kept_screen(sha: str) -> Path:
    return unreel_settings.load().benchmark / "screens" / f"{sha}.jsonl"


def kept_transcript(sha: str) -> Path:
    return FOLDER / "transcripts" / f"{sha}.jsonl"


def machine_key() -> list[str]:
    settings = unreel_settings.load()
    models = [pin.at(settings.models).file for pin in pins.EVERY_DEFAULT]
    used = [settings.ffmpeg, settings.whisper_cli, settings.llama_server, *models]
    if missing := [str(file) for file in used if not file.exists()]:
        raise SystemExit(
            f"check: missing {missing}: run `{machine.command()} setup --with-hebrew --speech-model default "
            "--hebrew-speech-model default --hebrew-screen-model default` on this Mac"
        )
    build = subprocess.run(["/usr/bin/sw_vers", "-buildVersion"], capture_output=True, text=True, check=True)
    files = [(path, path.stat()) for path in (file.resolve(strict=True) for file in used)]
    return [build.stdout.strip(), *(f"{path} {found.st_size} {found.st_mtime_ns}" for path, found in files)]


def main_file(shape: str) -> Path:
    return FOLDER / "main" / f"{shape}.json"


def main_output(shape: str) -> dict[str, Any] | None:
    file = main_file(shape)
    return read_json(file) if file.exists() else None


def last_main() -> dict[str, Any] | None:
    files = sorted((FOLDER / "main").glob("*.json"), key=lambda file: file.stat().st_mtime_ns)
    return read_json(files[-1]) if files else None


def save_main(shape: str, commit: str, runs: Ran) -> None:
    main_file(shape).parent.mkdir(parents=True, exist_ok=True)
    write_json(main_file(shape), {"commit": commit, "items": runs["items"]})


def not_quoted() -> set[str]:
    """Files whose words no PR comment may show: no derivatives, or a transcript never kept in git."""
    sources = json.loads(public.SOURCES.read_text())
    return {name for name, source in sources.items() if NOT_QUOTED.search(source["licence"])}


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def word_changes(main_sha: str, sha: str, quoted: bool) -> list[str]:
    def told(words: list[str]) -> str:
        if not words:
            return "nothing"
        if quoted:
            return f"`{' '.join(words[:MOST_WORDS])}{' …' if len(words) > MOST_WORDS else ''}`"
        return f"{len(words)} word{'' if len(words) == 1 else 's'}"

    was, now = (
        [(word, line["start"]) for line in read_jsonl(kept_transcript(s)) for word in fold(line["text"]).split()]
        for s in (main_sha, sha)
    )
    found = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, [w for w, _ in was], [w for w, _ in now], False).get_opcodes():
        if tag != "equal":
            at = was[i1][1] if i1 < len(was) else now[j1][1]
            found.append(
                f"at {_clock(at)}: {told([w for w, _ in was[i1:i2]])} became {told([w for w, _ in now[j1:j2]])}"
            )
        else:
            found += [
                f"at {_clock(start)}: {f'`{word}`' if quoted else 'a word'} moved to {_clock(moved)}"
                for (word, start), (_, moved) in zip(was[i1:i2], now[j1:j2], strict=True)
                if start != moved
            ][:1]
    return found


def screen_changes(main_sha: str, sha: str, quoted: bool) -> list[str]:
    def lines(sha: str) -> set[tuple[float, str, str]]:
        return {
            (line["start"], line["ocr"], text)
            for line in read_jsonl(kept_screen(sha))
            for text in line["text"].split("\n")
            if text
        }

    was, now = lines(main_sha), lines(sha)
    told = [(start, "gone", ocr, line) for start, ocr, line in was - now]
    told += [(start, "new", ocr, line) for start, ocr, line in now - was]
    return [
        f"at {_clock(start)}: {what} {f'`{line}`' if quoted else 'a line'}, by {ocr}"
        for start, what, ocr, line in sorted(told)
    ]


def changes(name: str, was: Measured, seen: Measured) -> dict[str, list[str]]:
    quoted = name not in not_quoted()
    return {
        "words": word_changes(was["transcript_sha"], seen["transcript_sha"], quoted),
        "screen text": screen_changes(was["screen_sha"], seen["screen_sha"], quoted),
    }


def download_check() -> list[LinkRead]:
    if problem := not_ready(CHECKOUT):
        return [{"name": "the download check", "outcome": "not_started", "seen": f"machine not ready: {problem}"}]
    command = [str(CHECKOUT / VENV_PYTHON), str(CHECKOUT / "hooks" / "links.py"), "check", "--json"]
    running = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=clean_env(), pass_fds=LOCK
    )
    out, err = cast(IO[str], running.stdout), cast(IO[str], running.stderr)
    done: list[LinkRead] = []
    for line in out:
        done.append(json.loads(line))
        print(f"check: the download check, {done[-1]['name']}: {done[-1]['outcome']}", flush=True)
    if running.wait():
        raise SystemExit(f"check: links.py check failed: {err.read().strip()[-500:]}")
    return done
