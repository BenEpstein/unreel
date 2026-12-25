import json
import os
import subprocess
import time
import tomllib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from unreel import job, stats
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.stats_help import EXAMPLE
from unreel.store import Record

NOW = datetime.fromisoformat("2026-11-24T12:00:00+02:00")
DAY = timedelta(days=1)
REEL = "https://www.instagram.com/reel/{}/"


class Log:
    def __init__(self, root: Path) -> None:
        self.settings = Settings(library=root)
        root.mkdir(exist_ok=True)

    def emit(self, at: datetime, id: str | None, event: str, **fields: Any) -> None:
        row = {"ts": at.isoformat(timespec="milliseconds"), "id": id, "event": event, **fields}
        with self.settings.library_log.open("a") as file:
            file.write(json.dumps(row) + "\n")

    def job(
        self,
        at: datetime,
        id: str,
        job_s: float = 20.0,
        wait_s: float = 0.0,
        reason: str | None = None,
        new_fields: bool = True,
        link: str | None = None,
        peak_mb: int = 1900,
    ) -> None:
        self.emit(at, id, "request", source=link or REEL.format(id), decision="new")
        version = {"version": "abc123"} if new_fields else {}
        self.emit(at, id, "worker_start", pid=1, attempt=1, **version)
        memory = {"free_mb": 4000, "swap_used_mb": 100} if new_fields else {}
        self.emit(at, id, "worker_turn", waited_s=wait_s, **memory)
        limit = {"limit_mb": 3000} if new_fields else {}
        self.emit(at, id, "tool", label="whisper", tool="whisper-cli", code=0, wall_s=1.0, peak_mb=peak_mb, **limit)
        end = at + timedelta(seconds=job_s + wait_s)
        self.emit(end, id, "stage_end", stage="fetch", outcome="failed" if reason else "ok", duration_s=job_s / 2)
        if reason:
            self.emit(end, id, "failure", stage="fetch", attempts=1, reason=reason, detail="x")
        self.emit(end, id, "worker_end", state="failed" if reason else "done", duration_s=job_s + wait_s)

    def report(self, since: timedelta = DAY, by: stats.Period = "week") -> dict[str, Any]:
        return stats.report(self.settings, since, by, NOW)


def several(log: Log, name: str, seconds: list[float], at: datetime, **options: Any) -> None:
    for i, job_s in enumerate(seconds):
        log.job(at + timedelta(minutes=i), f"{name}{i}", job_s=job_s, **options)


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path / "library")


def test_job_time_leaves_out_the_queue(log: Log) -> None:
    today = NOW - timedelta(hours=6)
    several(log, "asked", [11.0 + i for i in range(10)], today, wait_s=5.0)
    now = log.report()["now"]
    assert (now["asked"]["job_s"]["value"], now["asked"]["job_s"]["p90"]) == (15.5, 19.1)
    assert now["asked"]["queue_wait_s"]["value"] == 5.0
    assert now["asked"]["jobs"] == 10
    assert now["slowest"] == {"id": "asked9", "job_s": 20.0}


def test_under_the_set_count_there_is_no_number(log: Log) -> None:
    several(log, "few", [10.0] * 9, NOW - timedelta(hours=2))
    assert log.report()["now"]["asked"]["job_s"] == {
        "value": None,
        "n": 9,
        "p90": None,
        "usual": None,
        "state": "too_few",
    }


def test_old_records_show_as_unknown_and_never_as_a_guess(log: Log) -> None:
    several(log, "old", [10.0] * 12, NOW - timedelta(hours=2), new_fields=False)
    result = log.report()
    assert result["now"]["asked"]["free_mb"] == {"value": None, "n": 0, "p90": None, "usual": None, "state": "unknown"}
    assert result["now"]["limits"]["memory_near_limit"] == {"ids": [], "total": 0}


def test_versions_count_only_the_jobs_that_logged_one(log: Log) -> None:
    several(log, "old", [10.0] * 2, NOW - timedelta(hours=3), new_fields=False)
    several(log, "new", [10.0] * 3, NOW - timedelta(hours=2))
    period = log.report()["trend"]["periods"][-1]
    assert (period["jobs"], period["versions"]) == (5, {"top": [{"version": "abc123", "n": 3}], "total": 3})


