import json
import math
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypedDict

from .settings import Settings
from .source import is_instagram, is_url
from .store import REASONS

SCHEMA = 4
MIN_COUNT = 10
MIN_TO_JUDGE = 20
MIN_BASELINE = 30
BASELINE_DAYS = 30
TOP = 5
NEAR_LIMIT = 0.9
WAIT_WITHIN_USUAL_S = 30.0
MEMORY_WITHIN_USUAL_MB = 500.0
FETCH_REASONS = frozenset(reason for reason, trait in REASONS.items() if trait.fetch_answer)
NOT_THE_MACHINE = frozenset(reason for reason, trait in REASONS.items() if trait.fault in ("source", "stop"))
NO_ATTENTION_REASONS = frozenset(
    reason for reason, trait in REASONS.items() if trait.fault in ("source", "stop", "guard")
)
NOT_FROM_THE_WORKER = ("request", "worker_start", "forgotten")
NOTE = "Finished jobs, without queue wait."

State = Literal["ok", "off", "too_few", "unknown"]
Period = Literal["day", "week"]


class Measure(TypedDict):
    value: float | None
    n: int
    p90: float | None
    usual: list[float] | None
    state: State


@dataclass
class LoggedJob:
    id: str
    started: datetime
    ended: datetime
    repeat: bool
    wait_s: float | None = None
    version: str | None = None
    free_mb: int | None = None
    swap_used_mb: int | None = None
    peak_mb: int | None = None
    near_limit: bool = False
    reason: str | None = None
    state: str = ""
    job_s: float | None = None
    trips: dict[str, int] = field(default_factory=dict)
    suspects: dict[str, int] = field(default_factory=dict)


@dataclass
class RecordStats:
    source: str | None = None
    jobs: list[LoggedJob] = field(default_factory=list)
    suspects: dict[str, int] = field(default_factory=dict)

    @property
    def is_file(self) -> bool:
        return self.source is not None and not is_url(self.source)


class Chunk(NamedTuple):
    at: datetime
    work_over_audio: float | None
    peak_mb: int | None


class Guard(NamedTuple):
    at: datetime
    id: str | None
    rule: str


@dataclass
class Log:
    jobs: list[LoggedJob] = field(default_factory=list)
    records: dict[str, RecordStats] = field(default_factory=dict)
    chunks: list[Chunk] = field(default_factory=list)
    guards: list[Guard] = field(default_factory=list)
    control_misses: list[datetime] = field(default_factory=list)
    flags: list[datetime] = field(default_factory=list)
    lines: int = 0
    unmatched_lines: int = 0
    first: datetime | None = None
    last: datetime | None = None

    def record(self, id: str) -> RecordStats:
        return self.records.setdefault(id, RecordStats())

    def _open(self, id: str) -> LoggedJob | None:
        record = self.records.get(id)
        return record.jobs[-1] if record and record.jobs and not record.jobs[-1].state else None

    def add(self, row: dict[str, Any]) -> None:
        at = datetime.fromisoformat(row["ts"])
        self.lines += 1
        self.first = self.first or at
        self.last = at
        id = row["id"]
        event = row["event"]
        job = self._open(id)
        if job and event not in NOT_FROM_THE_WORKER and row.get("reason") != "crashed":
            job.ended = at
        match event:
            case "request" if id:
                record = self.record(id)
                record.source = record.source or row["source"]
                if row["decision"] == "new":
                    record.suspects = {}
            case "worker_start":
                if job:
                    self._close(job, "killed")
                record = self.record(id)
                record.jobs.append(
                    LoggedJob(id, at, at, bool(record.jobs), version=row.get("version"), suspects=record.suspects)
                )
            case "worker_turn" | "worker_end" | "tool":
                if job:
                    self._worker_line(job, row)
                else:
                    self.unmatched_lines += 1
            case "failure":
                if job:
                    job.reason = row["reason"]
                    if row["reason"] == "crashed":
                        self._close(job, "failed")
            case "chunk":
                self._chunk(at, row)
            case "suspect":
                self.record(id).suspects[row["note"]] = row["chunk"]
            case "suspect_dropped":
                self.record(id).suspects.pop(row["note"], None)
            case "guard" if not row.get("cleared"):
                self._trip(Guard(at, id, row["rule"]), job)
            case "machine_read_failed":
                self._trip(Guard(at, id, event), job)
            case "control_reel" if not row["ok"]:
                self.control_misses.append(at)

    def _trip(self, guard: Guard, job: LoggedJob | None) -> None:
        if job and guard.rule in job.trips:
            self.guards[job.trips[guard.rule]] = guard
            return
        if job:
            job.trips[guard.rule] = len(self.guards)
        self.guards.append(guard)

    def _worker_line(self, job: LoggedJob, row: dict[str, Any]) -> None:
        if row["event"] == "worker_turn":
            job.wait_s = row["waited_s"]
            job.free_mb = row.get("free_mb")
            job.swap_used_mb = row.get("swap_used_mb")
        elif row["event"] == "worker_end":
            self._close(job, row["state"] or "killed", row["duration_s"])
        else:
            job.peak_mb = max(job.peak_mb or 0, row["peak_mb"])
            if "limit_mb" in row:
                job.near_limit = job.near_limit or row["peak_mb"] >= NEAR_LIMIT * row["limit_mb"]

    def _close(self, job: LoggedJob, state: str, duration_s: float | None = None) -> None:
        job.state = state
        spent = (job.ended - job.started).total_seconds() if duration_s is None else duration_s
        if job.wait_s is not None:
            job.job_s = max(round(spent - job.wait_s, 1), 0.0)
        self.jobs.append(job)

    def _chunk(self, at: datetime, row: dict[str, Any]) -> None:
        ratio = row["wall_s"] / row["audio_s"] if row["audio_s"] else None
        self.chunks.append(Chunk(at, ratio, row["peak_mb"]))


