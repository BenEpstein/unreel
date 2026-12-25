import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import check
import links
import public
import real_runs
from unreel import machine
from unreel import settings as unreel_settings
from unreel.model import pins
from unreel.settings import Settings
from unreel.store import Failure

BARS = {"slower_by": 0.25, "slower_min_s": 0.5, "larger_by": 0.10, "screen_larger_min_mb": 25}
BRANCH = {"bars": BARS} | {name: {"use": name.replace("-", " ").title()} for name in real_runs.MODEL_RUN_FILES}
JOINED = [{"start": 596.0, "text": "so we join the"}, {"start": 600.0, "text": "two chunks here"}]
SLIDES = [{"start": 4.0, "ocr": "apple-vision", "text": "Revenue\n2026"}]
UNPATCHED_MACHINE_KEY = real_runs.machine_key


@pytest.fixture(autouse=True)
def screens(tmp_path, monkeypatch):
    monkeypatch.setattr(real_runs, "kept_screen", lambda sha: tmp_path / "screens" / f"{sha}.jsonl")


def jsonl(lines: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(line) + "\n" for line in lines)


def kept(sha: str, words: list[dict[str, Any]], screen: list[dict[str, Any]]) -> None:
    for file, lines in ((real_runs.kept_transcript(sha), words), (real_runs.kept_screen(sha), screen)):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(jsonl(lines))


def item(sha: str, wall_s: float = 70.0, peak_mb: int = 2200, screen_peak_mb: int | None = 130) -> real_runs.Measured:
    return {
        "state": "done",
        "failure": None,
        "transcript_sha": sha,
        "screen_sha": sha,
        "wall_s": wall_s,
        "load": None,
        "peak_mb": peak_mb,
        "screen_peak_mb": screen_peak_mb,
    }


def verdict(name: str, seen: real_runs.Measured, was: real_runs.Measured, merged: bool = False) -> check.Verdict:
    items = {other: item("main") for other in real_runs.MODEL_RUN_FILES}
    return check.model_verdict({"items": items | {name: seen}}, {"items": items | {name: was}}, BRANCH, merged)


@pytest.fixture
def mains_output():
    kept("main", JOINED, SLIDES)


@pytest.mark.usefixtures("mains_output")
@pytest.mark.parametrize(
    ("merged", "unproven"),
    [(False, ["Reel He Wiki: its words changed from main's: only the maintainer can pass that"]), (True, [])],
)
def test_one_word_changed_at_a_chunk_join_shows_the_word_and_where_and_waits_for_the_maintainer_unless_merged(
    merged, unproven
):
    kept("pr", [{"start": 596.0, "text": "so we join a"}, JOINED[1]], SLIDES)
    v = verdict("reel-he-wiki", item("pr") | {"screen_sha": "main"}, item("main"), merged)
    assert v.unproven == unproven
    assert [line for line in v.table if "Reel He Wiki, words" in line or "became" in line] == [
        "| Reel He Wiki, words | | 1 change | changed |",
        "| | | at 9:56: `the` became `a` | |",
    ]


def test_only_the_files_with_no_derivatives_or_a_transcript_never_kept_are_never_quoted():
    assert real_runs.not_quoted() == {"talk-20-ted"}


@pytest.mark.usefixtures("mains_output")
def test_a_change_in_a_file_never_quoted_says_where_and_how_much_and_shows_none_of_its_text():
    kept("pr", [{"start": 596.0, "text": "so we join a"}, {"start": 630.0, "text": "two chunks here"}], [])
    v = verdict("talk-20-ted", item("pr"), item("main"))
    assert [line for line in v.table if line.startswith("| | |")] == [
        "| | | at 9:56: 1 word became 1 word | |",
        "| | | at 10:00: a word moved to 10:30 | |",
        "| | | at 0:04: gone a line, by apple-vision | |",
        "| | | at 0:04: gone a line, by apple-vision | |",
    ]


@pytest.mark.usefixtures("mains_output")
def test_a_screen_line_read_differently_shows_the_line_gone_and_the_line_new():
    kept("pr", JOINED, [{"start": 4.0, "ocr": "apple-vision", "text": "Revenue\n2028"}])
    v = verdict("reel-he-wiki", item("main") | {"screen_sha": "pr"}, item("main"))
    assert v.unproven == ["Reel He Wiki: its screen text changed from main's: only the maintainer can pass that"]
    assert [line for line in v.table if "gone" in line or "new `" in line] == [
        "| | | at 0:04: gone `2026`, by apple-vision | |",
        "| | | at 0:04: new `2028`, by apple-vision | |",
    ]