@pytest.mark.parametrize(
    "name, durations, measured, attention",
    [
        pytest.param(
            "slow",
            [40.0 + i for i in range(20)],
            {"value": 49.5, "usual": [12.0, 18.0], "state": "off"},
            [("now.asked.job_s", "slow19", True)],
            id="a_median_outside_the_usual_spread_is_off_and_reaches_attention",
        ),
        pytest.param(
            "fast",
            [1.0 + i / 10 for i in range(20)],
            {"state": "off"},
            [],
            id="a_better_day_raises_no_attention",
        ),
        pytest.param(
            "slow",
            [40.0 + i for i in range(10)],
            {"value": 44.5, "state": "ok"},
            None,
            id="ten_values_are_shown_but_not_judged",
        ),
        pytest.param(
            "same",
            [10.0 + i % 11 for i in range(22)],
            {"state": "ok"},
            [],
            id="a_normal_day_has_an_empty_attention_list",
        ),
    ],
)
def test_a_day_is_judged_against_the_usual_spread(
    log: Log,
    name: str,
    durations: list[float],
    measured: dict[str, Any],
    attention: list[tuple[str, str, bool]] | None,
) -> None:
    several(log, "before", [10.0 + i % 11 for i in range(44)], NOW - 5 * DAY)
    several(log, name, durations, NOW - timedelta(hours=3))
    result = log.report()
    job_s = result["now"]["asked"]["job_s"]
    assert {field: job_s[field] for field in measured} == measured
    if attention is not None:
        assert [
            (entry["field"], entry["ids"][0], "above" in entry["what"]) for entry in result["attention"]
        ] == attention


@pytest.mark.parametrize("reason", ["dead", "stopped"])
def test_dead_links_and_stopped_jobs_do_not_read_as_a_sick_machine(log: Log, reason: str) -> None:
    several(log, "before", [10.0] * 40, NOW - 5 * DAY)
    several(log, "ok", [10.0] * 10, NOW - timedelta(hours=3))
    several(log, "failed", [10.0] * 10, NOW - timedelta(hours=2), reason=reason)
    result = log.report()
    assert result["now"]["asked"]["done_pct"]["value"] == 50.0
    assert result["now"]["asked"]["readable_done_pct"]["value"] == 100.0
    assert result["attention"] == []


def test_a_killed_worker_counts_as_a_failed_job_when_the_next_one_starts(log: Log) -> None:
    at = NOW - timedelta(hours=2)
    log.emit(at, "lost", "request", source=REEL.format("lost"), decision="new")
    log.emit(at, "lost", "worker_start", pid=1, attempt=1)
    log.emit(at, "lost", "worker_turn", waited_s=0.0)
    log.emit(at + timedelta(seconds=30), "lost", "heartbeat", pid=1, stage="words", progress=None)
    later = at + timedelta(hours=1)
    log.emit(later, "lost", "request", source=REEL.format("lost"), decision="resume_after_crash")
    log.emit(later, "lost", "worker_start", pid=2, attempt=2)
    log.emit(later, "lost", "worker_turn", waited_s=0.0)
    log.emit(later + timedelta(seconds=10), "lost", "worker_end", state="done", duration_s=10.0)
    result = log.report()
    assert result["now"]["failed_by_reason"]["top"] == [{"reason": "killed", "n": 1}]
    assert result["attention"][0]["what"] == "1 job failed with killed"
    assert result["trend"]["periods"][-1]["fetch"]["retries"] == 1


def test_a_killed_job_ends_at_its_own_last_line_not_at_a_later_forget_or_read(log: Log) -> None:
    at = NOW - 3 * DAY
    log.emit(at, "lost", "request", source=REEL.format("lost"), decision="new")
    log.emit(at, "lost", "worker_start", pid=1, attempt=1)
    log.emit(at, "lost", "worker_turn", waited_s=0.0)
    later = NOW - timedelta(hours=1)
    log.emit(later, "lost", "forgotten", by="keep_days")
    log.emit(later, "lost", "request", source=REEL.format("lost"), decision="new")
    log.emit(later, "lost", "worker_start", pid=2, attempt=1)
    log.emit(later, "lost", "worker_turn", waited_s=0.0)
    log.emit(later + timedelta(seconds=10), "lost", "worker_end", state="done", duration_s=10.0)
    now = log.report()["now"]
    assert (now["done"], now["failed"]) == (1, 0)