def span(text: str) -> timedelta:
    found = re.fullmatch(r"([1-9]\d{0,3})([hdw])", text)
    if found is None:
        raise ValueError(text)
    return timedelta(hours=int(found[1]) * {"h": 1, "d": 24, "w": 168}[found[2]])


def _each_row(path: Path, handle: Callable[[dict[str, Any]], None]) -> None:
    with path.open("rb") as file:
        for number, line in enumerate(file, 1):
            try:
                handle(json.loads(line))
            except (KeyError, TypeError, ValueError) as error:
                raise SystemExit(f"{path}:{number}: cannot read this line: {error!r}") from error


def read(settings: Settings) -> Log:
    if not settings.library_log.exists():
        raise SystemExit(f"no log at {settings.library_log}")
    log = Log()
    _each_row(settings.library_log, log.add)
    if settings.flags_file.exists():
        _each_row(settings.flags_file, lambda row: log.flags.append(datetime.fromisoformat(row["ts"])))
    return log


def _quantile(ordered: list[float], share: float) -> float:
    spot = (len(ordered) - 1) * share
    low = math.floor(spot)
    high = math.ceil(spot)
    return ordered[low] + (ordered[high] - ordered[low]) * (spot - low)


def _judged(value: float, n: int, usual: list[float] | None, margin: float = 0.0) -> State:
    if usual is None or n < MIN_TO_JUDGE:
        return "ok"
    return "ok" if usual[0] - margin <= value <= usual[1] + margin else "off"


def _empty(state: State, n: int) -> Measure:
    return {"value": None, "n": n, "p90": None, "usual": None, "state": state}


def measure(
    values: Iterable[float | None],
    past: Iterable[float | None] = (),
    digits: int = 1,
    margin: float = 0.0,
) -> Measure:
    seen = list(values)
    known = sorted(v for v in seen if v is not None)
    if not known:
        return _empty("unknown" if seen else "too_few", 0)
    if len(known) < MIN_COUNT:
        return _empty("too_few", len(known))
    before = sorted(v for v in past if v is not None)
    usual = None
    if len(before) >= MIN_BASELINE:
        usual = [round(_quantile(before, 0.25), digits), round(_quantile(before, 0.75), digits)]
    value = round(_quantile(known, 0.5), digits)
    return {
        "value": value,
        "n": len(known),
        "p90": round(_quantile(known, 0.9), digits),
        "usual": usual,
        "state": _judged(value, len(known), usual, margin),
    }


def share(hits: int, n: int, past_hits: int = 0, past_n: int = 0) -> Measure:
    if n < MIN_COUNT:
        return _empty("too_few", n)
    usual = None
    if past_n >= MIN_BASELINE:
        rate = min(max(past_hits / past_n, 1 / past_n), 1 - 1 / past_n)
        margin = 3 * math.sqrt(rate * (1 - rate) / n)
        usual = [round(100 * max(rate - margin, 0), 1), round(100 * min(rate + margin, 1), 1)]
    value = round(100 * hits / n, 1)
    return {"value": value, "n": n, "p90": None, "usual": usual, "state": _judged(value, n, usual)}