@pytest.mark.usefixtures("mains_output")
def test_a_long_diff_shows_its_first_5_changes_and_counts_the_rest_and_a_long_change_its_first_8_words():
    kept("pr", [{"start": float(n), "text": f"keep{n} other{n}"} for n in range(9)], SLIDES)
    kept("main9", [{"start": float(n), "text": f"keep{n} word{n}"} for n in range(9)], SLIDES)
    v = verdict("reel-he-wiki", item("pr") | {"screen_sha": "main"}, item("main9"))
    assert len([line for line in v.table if "became" in line]) == 5
    assert "| | | and 4 more | |" in v.table
    kept("long", [{"start": 0.0, "text": " ".join(f"w{n}" for n in range(12))}], SLIDES)
    v = verdict("reel-he-wiki", item("long") | {"screen_sha": "main"}, item("main"))
    assert "| | | at 9:56: `so we join the two chunks here` became `w0 w1 w2 w3 w4 w5 w6 w7 …` | |" in v.table


@pytest.mark.usefixtures("mains_output")
@pytest.mark.parametrize(
    ("was", "seen", "worse"),
    [
        ({"wall_s": 70.0}, {"wall_s": 87.4}, []),
        ({"wall_s": 70.0}, {"wall_s": 87.6}, ["Reel He Wiki is slower: 87.6 s against 70.0 s"]),
        ({"peak_mb": 2200}, {"peak_mb": 2420}, []),
        ({"peak_mb": 2200}, {"peak_mb": 2421}, ["Reel He Wiki needs more memory: 2,421 MB against 2,200 MB"]),
        ({"screen_peak_mb": 100}, {"screen_peak_mb": 125}, []),
        (
            {"screen_peak_mb": 100},
            {"screen_peak_mb": 126},
            ["Reel He Wiki's OCR needs more memory: 126 MB against 100 MB"],
        ),
        ({"screen_peak_mb": 2459}, {"screen_peak_mb": 2700}, []),
        (
            {"screen_peak_mb": 2459},
            {"screen_peak_mb": 2706},
            ["Reel He Wiki's OCR needs more memory: 2,706 MB against 2,459 MB"],
        ),
    ],
)
def test_a_size_file_is_worse_only_past_both_its_share_and_its_floor(was, seen, worse):
    assert verdict("reel-he-wiki", item("main") | seen, item("main") | was).worse == worse


@pytest.mark.usefixtures("mains_output")
def test_time_and_memory_count_only_on_the_size_files():
    v = verdict("reel-music-spring", item("main", wall_s=9.0, peak_mb=4000), item("main", wall_s=1.2))
    music = [
        line for line in v.table if line.startswith("| Reel Music Spring, ") and ("time" in line or "memory" in line)
    ]
    assert (v.state, music) == ("Green", [])


@pytest.mark.usefixtures("mains_output")
@pytest.mark.parametrize(
    ("failure", "state", "said", "shown"),
    [
        (
            "whisper_error",
            "Red",
            "Reel He Wiki failed: whisper_error",
            "| Reel He Wiki | | failed: whisper_error | worse |",
        ),
        *(
            (
                failure,
                "Not proven",
                f"Reel He Wiki did not run: {failure}",
                f"| Reel He Wiki | | not run: {failure} | |",
            )
            for failure in ("no_headroom", "stopped", "not_set_up")
        ),
    ],
)
def test_a_file_that_failed_is_red_unless_the_mac_was_not_ready(failure, state, said, shown):
    v = verdict("reel-he-wiki", {"state": "failed", "failure": failure}, item("main"))
    assert (v.state, [*v.worse, *v.unproven]) == (state, [said])
    assert [line for line in v.table if line.startswith("| Reel He Wiki |")] == [shown]


def test_every_file_of_the_model_run_is_a_public_file_of_the_baseline_and_the_size_files_are_among_them():
    baseline = json.loads((real_runs.CHECKOUT / check.BASELINE_FILE).read_text())
    assert set(real_runs.SIZE_FILES) <= set(real_runs.MODEL_RUN_FILES) <= set(baseline)
    assert set(real_runs.MODEL_RUN_FILES) <= set(json.loads(public.SOURCES.read_text()))


def benchmark_result(tmp_path: Path, runs: dict[str, Any], stopped: str | None = None) -> Path:
    for name in runs:
        (tmp_path / f"{name}.1.jsonl").write_text(jsonl(JOINED))
        (tmp_path / f"{name}.1.screen.jsonl").write_text(jsonl([*SLIDES, {"start": 1.0, "ocr": "o", "text": name}]))
    file = tmp_path / "result.json"
    file.write_text(json.dumps({"stopped": stopped, "runs": runs}))
    return file