def test_a_worker_found_dead_shows_its_reason(log: Log) -> None:
    at = NOW - timedelta(hours=1)
    log.emit(at, "gone", "request", source=REEL.format("gone"), decision="new")
    log.emit(at, "gone", "worker_start", pid=1, attempt=1)
    log.emit(at + timedelta(minutes=5), "gone", "failure", stage="words", attempts=1, reason="crashed", detail="x")
    result = log.report()
    assert result["now"]["last_failure"] == {"id": "gone", "reason": "crashed", "at": "2026-11-24T11:00:00+02:00"}
    assert result["attention"][0]["ids"] == ["gone"]


def test_two_workers_on_one_id_do_not_break_later_reads(log: Log) -> None:
    at = NOW - timedelta(hours=1)
    for event, fields in (
        ("worker_start", {"pid": 1, "attempt": 1}),
        ("worker_turn", {"waited_s": 0.0}),
        ("worker_start", {"pid": 2, "attempt": 1}),
        ("worker_end", {"state": "done", "duration_s": 5.0}),
        ("worker_turn", {"waited_s": 0.0}),
        ("worker_end", {"state": "done", "duration_s": 5.0}),
    ):
        log.emit(at, "redo", event, **fields)
    result = log.report()
    assert result["log"]["unmatched_lines"] == 2
    assert (result["now"]["done"], result["now"]["failed"]) == (1, 1)


def test_fetch_counts_the_site_failures_of_links_even_after_the_info_step(log: Log) -> None:
    several(log, "ok", [10.0] * 10, NOW - timedelta(hours=2))
    several(log, "file", [10.0] * 2, NOW - timedelta(hours=2), link="/clips/a.mp4", reason="unreadable_media")
    several(log, "words", [10.0] * 2, NOW - timedelta(hours=2), reason="whisper_error")
    for i in range(10):
        at = NOW - timedelta(hours=1)
        log.emit(at, f"bad{i}", "request", source=REEL.format(f"bad{i}"), decision="new")
        log.emit(at, f"bad{i}", "worker_start", pid=1, attempt=1)
        log.emit(at, f"bad{i}", "worker_turn", waited_s=0.0)
        log.emit(at, f"bad{i}", "stage_end", stage="fetch", outcome="ok", duration_s=1.0)
        log.emit(at, f"bad{i}", "stage_end", stage="words", outcome="failed", duration_s=1.0)
        log.emit(at, f"bad{i}", "failure", stage="words", attempts=1, reason="fetch_error", detail="x")
        log.emit(at, f"bad{i}", "worker_end", state="failed", duration_s=2.0)
    fetch = log.report()["trend"]["periods"][-1]["fetch"]
    assert (fetch["tried"], fetch["ok_pct"]["value"]) == (22, 54.5)


def test_a_week_with_only_flags_is_in_the_trend(log: Log) -> None:
    several(log, "old", [10.0] * 10, NOW - 21 * DAY)
    flagged = {"ts": (NOW - timedelta(hours=1)).isoformat(), "id": "old0", "event": "flag", "at": None, "note": "x"}
    log.settings.flags_file.write_text(json.dumps(flagged) + "\n")
    (old, new) = log.report()["trend"]["periods"]
    assert (old["jobs"], new["jobs"]) == (10, 0)


def test_a_limit_or_a_broken_job_reaches_attention_with_its_id(log: Log) -> None:
    at = NOW - timedelta(hours=1)
    log.job(at, "broken", reason="internal_error")
    log.job(at, "heavy", peak_mb=2900)
    log.emit(at, "timed", "guard", rule="time_limit", measured_s=3601, limit_s=3600)
    log.emit(at, "free", "guard", rule="headroom", cleared=True, waited_s=3.0)
    entries = {entry["key"]: entry for entry in log.report()["attention"]}
    assert entries["now.failed_by_reason:internal_error"]["ids"] == ["broken"]
    assert entries["now.limits.memory_near_limit"]["ids"] == ["heavy"]
    assert entries["now.limits.guard_trips:time_limit"]["what"] == "guard time_limit tripped 1 time"
    assert len(entries) == 3


