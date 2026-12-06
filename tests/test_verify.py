import argparse
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import verify

from unreel import machine
from unreel.model import pins
from unreel.settings import Settings
from unreel.store import Failure, Record, read_json, try_lock, write_json, write_jsonl


def test_wait_gives_up_at_its_end_and_names_the_job_holding_the_mac(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.settings.load", lambda: Settings(library=tmp_path / "live"))
    monkeypatch.setattr(verify, "headroom_problem", lambda _: None)
    theirs = tmp_path / "theirs"
    assert try_lock(machine.turn_file()) is not None
    with machine.announce("job", theirs, id="abc"), pytest.raises(SystemExit) as gave_up:
        verify.wait(argparse.Namespace(minutes=0))
    checkout = Path(verify.__file__).resolve().parents[3].name
    assert f"still waiting after 0 minutes: job abc from {checkout} holds the machine since " in str(gave_up.value)


ALLOCATE = "b = bytearray(128 * 1024 * 1024); b[::4096] = b'x' * len(b[::4096]); import time; time.sleep(20)"


def test_guarded_stops_a_model_test_past_its_memory_limit(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.settings.load", lambda: Settings(library=tmp_path / "live"))
    monkeypatch.setattr(verify, "headroom_problem", lambda _: None)
    with pytest.raises(SystemExit, match=r"stopped: .* reached \d+ MB, limit 64 MB"):
        verify.guarded(argparse.Namespace(ceiling_mb=64, argv=["--", sys.executable, "-c", ALLOCATE]))
    assert try_lock(machine.turn_file()) is not None


def test_guarded_leaves_the_turn_to_a_save_that_waits_for_it_and_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.settings.load", lambda: Settings(library=tmp_path / "live"))
    monkeypatch.setattr(verify, "headroom_problem", lambda _: None)
    ran = tmp_path / "ran"
    with (
        machine.announce("waiting", tmp_path / "live", id="abc"),
        pytest.raises(SystemExit, match="job abc waits its turn"),
    ):
        verify.guarded(argparse.Namespace(ceiling_mb=64, argv=["--", "/usr/bin/touch", str(ran)]))
    assert not ran.exists()
    assert try_lock(machine.turn_file()) is not None


def test_guarded_refuses_a_memory_limit_over_unreels_highest(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.settings.load", lambda: Settings(library=tmp_path / "live"))
    with pytest.raises(SystemExit, match="over unreel's highest memory limit, 3500 MB"):
        verify.guarded(argparse.Namespace(ceiling_mb=8000, argv=["--", "true"]))


def test_the_table_for_the_pr_names_each_steps_code_no_temp_path_and_the_journeys_not_run(tmp_path, monkeypatch):
    features = tmp_path / "features"
    features.mkdir()
    for name in ("README", "get-link", "read-library", "kill-resume", "get-file"):
        (features / f"{name}.md").write_text("")
    monkeypatch.setattr(verify, "FEATURES", features)
    proof = tmp_path / "proof"
    got = {"step": "x", "argv": ["https://x.com/a/status/1"], "exit": 0, "wall_s": 41.2}
    got |= {"commit": "e" * 40, "dirty": False}
    (proof / "get-link").mkdir(parents=True)
    write_json(proof / "get-link" / "01-x.json", got | {"stdout": '{\n "id": "abc",\n "state": "done"\n}\n'})
    write_json(proof / "get-link" / "check-01-abc.json", {"checks": [{"check": "state is done", "ok": True}]})
    read = {"step": "en", "argv": ["/var/folders/xy/T/unreel-verify-1/media/en-video.mp4", "--wait", "300"]}
    (proof / "get-file").mkdir()
    write_json(proof / "get-file" / "01-en.json", got | read | {"stdout": ""})
    searched = {"step": "search", "argv": ["search", "a|b"], "exit": 1, "wall_s": 0.4, "stdout": ""}
    (proof / "read-library").mkdir()
    write_json(proof / "read-library" / "01-search.json", searched | {"commit": "f" * 40, "dirty": True})
    assert verify.table(proof, "/var/folders/xy/T/unreel-verify-1").splitlines() == [
        "| Journey | Step | Code | Command | Exit | Time | Checks |",
        "|---|---|---|---|---|---|---|",
        "| get-file | en | `eeeeeee` | `unreel '<temp>/media/en-video.mp4' --wait 300` | 0 | 41.2 s |  |",
        "| get-link | x | `eeeeeee` | `unreel https://x.com/a/status/1` | 0 | 41.2 s | all pass |",
        "| read-library | search | `fffffff` dirty | `unreel search 'a\\|b'` | 1 | 0.4 s |  |",
        "| kill-resume | | | not run | | | |",
    ]


def open_run(tmp_path, monkeypatch):
    settings = tmp_path / "settings.toml"
    settings.write_text(f'library = "{tmp_path / "library"}"\n')
    (tmp_path / "proof").mkdir()
    pointer = tmp_path / "run.json"
    pointer.write_text(f'{{"settings": "{settings}", "proof": "{tmp_path / "proof"}", "steps": 3}}')
    monkeypatch.setattr(verify, "POINTER", pointer)
    monkeypatch.setattr(verify, "UNREEL", machine.command())
    return settings


def test_setting_turns_hebrew_on_for_the_rest_of_the_run(tmp_path, monkeypatch):
    settings = open_run(tmp_path, monkeypatch)
    verify.setting(argparse.Namespace(name="with_hebrew", value="true"))
    assert verify.scratch_settings({"settings": str(settings)}).with_hebrew is True
    assert (tmp_path / "proof" / "settings-03.toml").read_text() == settings.read_text()


def test_setting_lowers_the_hebrew_ocrs_memory_limit_so_a_run_can_make_it_fail(tmp_path, monkeypatch):
    settings = open_run(tmp_path, monkeypatch)
    verify.setting(argparse.Namespace(name="screen_model_memory_limit_mb", value="200"))
    assert verify.scratch_settings({"settings": str(settings)}).screen_model_memory_limit_mb == 200


def test_setting_keeps_a_guard_where_it_is(tmp_path, monkeypatch):
    settings = open_run(tmp_path, monkeypatch)
    verify.setting(argparse.Namespace(name="screen_model_memory_limit_mb", value="3500"))
    assert verify.scratch_settings({"settings": str(settings)}).screen_model_memory_limit_mb == 3500


@pytest.mark.parametrize(
    ("name", "value", "refusal"),
    [
        (
            "memory_limit_mb",
            "64000",
            r"a run may change only \['keep_days', 'keep_pictures', 'screen_model_memory_limit_mb', 'with_hebrew'\]",
        ),
        ("with_hebrew", "yes", "with_hebrew must be true or false, got 'yes'"),
        ("screen_model_memory_limit_mb", "3501", "a run may lower it from 3500, never raise it"),
        ("screen_model_memory_limit_mb", "+3501", "a run may lower it from 3500, never raise it"),
        ("screen_model_memory_limit_mb", "lots", "screen_model_memory_limit_mb must be a whole number, got 'lots'"),
    ],
)
def test_setting_refuses_a_guard_or_a_bad_value_and_leaves_the_settings_alone(
    tmp_path, monkeypatch, name, value, refusal
):
    settings = open_run(tmp_path, monkeypatch)
    before = settings.read_text()
    with pytest.raises(SystemExit, match=refusal):
        verify.setting(argparse.Namespace(name=name, value=value))
    assert settings.read_text() == before


def test_init_builds_the_scratch_settings_on_the_file_unreel_settings_names(tmp_path, monkeypatch):
    base = tmp_path / "zero.toml"
    base.write_text(
        f'library = "{tmp_path / "zero-library"}"\ntools = "{tmp_path / "zero-tools"}"\n'
        'speech_model = "someone/whisper/ggml-small.bin"\n'
    )
    monkeypatch.setattr(verify, "BASE", str(base))
    monkeypatch.setattr(verify, "POINTER", tmp_path / "run.json")
    monkeypatch.setattr(verify, "PROOF_HOME", tmp_path / "proof")
    monkeypatch.setattr(verify, "doctor_report", lambda: {"ok": True})
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    verify.init(argparse.Namespace())
    scratch = verify.scratch_settings(verify.load_run())
    assert scratch.tools == scratch.library.parent / "tools"
    assert (scratch.tools / "bin" / "ffmpeg").readlink() == tmp_path / "zero-tools" / "bin" / "ffmpeg"
    assert (scratch.library.parent.parent, scratch.library.name) == (tmp_path, "library")
    assert scratch.library.parent.name.startswith("unreel-verify-")
    assert scratch.speech_model == pins.DEFAULTS["speech"].address


@pytest.mark.parametrize("argv", [["setup", "--no-funn"], ["setup", "--with-hebrew", "--tails"]])
def test_a_run_never_passes_setup_a_flag_that_acts_on_the_macs_own_launchd_services(monkeypatch, argv):
    monkeypatch.setattr(verify, "load_run", lambda: {})
    monkeypatch.setattr(verify, "scratch_settings", lambda run: None)
    monkeypatch.setattr(verify, "take_instagram_budget", lambda *args: None)
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: pytest.fail("unreel ran"))
    with pytest.raises(SystemExit, match="launchd services"):
        verify.drive(argparse.Namespace(argv=argv))


def test_doctor_on_a_library_not_made_yet_measures_the_free_disk_it_will_be_on(tmp_path, monkeypatch):
    library = tmp_path / "new" / "library"
    monkeypatch.setattr("unreel.settings.load", lambda: Settings(library=library, min_free_disk_gb=10**6))
    report = verify.doctor_report()
    assert not library.exists()
    assert any(problem.endswith("GB is under 1000000 GB") for problem in report["problems"])


@pytest.mark.parametrize("with_hebrew", [False, True])
def test_doctor_checks_the_hebrew_parts_only_while_hebrew_is_on(tmp_path, monkeypatch, with_hebrew):
    live = Settings(library=tmp_path / "library", tools=tmp_path / "tools", with_hebrew=with_hebrew)
    english = [live.ffmpeg, live.ffprobe, live.whisper_cli, live.ocr_tool]
    english += [pins.DEFAULTS["speech"].at(live.models).file, pins.VAD.at(live.models).file]
    for file in english:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    monkeypatch.setattr("unreel.settings.load", lambda: live)
    report = verify.doctor_report()
    hebrew = [live.llama_server, pins.DEFAULTS["hebrew_speech"].at(live.models).file]
    hebrew += [pins.SURYA.at(live.models).file, pins.SURYA_MMPROJ.at(live.models).file]
    wanted = [f"not set up, missing: {[str(file) for file in hebrew]}"] if with_hebrew else []
    assert [problem for problem in report["problems"] if problem.startswith("not set up")] == wanted
    assert report["with_hebrew"] is with_hebrew


def checked(id: str, state: str, reason: str | None = None) -> argparse.Namespace:
    nothing: dict[str, Any] = {"transcript_has": [], "item_says": [], "description_has": [], "screen_has": []}
    nothing |= {"gap": [], "event": []}
    return argparse.Namespace(
        journey="get-file", id=id, state=state, reason=reason, pictures=None, ocr=None, source_type=None, **nothing
    )


def test_two_checks_of_one_id_after_two_steps_each_keep_their_own_result_in_the_table(tmp_path, monkeypatch):
    live = tmp_path / "live.toml"
    live.write_text(f'library = "{tmp_path / "live"}"\n')
    monkeypatch.setattr(verify, "BASE", str(live))
    monkeypatch.setattr(verify, "FEATURES", tmp_path / "no-features")
    settings = open_run(tmp_path, monkeypatch)
    record = Record(verify.scratch_settings({"settings": str(settings)}), "abc")
    record.folder.mkdir(parents=True)
    record.events.record_file.touch()
    record.update(state="failed", error={"reason": "dead"}, gaps=[], source={"kind": "link", "ref": "x"})
    proof = tmp_path / "proof"
    (proof / "get-file").mkdir()
    step = {"argv": ["x"], "exit": 0, "wall_s": 1.0, "commit": "e" * 40, "dirty": False}
    step |= {"stdout": '{\n "id": "abc"\n}\n'}
    write_json(proof / "get-file" / "01-first.json", step | {"step": "first"})
    first = checked("abc", "done")
    first.pictures = 0
    assert verify.check(first) == 1
    assert read_json(proof / "get-file" / "check-01-abc.json")["proof"] == str(proof / "get-file" / "record-01-abc")
    write_json(proof / "get-file" / "02-again.json", step | {"step": "again", "stdout": '{"id": "abc"}\n'})
    assert verify.check(checked("abc", "failed", reason="dead")) == 0
    assert [row.split(" | ")[-1] for row in verify.table(proof, "/nowhere").splitlines()[2:]] == [
        "FAIL: state is done; metadata.json exists; transcript.jsonl exists; screen.jsonl exists; "
        "record_written is logged; metadata.json counts the pictures |",
        "all pass |",
    ]


GAPS = ["no audio track: a post with no video", "screen not read, the video is over 2G"]
SPAN = ["suspect: 600 to 1200 s: 9 words in 600 s of audio", 'suspect: 600 to 1200 s: "yes" comes 12 times in a row']


def checks_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gaps: list[str], named: list[str]
) -> tuple[int, list[dict[str, Any]]]:
    live = tmp_path / "live.toml"
    live.write_text(f'library = "{tmp_path / "live"}"\n')
    monkeypatch.setattr(verify, "BASE", str(live))
    record = Record(verify.scratch_settings({"settings": str(open_run(tmp_path, monkeypatch))}), "abc")
    record.folder.mkdir(parents=True)
    record.events.record_file.touch()
    record.update(state="failed", error={"reason": "dead"}, gaps=gaps, source={"kind": "link", "ref": "x"})
    (tmp_path / "proof" / "get-file").mkdir()
    step = {"argv": ["x"], "exit": 0, "wall_s": 1.0, "commit": "e" * 40, "dirty": False, "stdout": '{\n "id": "abc"\n}'}
    write_json(tmp_path / "proof" / "get-file" / "01-get.json", step | {"step": "get"})
    args = checked("abc", "failed", reason="dead")
    args.gap = named
    code = verify.check(args)
    checks: list[dict[str, Any]] = read_json(tmp_path / "proof" / "get-file" / "check-01-abc.json")["checks"]
    return code, checks


@pytest.mark.parametrize("item, ok", [("2", True), ("3", False)])
def test_a_check_finds_a_posts_video_words_only_in_their_item(tmp_path, monkeypatch, item, ok):
    live = tmp_path / "live.toml"
    live.write_text(f'library = "{tmp_path / "live"}"\n')
    monkeypatch.setattr(verify, "BASE", str(live))
    record = Record(verify.scratch_settings({"settings": str(open_run(tmp_path, monkeypatch))}), "abc")
    record.folder.mkdir(parents=True)
    record.events.record_file.touch()
    record.update(state="failed", error={"reason": "dead"}, gaps=[], source={"kind": "link", "ref": "x"})
    write_jsonl(record.transcript_file, [{"item": 2, "start": 0.5, "end": 2.5, "text": "Happy Thanksgiving"}])
    (tmp_path / "proof" / "get-file").mkdir()
    step = {"argv": ["x"], "exit": 0, "wall_s": 1.0, "commit": "e" * 40, "dirty": False, "stdout": '{\n "id": "abc"\n}'}
    write_json(tmp_path / "proof" / "get-file" / "01-get.json", step | {"step": "get"})
    args = checked("abc", "failed", reason="dead")
    args.item_says = [f"{item}:thanksgiving"]
    assert verify.check(args) == (0 if ok else 1)


@pytest.mark.parametrize("named, ok", [(["a post with no video"], False), (["a post with no video", "over 2G"], True)])
def test_a_check_fails_on_a_gap_no_gap_option_names(tmp_path, monkeypatch, named, ok):
    code, checks = checks_of(tmp_path, monkeypatch, GAPS, named)
    assert code == (0 if ok else 1)
    assert {"check": "no gap that --gap does not name", "ok": ok, "seen": str([] if ok else [GAPS[1]])} in checks


def test_a_gap_option_that_names_two_gaps_fails_so_a_loop_cannot_hide_behind_an_expected_mark(tmp_path, monkeypatch):
    code, checks = checks_of(tmp_path, monkeypatch, SPAN, ["suspect: 600 to 1200 s: "])
    assert code == 1
    assert {"check": "one gap has 'suspect: 600 to 1200 s: '", "ok": False, "seen": str(SPAN)} in checks


def test_check_refuses_item_words_that_name_no_item_before_it_reads_a_record():
    args = checked("abc", "done")
    args.item_says = ["2:hello", "two:hello"]
    with pytest.raises(SystemExit, match=re.escape("['two:hello'] name no item")):
        verify.check(args)


@pytest.mark.parametrize(
    "field, words",
    [
        ("transcript_has", "?!"),
        ("item_says", "2:..."),
        ("description_has", "-"),
        ("screen_has", "vision:..."),
        ("gap", " "),
    ],
)
def test_check_refuses_expected_words_that_fold_to_nothing_before_it_reads_a_record(field, words):
    args = checked("abc", "done")
    setattr(args, field, ["2:hello" if field == "item_says" else "hello", words])
    with pytest.raises(SystemExit, match=re.escape(f"[{words!r}] fold to no words")):
        verify.check(args)


@pytest.mark.parametrize(
    "blocked_link, refused",
    [("https://www.youtube.com/watch?v=madeUpVid01", False), ("https://www.instagram.com/reel/AAAAAAAAAAA/", True)],
)
def test_a_run_stops_reading_instagram_after_an_instagram_block_but_not_after_another_sites(
    tmp_path, blocked_link, refused
):
    s = Settings(library=tmp_path / "library")
    record = Record(s, "blocked0")
    record.folder.mkdir(parents=True)
    record.update(state="running", attempts=1, source={"kind": "url", "ref": blocked_link})
    record.fail(Failure("blocked", "the site blocked this Mac"))
    run = {"instagram_gets": 0}
    reel = ["https://www.instagram.com/reel/CmadeUp0004/"]
    if refused:
        with pytest.raises(SystemExit, match="Instagram answered `blocked` in this run"):
            verify.take_instagram_budget(run, s, reel)
    else:
        verify.take_instagram_budget(run, s, reel)
        assert run == {"instagram_gets": 1}


def test_a_link_unreel_refuses_is_still_run_so_the_refusal_is_its_proof(tmp_path):
    run = {"instagram_gets": 0}
    verify.take_instagram_budget(run, Settings(library=tmp_path), ["https://www.youtube.com/playlist?list=PLA"])
    assert run == {"instagram_gets": 0}


def test_doctor_refuses_a_run_on_an_instagram_gap_under_the_tested_15_s(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.settings.load", lambda: Settings(library=tmp_path / "live", instagram_gap_s=5))
    monkeypatch.setattr(verify, "headroom_problem", lambda _: None)
    assert "instagram_gap_s is 5: a session's run keeps the tested 15 s" in verify.doctor_report()["problems"]