def test_a_benchmark_run_is_read_with_each_finished_file_s_words_and_screen_text_kept_by_their_hash(tmp_path):
    done = {"state": "done", "failure": None, "wall_s": 8.0, "peak_mb": 1900, "machine": {"load": [1.0, 2.0]}}
    runs = {
        "reel-en-nasa": [done | {"stages": {"screen": {"peak_mb": 120}}}],
        "talk-20-ted": [done | {"stages": {}}],
        "reel-he-wiki": [{"state": "failed", "failure": "whisper_error"}],
    }
    read = real_runs.read_runs(benchmark_result(tmp_path, runs))
    assert "items" in read
    found = read["items"]
    assert found["reel-he-wiki"] == {"state": "failed", "failure": "whisper_error"}
    nasa, ted = found["reel-en-nasa"], found["talk-20-ted"]
    assert (nasa["screen_peak_mb"], ted["screen_peak_mb"], nasa["load"]) == (120, None, [1.0, 2.0])
    assert nasa["transcript_sha"] == ted["transcript_sha"] != nasa["screen_sha"] != ted["screen_sha"]
    assert real_runs.kept_transcript(nasa["transcript_sha"]).read_text() == jsonl(JOINED)
    assert "reel-en-nasa" in real_runs.kept_screen(nasa["screen_sha"]).read_text()
    stopped = real_runs.read_runs(benchmark_result(tmp_path, {"talk-20-ted": []}, "memory pressure"))
    assert stopped == {"not_run": "the benchmark run stopped early: memory pressure"}


def answered(stdout: str = "", code: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_a_model_run_waits_for_the_mac_and_runs_the_checkout_s_benchmark_or_names_what_stopped_it(
    tmp_path, monkeypatch
):
    holders = iter(["job a holds the machine", None])
    monkeypatch.setattr(machine, "holder", lambda: next(holders, None))
    monkeypatch.setattr(real_runs, "sleep", lambda seconds: None)
    monkeypatch.setattr(real_runs, "machine_problem", lambda at: None)
    ran: list[list[str]] = []
    result = benchmark_result(tmp_path, {})

    def run(command, **kwargs):
        ran.append(command)
        return answered(f"round 1 of 1: talk-20-ted\nevery run: {result}\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert real_runs.run_files(["talk-20-ted"], Path("/main")) == {"items": {}}
    assert ran[0][:5] == [f"/main/{real_runs.VENV_PYTHON}", "/main/hooks/benchmark.py", "run", "--only", "talk-20-ted"]
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: answered("", 3, "no tools folder\n"))
    no_tools = {"not_run": "benchmark.py exit 3: no tools folder"}
    assert real_runs.run_files(["talk-20-ted"], real_runs.CHECKOUT) == no_tools
    monkeypatch.setattr(real_runs, "machine_problem", lambda at: "not set up")
    assert real_runs.run_files(["talk-20-ted"], real_runs.CHECKOUT) == {"not_run": "machine not ready: not set up"}


def test_the_check_waits_for_the_mac_naming_its_holder_once_and_only_up_to_its_limit(monkeypatch, capsys):
    holders = iter(["job a holds the machine"] * 2)
    monkeypatch.setattr(machine, "holder", lambda: next(holders, None))
    slept: list[float] = []
    monkeypatch.setattr(real_runs, "sleep", slept.append)
    monkeypatch.setattr(real_runs, "MAC_WAIT_S", 60)
    real_runs.wait_for_the_mac()
    assert slept == [real_runs.MAC_POLL_S] * 2
    assert capsys.readouterr().out == "check: waiting up to 60 s for the Mac: job a holds the machine\n"
    monkeypatch.setattr(machine, "holder", lambda: "job b holds the machine")
    monkeypatch.setattr(real_runs, "MAC_WAIT_S", 0)
    real_runs.wait_for_the_mac()
    assert slept == [real_runs.MAC_POLL_S] * 2


def test_doctor_s_problems_are_named_without_their_details_and_no_report_stops_the_check(monkeypatch):
    report = {"problems": ['not set up: {"missing": ["whisper-cli"]}', "memory pressure is high"]}
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: answered(json.dumps(report)))
    assert real_runs.machine_problem(Path("/checkout")) == "not set up; memory pressure is high"
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: answered("doctor crashed", 1, "a traceback"))
    with pytest.raises(SystemExit, match=r"verify\.py doctor gave no report .*: a traceback"):
        real_runs.machine_problem(Path("/checkout"))