def test_a_guard_trips_once_per_job_however_often_its_wait_is_logged(log: Log) -> None:
    at = NOW - DAY - timedelta(minutes=30)
    for id, lines in (("a", 3), ("b", 1), ("a", 1)):
        log.emit(at, id, "worker_start", pid=1, attempt=1)
        for gb in range(lines):
            log.emit(at, id, "guard", rule="headroom", waiting_for=f"free disk 19.{gb} GB is under 20 GB")
            at += timedelta(minutes=30)
        log.emit(at, id, "worker_end", state="failed", duration_s=600.0)
    assert log.report()["now"]["limits"]["guard_trips"] == {"top": [{"rule": "headroom", "n": 3}], "total": 3}


@pytest.mark.parametrize("reason", ["fetch_error", "not_set_up"])
def test_a_site_or_machine_failure_reaches_attention(log: Log, reason: str) -> None:
    log.job(NOW - timedelta(hours=1), "first", reason=reason)
    (entry,) = log.report()["attention"]
    assert entry["key"] == f"now.failed_by_reason:{reason}"


def test_a_problem_keeps_its_key_when_it_happens_again(log: Log) -> None:
    log.job(NOW - timedelta(hours=2), "first", reason="internal_error")
    (once,) = log.report()["attention"]
    log.job(NOW - timedelta(hours=1), "second", reason="internal_error")
    (twice,) = log.report()["attention"]
    assert (once["what"], twice["what"]) == ("1 job failed with internal_error", "2 jobs failed with internal_error")
    assert once["key"] == twice["key"] == "now.failed_by_reason:internal_error"


@pytest.mark.parametrize(
    "line",
    [
        "not json\n",
        '{"ts": "2026-11-24T11:59',
        '{"ts": "2026-11-24T11:59:00+02:00", "id": "x", "event": "chunk"}\n',
    ],
    ids=["not_json", "cut_off", "missing_field"],
)
def test_a_line_it_cannot_read_is_named_by_its_number(log: Log, line: str) -> None:
    log.job(NOW - DAY, "one")
    lines = len(log.settings.library_log.read_text().splitlines())
    with log.settings.library_log.open("a") as file:
        file.write(line)
    with pytest.raises(SystemExit, match=rf"library\.jsonl:{lines + 1}: cannot read"):
        log.report()


def test_lists_hold_the_five_most_common_with_the_total(log: Log) -> None:
    jobs = {
        "dead": 3,
        "restricted": 1,
        "no_video": 2,
        "unsupported": 1,
        "too_large": 2,
        "fetch_error": 1,
        "whisper_error": 1,
    }
    for reason, n in jobs.items():
        several(log, reason, [10.0] * n, NOW - timedelta(hours=1), reason=reason)
    assert log.report()["now"]["failed_by_reason"] == {
        "top": [
            {"reason": "dead", "n": 3},
            {"reason": "no_video", "n": 2},
            {"reason": "too_large", "n": 2},
            {"reason": "fetch_error", "n": 1},
            {"reason": "restricted", "n": 1},
        ],
        "total": 11,
    }


@pytest.mark.parametrize(
    "timeouts, state, keys", [(2, "ok", []), (6, "off", ["now.asked.readable_done_pct"])], ids=["90%", "70%"]
)
def test_a_done_share_below_three_standard_errors_of_its_usual_reaches_attention(
    log: Log, timeouts: int, state: str, keys: list[str]
) -> None:
    several(log, "before", [10.0] * 40, NOW - 5 * DAY)
    several(log, "ok", [10.0] * (20 - timeouts), NOW - timedelta(hours=3))
    several(log, "timed", [10.0] * timeouts, NOW - timedelta(hours=2), reason="timeout")
    result = log.report()
    readable = result["now"]["asked"]["readable_done_pct"]
    assert (readable["usual"], readable["state"]) == ([87.0, 100.0], state)
    assert [entry["key"] for entry in result["attention"]] == keys