def _top(counts: Counter[str], name: str) -> dict[str, Any]:
    return {
        "top": [{name: key, "n": n} for key, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]],
        "total": sum(counts.values()),
    }


def _jobs(count: int) -> str:
    return f"{count} job" if count == 1 else f"{count} jobs"


def _iso(at: datetime | None) -> str | None:
    return at.isoformat(timespec="seconds") if at else None


def _failed(job: LoggedJob) -> str:
    return job.reason or "killed"


def _ranked(jobs: list[LoggedJob], key: Callable[[LoggedJob], float | None], highest: bool = True) -> list[str]:
    scored = [(value, job.id) for job in jobs if (value := key(job)) is not None]
    return [id for _, id in sorted(scored, reverse=highest)]


def _entry(what: str, field: str, ids: Iterable[str], of: str | None = None) -> dict[str, Any]:
    unique = list(dict.fromkeys(ids))
    key = f"{field}:{of}" if of else field
    return {"what": what, "field": field, "key": key, "ids": unique[:TOP], "total": len(unique)}


def _readable(jobs: list[LoggedJob]) -> list[LoggedJob]:
    return [job for job in jobs if job.state == "done" or _failed(job) not in NOT_THE_MACHINE]


def _cohort(jobs: list[LoggedJob], past: list[LoggedJob]) -> dict[str, Any]:
    done = [job for job in jobs if job.state == "done"]
    past_done = [job for job in past if job.state == "done"]
    return {
        "jobs": len(jobs),
        "done_pct": share(len(done), len(jobs)),
        "readable_done_pct": share(len(done), len(_readable(jobs)), len(past_done), len(_readable(past))),
        "job_s": measure((job.job_s for job in done), (job.job_s for job in past_done)),
        "queue_wait_s": measure((job.wait_s for job in jobs), (job.wait_s for job in past), margin=WAIT_WITHIN_USUAL_S),
        "free_mb": measure((job.free_mb for job in jobs), (job.free_mb for job in past), 0, MEMORY_WITHIN_USUAL_MB),
        "swap_used_mb": measure(
            (job.swap_used_mb for job in jobs), (job.swap_used_mb for job in past), 0, MEMORY_WITHIN_USUAL_MB
        ),
    }


def _off(cohort: str, stats: dict[str, Any], jobs: list[LoggedJob]) -> list[dict[str, Any]]:
    done = [job for job in jobs if job.state == "done"]
    worst: tuple[tuple[str, list[str], bool], ...] = (
        ("readable_done_pct", [job.id for job in _readable(jobs) if job.state != "done"], False),
        ("job_s", _ranked(done, lambda job: job.job_s), True),
        ("queue_wait_s", _ranked(jobs, lambda job: job.wait_s), True),
        ("free_mb", _ranked(jobs, lambda job: job.free_mb, highest=False), False),
        ("swap_used_mb", _ranked(jobs, lambda job: job.swap_used_mb), True),
    )
    entries = []
    for name, ids, high_is_bad in worst:
        found: Measure = stats[name]
        if found["state"] != "off":
            continue
        assert found["usual"] is not None and found["value"] is not None
        low, high = found["usual"]
        above = found["value"] > high
        if above == high_is_bad:
            side = "above" if above else "below"
            what = f"{cohort} {name} is {found['value']}, {side} its usual {low} to {high} (n={found['n']})"
            entries.append(_entry(what, f"now.{cohort}.{name}", ids))
    return entries