def test_a_child_of_the_check_reads_the_live_settings_and_no_git_or_venv_of_the_hook(monkeypatch):
    monkeypatch.setenv("UNREEL_SETTINGS", "/elsewhere.toml")
    monkeypatch.setenv("VIRTUAL_ENV", "/repo/.venv")
    monkeypatch.setenv("GIT_DIR", "/repo/.git")
    monkeypatch.setenv("HOME", "/home")
    env = real_runs.clean_env()
    assert not {"UNREEL_SETTINGS", "GIT_DIR", "VIRTUAL_ENV"} & env.keys()
    assert env["HOME"] == "/home"


class LinksCheck:
    def __init__(self, lines: list[str], code: int):
        self.stdout, self.stderr, self.code = iter(lines), io.StringIO("Traceback: a crash"), code

    def wait(self):
        return self.code


@pytest.mark.parametrize("code", [0, 1])
def test_the_download_check_reads_each_kind_s_line_and_stops_on_a_crash_of_links_py(monkeypatch, capsys, code):
    lines = [
        '{"name": "x-video", "outcome": "pass", "seen": null}\n',
        '{"name": "tiktok", "outcome": "blocked", "seen": "b"}\n',
    ]
    monkeypatch.setattr(real_runs, "machine_problem", lambda at: None)
    monkeypatch.setattr(subprocess, "Popen", lambda command, **kwargs: LinksCheck(lines, code))
    if code:
        with pytest.raises(SystemExit, match=r"links\.py check failed: Traceback: a crash"):
            real_runs.download_check()
        return
    assert [ran["outcome"] for ran in real_runs.download_check()] == ["pass", "blocked"]
    assert "check: the download check, tiktok: blocked" in capsys.readouterr().out


def test_the_download_check_starts_none_while_the_mac_is_held(monkeypatch):
    monkeypatch.setattr(machine, "holder", lambda: "job a holds the machine")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("started links.py"))
    assert real_runs.download_check() == [
        {"name": "the download check", "outcome": "not_started", "seen": "machine not ready: job a holds the machine"}
    ]


def seen_as(kind: links.Kind, **changed: Any) -> links.Seen:
    seen = links.Seen(kind.source_type, kind.says, kind.items, kind.length_s, kind.sound, kind.captions, kind.picture)
    return seen._replace(**changed)


@pytest.mark.parametrize(
    ("name", "got", "outcome", "unproven"),
    [
        (
            "x-video",
            Failure("no_video", "ERROR: [twitter] 100: No video could be found in this tweet"),
            "no_video",
            True,
        ),
        ("x-video", Failure("no_video", "the video has no format to download"), "fail", False),
        ("x-video", Failure("no_headroom", "memory stayed low"), "not_started", True),
        ("x-video", Failure("fetch_error", "No video could be found in this tweet"), "fail", False),
        ("youtube-video", seen_as(links.KINDS["youtube-video"], source_type="text post"), "fail", False),
        ("x-video", seen_as(links.KINDS["x-video"], source_type="image post"), "no_video", True),
        ("x-video", seen_as(links.KINDS["x-video"]), "pass", False),
        ("instagram-reel", Failure("blocked", "asks for a login"), "blocked", True),
    ],
)
def test_a_failed_link_kind_is_red_and_a_block_x_s_no_video_or_a_busy_mac_is_not_proven(
    monkeypatch, capsys, name, got, outcome, unproven
):
    monkeypatch.setattr(links, "checked", lambda want: (got, {}))
    links.check([name], record=False, as_json=True)
    done = json.loads(capsys.readouterr().out)
    assert (done["name"], done["outcome"]) == (name, outcome)
    v = check.download_verdict([done])
    assert (v.worse, bool(v.unproven)) == ([f"{name} failed"] if outcome == "fail" else [], unproven)


def test_the_model_runs_key_is_the_same_whichever_ocr_swift_a_checkout_built(tmp_path, monkeypatch):
    settings = Settings(tools=tmp_path / "tools")
    monkeypatch.setattr(unreel_settings, "load", lambda: settings)
    monkeypatch.setattr(unreel_settings, "OCR_BUILD", "main's")
    models = [pin.at(settings.models).file for pin in pins.EVERY_DEFAULT]
    for file in [settings.ffmpeg, settings.whisper_cli, settings.llama_server, settings.ocr_tool, *models]:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    mains = UNPATCHED_MACHINE_KEY()
    monkeypatch.setattr(unreel_settings, "OCR_BUILD", "a worktree's")
    settings.ocr_tool.parent.mkdir()
    settings.ocr_tool.touch()
    assert UNPATCHED_MACHINE_KEY() == mains