def test_a_clean_reread_of_a_forgotten_record_is_not_suspect(log: Log) -> None:
    several(log, "talk", [10.0] * 10, NOW - 8 * DAY)
    for i in range(10):
        log.emit(NOW - 8 * DAY, f"talk{i}", "suspect", chunk=0, note="few words")
        log.emit(NOW - 7 * DAY, f"talk{i}", "forgotten", by="keep_days")
    assert log.report()["trend"]["periods"][-1]["trust"]["suspect_pct"]["value"] == 100.0
    several(log, "talk", [10.0] * 10, NOW - timedelta(hours=2))
    assert log.report()["trend"]["periods"][-1]["trust"]["suspect_pct"]["value"] == 0.0


def test_the_last_failure_is_the_one_that_ended_last_not_a_killed_one_found_later(log: Log) -> None:
    at = NOW - timedelta(hours=5)
    log.emit(at, "lost", "request", source=REEL.format("lost"), decision="new")
    log.emit(at, "lost", "worker_start", pid=1, attempt=1)
    log.job(NOW - timedelta(hours=2), "dead", reason="dead")
    log.job(NOW - timedelta(hours=1), "lost")
    assert log.report()["now"]["last_failure"]["id"] == "dead"


def test_only_a_block_of_an_instagram_link_counts_as_an_instagram_block(log: Log) -> None:
    log.job(NOW - timedelta(hours=2), "reel", reason="blocked")
    log.job(NOW - timedelta(hours=1), "clip", reason="blocked", link="https://www.tiktok.com/@nasa/video/1")
    assert log.report()["now"]["limits"]["instagram_blocked"] == 1


def test_a_dropped_suspect_mark_no_longer_counts(log: Log) -> None:
    several(log, "r", [10.0] * 10, NOW - timedelta(hours=1))
    log.emit(NOW - timedelta(minutes=5), "r0", "suspect", rule="few_words", chunk=0, note="a", measured=1, limit=20)
    log.emit(NOW - timedelta(minutes=5), "r1", "suspect", rule="few_words", chunk=0, note="b", measured=1, limit=20)
    log.emit(NOW - timedelta(minutes=4), "r1", "suspect_dropped", note="b")
    assert log.report()["trend"]["periods"][-1]["trust"]["suspect_pct"]["value"] == 10.0


def shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: shape(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [shape(value[-1])] if value and isinstance(value[-1], dict) else "list"
    return "leaf"


def full_log(log: Log) -> None:
    before = NOW - 5 * DAY
    several(log, "before", [10.0 + i % 11 for i in range(44)], before)
    at = NOW - timedelta(hours=4)
    several(log, "asked", [40.0 + i for i in range(20)], at, wait_s=2.0)
    log.job(at, "gone", reason="dead")
    log.job(at, "broken", reason="internal_error")
    log.emit(at, "asked0", "guard", rule="time_limit", measured_s=3601, limit_s=3600)
    log.emit(at, "asked1", "control_reel", ok=False, reason="fetch_error", detail="x")
    log.job(at, "thread", link="https://www.threads.net/@a/post/1", reason="unsupported")
    for i in range(12):
        name = f"asked{i % 10}"
        row = {"of": 1, "wall_s": 6.0, "peak_mb": 1900, "lang": "he", "confidence": 0.8, "language_p": 0.9}
        log.emit(at, name, "chunk", index=i, audio_s=60.0, model="large-v3-turbo.bin", **row)
    log.emit(at, "asked0", "suspect", rule="few_words", chunk=0, note="a", measured=1, limit=20)
    with log.settings.flags_file.open("a") as file:
        file.write(json.dumps({"ts": at.isoformat(), "id": "asked0", "event": "flag", "at": None, "note": "x"}) + "\n")


def test_the_shape_is_pinned_by_the_example_in_the_help(log: Log) -> None:
    full_log(log)
    result = log.report()
    assert result["schema"] == 4
    assert next(iter(result)) == "schema"
    assert list(result)[1] == "attention"
    assert shape(result) == shape(json.loads(EXAMPLE))


def test_the_whole_answer_fits_in_a_chat(log: Log) -> None:
    full_log(log)
    assert len(json.dumps(log.report())) < 16_000


def test_stats_writes_nothing(log: Log) -> None:
    full_log(log)
    before = {path: path.read_bytes() for path in log.settings.library.iterdir()}
    log.report()
    assert {path: path.read_bytes() for path in log.settings.library.iterdir()} == before


def worked(tmp_path: Path, monkeypatch: Any) -> Settings:
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    record = Record(settings, "abc")
    record.folder.mkdir(parents=True)
    record.update(state="running", stage="queued", progress=None, attempts=1, source={"kind": "file", "ref": "/a.m4a"})
    monkeypatch.setattr(job, "_pipeline", lambda *_: record.update(state="done"))
    job.work(settings, "abc")
    return settings


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(subprocess.CalledProcessError(128, "git"), id="git_fails"),
        pytest.param(SystemExit("this unreel was installed from a folder"), id="installed_from_a_folder"),
    ],
)
def test_a_failed_machine_read_is_logged_and_the_job_still_runs(
    tmp_path: Path, monkeypatch: Any, error: BaseException
) -> None:
    def broken() -> str:
        raise error

    monkeypatch.setattr("unreel.machine.version", broken)
    settings = worked(tmp_path, monkeypatch)
    status = Record(settings, "abc").status()
    assert status is not None and status["state"] == "done"
    entry = stats.report(settings, DAY, "week")["attention"][0]
    assert (entry["what"], entry["ids"]) == ("guard machine_read_failed tripped 1 time", ["abc"])


def test_a_job_logs_its_version_at_start_the_machine_at_its_turn_and_its_job_time(
    tmp_path: Path, monkeypatch: Any
) -> None:
    settings = worked(tmp_path, monkeypatch)
    now = stats.report(settings, DAY, "week")["now"]
    assert (now["done"], now["slowest"]["id"]) == (1, "abc")
    assert 0 <= now["slowest"]["job_s"] < 1
    rows = [json.loads(line) for line in settings.library_log.read_text().splitlines()]
    start = next(row for row in rows if row["event"] == "worker_start")
    turn = next(row for row in rows if row["event"] == "worker_turn")
    head = subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], text=True).strip()
    package = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]["version"]
    assert start["version"].startswith(f"{package}+{head}")
    assert turn["free_mb"] > 0
    assert turn["swap_used_mb"] >= 0


def test_each_tool_call_logs_the_memory_limit_it_ran_under(tmp_path: Path) -> None:
    record = Record(Settings(library=tmp_path, memory_limit_mb=1234), "abc")
    record.folder.mkdir()
    held = os.open(tmp_path / "held", os.O_CREAT | os.O_RDWR)
    Job(record, time.monotonic() + 60, held).run(["/usr/bin/true"], tmp_path / "true")
    os.close(held)
    row = json.loads(record.events.record_file.read_text().splitlines()[-1])
    assert (row["event"], row["limit_mb"]) == ("tool", 1234)


def test_since_takes_hours_days_and_weeks_and_refuses_the_rest() -> None:
    assert stats.span("12h") == timedelta(hours=12)
    assert stats.span("7d") == timedelta(days=7)
    assert stats.span("2w") == timedelta(days=14)
    for wrong in ("7", "0d", "1m", "-1d", "1.5d"):
        with pytest.raises(ValueError, match=wrong):
            stats.span(wrong)


def test_by_day_the_trend_has_a_period_for_each_day_of_the_week(log: Log) -> None:
    log.job(NOW - timedelta(days=1), "monday")
    several(log, "tuesday", [10.0] * 2, NOW - timedelta(hours=1))
    by_day = log.report(by="day")["trend"]["periods"]
    assert [(period["period"], period["jobs"]) for period in by_day] == [("2026-11-23", 1), ("2026-11-24", 2)]
    assert [(period["period"], period["jobs"]) for period in log.report()["trend"]["periods"]] == [("2026-W48", 3)]
