import hashlib
import inspect
import re
import shutil
import urllib.request
from pathlib import Path

import pytest
import tlc

from unreel.model import guard

SKILL = ".claude/skills/formal-checks/SKILL.md"


@pytest.mark.parametrize(
    ("spec", "constants"),
    [
        *(pytest.param(spec, {}, id=spec) for spec in tlc.COVERED),
        pytest.param("Turn", {"Req": "{1, 2}"}, id="Turn-one-record-twice"),
    ],
)
def test_a_spec_keeps_every_rule_in_every_order_of_its_steps(spec, constants):
    outcome = tlc.check(spec, constants)
    assert outcome.broken is None, "\n".join([f"{spec} breaks {outcome.broken}:", *tlc.path(outcome.output)])


@pytest.mark.parametrize(
    ("spec", "constants", "broken"),
    [
        pytest.param("Guard", {"WaitAfterWake": False}, "NoLostWake", id="the wake comes before the exit is waitable"),
        pytest.param(
            "Guard", {"WaitWhenRefused": False}, "NoLostWake", id="kqueue refuses a tool whose exit has begun"
        ),
        pytest.param("Guard", {"StartTimeCheck": False}, "NoStrangerKilled", id="a pid alone names a later process"),
        pytest.param("Guard", {"WholeGroup": False}, "ToolEndsWithRun", id="kill the leader alone"),
        pytest.param("Guard", {"WholeGroup": False}, "RecordedOrphanEnds", id="an orphan's leader"),
        pytest.param(
            "Guard", {"OrphansAfterTurn": False}, "RecordedOrphanEnds", id="the free turn taken without kill_orphans"
        ),
        pytest.param("Beside", {"OwnSlot": False}, "OneToolASlot", id="the screen in the words' slot"),
        pytest.param("Beside", {"SuryaWaitsForWords": False}, "OnlyScreenBesideWords", id="Surya before the words end"),
        pytest.param(
            "Beside", {"ShutdownWaits": False}, "ScreenEndsWithWords", id="call_off without waiting for the screen"
        ),
        pytest.param("Beside", {"LastSample": False}, "OverlapCaught", id="no sample after the loop's last"),
        pytest.param("Beside", {"KeepGone": False}, "OverlapCaught", id="an ended tool's peak dropped at its reap"),
        pytest.param("Turn", {"ToolHoldsTurn": False}, "OneJob", id="a killed worker's tool without the turn's fd"),
        pytest.param("Turn", {"LiveRecheck": False}, "LiveGoesFirst", id="no look again once the turn is had"),
        pytest.param(
            "Turn", {"LiveFirst": False}, "EveryWaitEnds", id="the turn taken and given back while a live save waits"
        ),
        pytest.param("Turn", {"LiveNeverYields": False}, "EveryWaitEnds", id="a live save that waits for itself"),
        pytest.param(
            "Turn", {"OrphansWhileWaiting": False}, "EveryWaitEnds", id="kill_orphans only once the turn is had"
        ),
        pytest.param("Turn", {"TakeLooks": False}, "TakeNowLeavesWaitingJobs", id="take_turn ignores a waiting job"),
        pytest.param("Turn", {"TakeAdmits": False}, "TakeNowLeavesWaitingJobs", id="take_turn looks outside admitting"),
        pytest.param(
            "Turn", {"PassLock": False, "Req": "{1, 2}"}, "CrashedMeansDead", id="the record lock kept from the worker"
        ),
        pytest.param(
            "Turn", {"AwaitAnnounce": False, "Max": "1"}, "WaitingCapped", id="no wait for the worker to announce"
        ),
        pytest.param("Turn", {"StopProbes": False}, "StopEndsWhatItFound", id="stop sees run files only"),
        pytest.param(
            "Turn",
            {"PassLock": False},
            "NeverForgetsAJobsRecord",
            id="a job forgets a record whose lock was not passed",
        ),
    ],
)
def test_a_spec_finds_each_bug_it_is_for(spec, constants, broken):
    assert tlc.check(spec, constants, broken).broken == broken


@pytest.mark.parametrize("spec", tlc.COVERED)
def test_a_spec_is_checked_as_its_pluscal_translates(spec):
    assert (tlc.HERE / f"{spec}.tla").read_text() == tlc.translated(spec), f"run `{tlc.TRANSLATE}`"


@pytest.mark.parametrize(("spec", "code"), [(spec, code) for spec, covered in tlc.COVERED.items() for code in covered])
def test_the_code_a_spec_describes_is_the_code_it_was_checked_against(spec, code):
    now = tlc.digest(code)
    assert now == tlc.COVERED[spec][code], (
        f"{code} changed since {spec}.tla was checked against it. Follow {SKILL}: read the change against the spec, "
        f"change the spec where it no longer says what the code does and check it again, then set its digest "
        f"in tests/formal/tlc.py to {now}"
    )


def test_a_digest_follows_what_the_code_does_not_its_comments():
    source = inspect.getsource(guard._kill_group)
    commented = source.replace("    with ", "    # a note\n    with ", 1)
    assert commented != source
    assert tlc.fingerprint(commented) == tlc.fingerprint(source)
    assert tlc.fingerprint(source.replace("SIGKILL", "SIGTERM")) != tlc.fingerprint(source)


def test_tlc_reads_its_own_modules_from_its_run_folder_so_runs_side_by_side_share_none():
    parsed = {Path(file) for file in re.findall(r"^Parsing file (\S+)$", tlc.check("Guard").output, re.MULTILINE)}
    assert {file.name for file in parsed} >= {"Guard.tla", "Naturals.tla", "TLC.tla"}
    assert len({file.parent for file in parsed}) == 1


def test_a_finished_check_runs_tlc_once_per_spec_and_config_and_one_that_did_not_finish_runs_again(
    tmp_path, monkeypatch
):
    specs = tmp_path / "specs"
    shutil.copytree(tlc.HERE, specs, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(tlc, "HERE", specs)
    monkeypatch.setattr(tlc, "KEPT", tmp_path / "kept")
    said = {"Guard": tlc.PASSED, "Beside": "Error: Invariant OneToolASlot is violated.", "Turn": "out of memory"}
    runs = []

    def java(*args, cwd):
        spec = args[-1]
        runs.append((spec, (cwd / f"{spec}.cfg").read_text()))
        return said[spec]

    monkeypatch.setattr(tlc, "_java", java)
    for _ in range(2):
        assert tlc.check("Guard").broken is None
        assert tlc.check("Guard", {"WholeGroup": False}).broken is None
        assert tlc.check("Beside").broken == "OneToolASlot"
        with pytest.raises(SystemExit, match="TLC did not finish Turn"):
            tlc.check("Turn")
    assert [spec for spec, _ in runs] == ["Guard", "Guard", "Beside", "Turn", "Turn"]
    assert "WholeGroup = FALSE" in runs[1][1]
    with (specs / "Guard.tla").open("a") as tla:
        tla.write("\\* changed\n")
    tlc.check("Guard")
    assert len(runs) == 6


def test_tlc_fetch_skips_download_when_cached_jar_matches_sha256(tmp_path, monkeypatch):
    jar = tmp_path / "tla2tools.jar"
    body = b"cached-jar"
    jar.write_bytes(body)
    monkeypatch.setattr(tlc, "JAR", jar)
    monkeypatch.setattr(tlc, "JAR_SHA256", hashlib.sha256(body).hexdigest())
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: pytest.fail("downloaded a valid cached jar"))
    tlc.fetch()