def _now(log: Log, start: datetime, end: datetime) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    before = start - timedelta(days=BASELINE_DAYS)
    jobs = [job for job in log.jobs if start <= job.ended <= end]
    past = [job for job in log.jobs if before <= job.ended < start]
    failed = [job for job in jobs if job.state != "done"]
    done = [job for job in jobs if job.state == "done"]
    guards = [guard for guard in log.guards if start <= guard.at <= end]
    near = [job for job in jobs if job.near_limit]
    timed = [job for job in done if job.job_s is not None]
    slowest = max(timed, key=lambda job: job.job_s or 0.0, default=None)
    last_failure = max(failed, key=lambda job: job.ended, default=None)
    rules = Counter(guard.rule for guard in guards)
    section: dict[str, Any] = {
        "done": len(done),
        "failed": len(failed),
        "failed_by_reason": _top(Counter(_failed(job) for job in failed), "reason"),
        "asked": _cohort(jobs, past),
        "limits": {
            "guard_trips": _top(rules, "rule"),
            "memory_near_limit": {
                "ids": list(dict.fromkeys(job.id for job in near))[:TOP],
                "total": len(near),
            },
            "instagram_blocked": sum(
                _failed(job) == "blocked" and is_instagram(log.records[job.id].source or "") for job in failed
            ),
            "control_reel_misses": sum(start <= at <= end for at in log.control_misses),
        },
        "slowest": slowest and {"id": slowest.id, "job_s": slowest.job_s},
        "last_failure": last_failure
        and {"id": last_failure.id, "reason": _failed(last_failure), "at": _iso(last_failure.ended)},
    }
    attention = [
        _entry(
            f"guard {rule} tripped {count} {'time' if count == 1 else 'times'}",
            "now.limits.guard_trips",
            (guard.id for guard in guards if guard.rule == rule and guard.id),
            rule,
        )
        for rule, count in sorted(rules.items())
    ]
    for reason in sorted({_failed(job) for job in failed} - NO_ATTENTION_REASONS):
        hit = [job.id for job in failed if _failed(job) == reason]
        attention.append(_entry(f"{_jobs(len(hit))} failed with {reason}", "now.failed_by_reason", hit, reason))
    if near:
        what = f"{_jobs(len(near))} passed {NEAR_LIMIT:.0%} of the memory limit"
        attention.append(_entry(what, "now.limits.memory_near_limit", (job.id for job in near)))
    attention.extend(_off("asked", section["asked"], jobs))
    return section, attention


def _period(at: datetime, by: Period) -> str:
    if by == "day":
        return at.date().isoformat()
    year, week, _ = at.isocalendar()
    return f"{year}-W{week:02d}"


def _trend_row(log: Log, label: str, by: Period, flags: int) -> dict[str, Any]:
    jobs = [job for job in log.jobs if _period(job.ended, by) == label]
    failed = [job for job in jobs if job.state != "done"]
    suspects_of_done = {job.id: job.suspects for job in jobs if job.state == "done"}
    chunks = [chunk for chunk in log.chunks if _period(chunk.at, by) == label]
    links = [job for job in jobs if not log.records[job.id].is_file]
    fetch_failed = sum(job.state != "done" and _failed(job) in FETCH_REASONS for job in links)
    reasons = Counter(_failed(job) for job in failed)
    versions = Counter(job.version for job in jobs if job.version)
    suspect = sum(map(bool, suspects_of_done.values()))
    return {
        "period": label,
        "jobs": len(jobs),
        "done_pct": share(len(jobs) - len(failed), len(jobs)),
        "failures": _top(reasons, "reason"),
        "whisper": {
            "work_over_audio": measure((chunk.work_over_audio for chunk in chunks), digits=3),
            "peak_mb": measure((chunk.peak_mb for chunk in chunks), digits=0),
        },
        "fetch": {
            "tried": len(links),
            "ok_pct": share(len(links) - fetch_failed, len(links)),
            "restricted": reasons["restricted"],
            "blocked": reasons["blocked"],
            "dead": reasons["dead"],
            "control_reel_misses": sum(_period(at, by) == label for at in log.control_misses),
            "retries": sum(job.repeat for job in jobs),
        },
        "trust": {
            "suspect_pct": share(suspect, len(suspects_of_done)),
            "flags_per_100": share(flags, len(suspects_of_done)),
        },
        "versions": _top(versions, "version"),
    }


def _trend(log: Log, by: Period) -> dict[str, Any]:
    times = [job.ended for job in log.jobs] + log.flags
    labels = sorted({_period(at, by) for at in times})
    flags = Counter(_period(at, by) for at in log.flags)
    return {
        "by": by,
        "total": len(labels),
        "periods": [_trend_row(log, label, by, flags[label]) for label in labels[-TOP:]],
    }


def report(settings: Settings, since: timedelta, by: Period, now: datetime | None = None) -> dict[str, Any]:
    end = now or datetime.now().astimezone()
    start = end - since
    log = read(settings)
    section, attention = _now(log, start, end)
    return {
        "schema": SCHEMA,
        "attention": attention[:TOP],
        "attention_total": len(attention),
        "generated": _iso(end),
        "note": NOTE,
        "log": {
            "file": str(settings.library_log),
            "lines": log.lines,
            "first": _iso(log.first),
            "last": _iso(log.last),
            "unmatched_lines": log.unmatched_lines,
        },
        "window": {
            "from": _iso(start),
            "to": _iso(end),
            "baseline_from": _iso(start - timedelta(days=BASELINE_DAYS)),
        },
        "now": section,
        "trend": _trend(log, by),
    }
