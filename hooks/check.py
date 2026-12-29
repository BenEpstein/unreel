"""The check: `push` runs a commit's fast tests, `prove` adds the real runs a PR's files owe, `main` checks main after a
merge and installs it for your agents. One PR comment per PR holds the result of its last commit.

Run with `uv run --locked python hooks/check.py <command>`. The pre-push hook in this folder runs `push`, once a
clone switches it on: `git config core.hooksPath hooks`.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, NotRequired, TypedDict

import benchmark
import real_runs
from real_runs import (
    CHECKOUT,
    MAC_POLL_S,
    MODEL_RUN_FILES,
    SIZE_FILES,
    VENV_PYTHON,
    LinkRead,
    Measured,
    Runs,
    clean_env,
)
from unreel import machine
from unreel.store import read_json, try_lock, write_json

BASELINE_FILE = "hooks/baseline.json"
FOLDER = Path("~/.cache/unreel/check").expanduser()
MARKER = "<!-- unreel-check -->"
STATUS = "unreel/check"
LAND_WAIT_S = 300
LAND_POLL_S = 5
LOCK_POLL_S = 1
NO_COMMIT = "0" * 40
REEL_AFTER_A_MERGE = "reel-en-nasa"
REEL_LIMIT_S = 40
Area = Literal["download", "model"]
State = Literal["Green", "Red", "Not proven"]
OWES: dict[Area, str] = {"download": "the download check", "model": "the model run"}
MODEL_AREA = "src/unreel/model/"
SETUP = "src/unreel/setup.py"
LOCK = "uv.lock"
MODEL_FILES = (SETUP, "src/unreel/settings.py", ".python-version", LOCK)
DOWNLOAD_FILES = ("src/unreel/fetch.py", "src/unreel/addresses.py", "src/unreel/source.py", "src/unreel/sites.py", LOCK)
NEWEST_DONE = ("list", "--state", "done", "--last", "1")
LOCAL_PATH = re.compile(r"(?:~|/Users/[^/\s]+)/\.cache/[^\s`)\]]*|/private/tmp/[^\s`)\]]*|/var/folders/[^\s`)\]]*")
FAILED_TEST = re.compile(r"(?:FAILED|ERROR) (.+?)(?: - .*)?$")
ORDER_SEED = re.compile(r"^test order seed: (\d+),", re.MULTILINE)
UNCHECKED = "pushed with `--no-verify` or from another machine. Run `uv run --locked python hooks/check.py prove` on it"
STEPS = {
    "lint": ["uv", "run", "--locked", "ruff", "check", "."],
    "format": ["uv", "run", "--locked", "ruff", "format", "--check", "."],
    "types": ["uv", "run", "--locked", "mypy"],
    "tests": ["uv", "run", "--locked", "pytest", "-q", "-n", "4"],
    "go": ["uv", "run", "--locked", "hooks/go.py", "test"],
}
SHOWN_BY_THE_PUSH = ("lint", "format", "types")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def wall(began: float) -> float:
    return round(time.monotonic() - began, 1)


def run(
    command: list[str | Path],
    check: bool = True,
    input: str | None = None,
    cwd: Path | None = None,
    fds: tuple[int, ...] = (),
) -> subprocess.CompletedProcess[str]:
    fds = (*fds, *real_runs.LOCK)
    done = subprocess.run(
        command, input=input, capture_output=True, text=True, cwd=cwd or CHECKOUT, env=clean_env(), pass_fds=fds
    )
    if check and done.returncode:
        raise SystemExit(f"check: {' '.join(map(str, command))} failed: {(done.stderr or done.stdout).strip()}")
    return done


def git(*args: str) -> str:
    return run(["git", *args]).stdout.strip()


def load(file: Path) -> Any:
    return read_json(file) if file.exists() else None


def keep(file: Path, value: Any) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    write_json(file, value)


def checked_out() -> str:
    if dirty := git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit(f"check: the working tree is not its last commit. Commit or stash, then run again:\n{dirty}")
    if untracked := git("ls-files", "--others", "--exclude-standard"):
        raise SystemExit(f"check: untracked files would be tested but not pushed:\n{untracked}")
    return git("rev-parse", "HEAD")


class Context(NamedTuple):
    commit: str
    tree: str
    base: str
    owed: tuple[Area, ...]
    paths: tuple[str, ...]
    baseline: dict[str, Any]


class Step(TypedDict):
    ok: bool
    last: str
    failed: list[str]
    seed: NotRequired[int]


class Fast(TypedDict):
    at: str
    steps: dict[str, Step]
    wall_s: float
    rerun: str | None


class Model(TypedDict):
    runs: Runs
    main: dict[str, Any] | None


class Judged(NamedTuple):
    verdict: "Verdict"
    comment: str


class Real(TypedDict):
    at: str
    download: list[LinkRead] | None
    model: Model | None
    wall_s: float
    rerun: str | None


def areas_of(path: str) -> set[Area]:
    # The Mac's disk ignores case, so SRC/unreel/model/words.py is src/unreel/model/words.py.
    path = path.casefold()
    found: set[Area] = set()
    if path in DOWNLOAD_FILES:
        found.add("download")
    if path.startswith(MODEL_AREA) or path in MODEL_FILES:
        found.add("model")
    return found


def context(commit: str) -> Context:
    """The commit, and what it owes against main, judged by main's bars, never the bars the PR brings."""
    git("fetch", "-q", "origin", "main")
    base = git("merge-base", commit, "origin/main")
    if base == commit:
        base = git("rev-parse", f"{commit}^")
    changed = run(["git", "diff", "-z", "--name-only", "--no-renames", base, commit]).stdout.split("\0")
    paths = tuple(path for path in changed if areas_of(path))
    owed = tuple(area for area in OWES if any(area in areas_of(path) for path in paths))
    baseline = json.loads(git("show", f"{base}:{BASELINE_FILE}"))
    return Context(commit, git("rev-parse", f"{commit}^{{tree}}"), base, owed, paths, baseline)


def still_checked_out(c: Context) -> None:
    if (head := checked_out()) != c.commit:
        raise SystemExit(f"check: the checkout moved from {c.commit} to {head} during the run. Run again")


def fast_file(tree: str) -> Path:
    return FOLDER / "fast" / f"{tree}.json"


def owed_diff(c: Context) -> str:
    return run(["git", "diff", "--full-index", "--no-renames", c.base, c.commit, "--", *c.paths]).stdout


def real_file(c: Context) -> Path:
    return FOLDER / "real" / f"{benchmark.sha(' '.join([*c.owed, owed_diff(c)]).encode())}.json"


def commit_file(commit: str) -> Path:
    return FOLDER / "commits" / f"{commit}.json"


def step(command: list[str], cwd: Path | None = None) -> Step:
    done = run(list(command), check=False, cwd=cwd)
    out = (done.stdout + done.stderr).strip()
    if not 0 <= done.returncode <= 128:
        raise SystemExit(f"check: {' '.join(command)} was stopped, exit {done.returncode}, so it has no result")
    if done.returncode:
        print(out[-4000:], file=sys.stderr)
    summary = out.rpartition(" short test summary info ")[2]
    ran: Step = {
        "ok": done.returncode == 0,
        "last": out.splitlines()[-1] if out else "",
        "failed": [hit[1] for line in summary.splitlines() if (hit := FAILED_TEST.match(line))],
    }
    if seeds := ORDER_SEED.findall(out):
        ran["seed"] = int(seeds[-1])
    return ran


def fast_tests(at: Path, rerun: str | None = None) -> Fast:
    began = time.monotonic()
    steps = {name: step(command, at) for name, command in STEPS.items()}
    return {"at": now(), "steps": steps, "wall_s": wall(began), "rerun": rerun}


@contextmanager
def check_lock() -> Iterator[None]:
    """One check at a time on this Mac, whichever checkout started it."""
    waiting = False
    while (lock := try_lock(FOLDER / "check.lock")) is None:
        if not waiting:
            print("check: waiting for the check of another commit", flush=True)
            waiting = True
        real_runs.sleep(LOCK_POLL_S)
    real_runs.LOCK.append(lock)
    try:
        yield
    finally:
        real_runs.LOCK.remove(lock)
        os.close(lock)


def clone_at(commit: str) -> Path:
    """The check's own clone, so an edit made while the fast tests run is not in them. It keeps its `.venv`."""
    clone = FOLDER / "clone"
    git("init", "-q", str(clone))
    # Left by a check killed during its checkout. The check's lock says no other git runs here.
    (clone / ".git" / "index.lock").unlink(missing_ok=True)
    for args in (("fetch", "-q", str(CHECKOUT), commit), ("checkout", "-qf", "--detach", commit), ("clean", "-qffd")):
        git("-C", str(clone), *args)
    run(["uv", "sync", "--quiet", "--locked"], cwd=clone)
    return clone


def reused(what: str, at: str) -> None:
    print(f"Nothing run: the {what} of these files ran {at}. To run them again, say why with --rerun '<why>'.")


def fast_result(c: Context, rerun: str | None) -> Fast:
    found: Fast | None = load(fast_file(c.tree))
    if found and not rerun:
        reused("fast tests", found["at"])
        return found
    fast = fast_tests(clone_at(c.commit), rerun)
    keep(fast_file(c.tree), fast)
    return fast


def real_result(c: Context, rerun: str | None) -> Real:
    found: Real | None = load(real_file(c))
    if found and not rerun:
        reused("real runs", found["at"])
        return found
    at, began = now(), time.monotonic()
    download = real_runs.download_check() if "download" in c.owed else None
    model = model_run(c.base) if "model" in c.owed else None
    real: Real = {"at": at, "download": download, "model": model, "wall_s": wall(began), "rerun": rerun}
    still_checked_out(c)
    if tested_the_change(real) or real_verdict(real, c.baseline).worse:
        keep(real_file(c), real)
    return real


def tested_the_change(real: Real) -> bool:
    runs: Runs = real["model"]["runs"] if real["model"] else {"items": {}}
    if "not_run" in runs:
        return False
    return not (
        any(item["failure"] in real_runs.NOT_THE_CHANGE for item in runs["items"].values())
        or any(read["outcome"] in real_runs.NOT_PROVEN for read in real["download"] or [])
    )


def output_shape(commit: str, checkout: Path) -> str:
    objects = [git("-C", str(checkout), "rev-parse", f"{commit}:{path}") for path in (MODEL_AREA, *MODEL_FILES)]
    return benchmark.sha(" ".join([*objects, *MODEL_RUN_FILES, *real_runs.machine_key()]).encode())


def model_run(base: str) -> Model:
    main = real_runs.main_output(output_shape(base, CHECKOUT))
    if main is None:
        missing = (
            f"main at `{base[:7]}` has no kept model output: run `check.py main` in a clean checkout of main, "
            "then `check.py prove` here"
        )
        return {"runs": {"not_run": missing}, "main": None}
    return {"runs": real_runs.run_files(list(MODEL_RUN_FILES), CHECKOUT), "main": main}


@dataclass
class Verdict:
    table: list[str] = field(default_factory=list)
    worse: list[str] = field(default_factory=list)
    unproven: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, other: "Verdict") -> None:
        self.table += other.table
        self.worse += other.worse
        self.unproven += other.unproven
        self.notes += other.notes

    @property
    def state(self) -> State:
        return "Red" if self.worse else "Not proven" if self.unproven else "Green"

    @property
    def status(self) -> str:
        return {"Red": "failure", "Not proven": "pending", "Green": "success"}[self.state]

    @property
    def headline(self) -> str:
        return f"{self.state}: {'; '.join(self.worse + self.unproven) or 'nothing got worse'}"


def fast_verdict(fast: Fast) -> Verdict:
    def named(done: Step) -> str:
        seed = f", order seed {done['seed']}" if "seed" in done else ""
        return f": {', '.join(done['failed'])}{seed}" if done["failed"] else ""

    return Verdict(worse=[f"{name} failed{named(done)}" for name, done in fast["steps"].items() if not done["ok"]])


def finished(v: Verdict, use: str, seen: Measured) -> bool:
    if seen["state"] == "done":
        return True
    if seen["failure"] in real_runs.NOT_THE_CHANGE:
        v.table.append(f"| {use} | | not run: {seen['failure']} | |")
        v.unproven.append(f"{use} did not run: {seen['failure']}")
    else:
        v.table.append(f"| {use} | | failed: {seen['failure']} | worse |")
        v.worse.append(f"{use} failed: {seen['failure']}")
    return False


def time_and_memory(v: Verdict, use: str, seen: Measured, was: Measured, bars: dict[str, Any]) -> None:
    more_s = seen["wall_s"] - was["wall_s"]
    slower = more_s > was["wall_s"] * bars["slower_by"] and more_s > bars["slower_min_s"]
    v.table.append(
        f"| {use}, time | {was['wall_s']:.1f} s | {seen['wall_s']:.1f} s | {'slower' if slower else 'same'} |"
    )
    if slower:
        load = f", at load {seen['load'][0]:.1f} to {seen['load'][1]:.1f}" if seen["load"] else ""
        v.worse.append(f"{use} is slower: {seen['wall_s']:.1f} s against {was['wall_s']:.1f} s{load}")
    larger(v, f"{use}, peak memory", f"{use} needs more memory", seen["peak_mb"], was["peak_mb"], bars["larger_by"], 0)
    if (ocr := seen.get("screen_peak_mb")) is not None and (ocr_was := was.get("screen_peak_mb")) is not None:
        said = f"{use}'s OCR needs more memory"
        larger(v, f"{use}, OCR memory", said, ocr, ocr_was, bars["larger_by"], bars["screen_larger_min_mb"])


def larger(v: Verdict, what: str, said: str, seen_mb: int, was_mb: int, by: float, floor_mb: int) -> None:
    more = seen_mb - was_mb > was_mb * by and seen_mb - was_mb > floor_mb
    v.table.append(f"| {what} | {was_mb:,} MB | {seen_mb:,} MB | {'larger' if more else 'same'} |")
    if more:
        v.worse.append(f"{said}: {seen_mb:,} MB against {was_mb:,} MB")


def changed(v: Verdict, use: str, what: str, found: list[str], merged: bool) -> None:
    if not found:
        v.table.append(f"| {use}, {what} | | same as main's | |")
        return
    v.table.append(f"| {use}, {what} | | {len(found)} {'change' if len(found) == 1 else 'changes'} | changed |")
    v.table += [f"| | | {said} | |" for said in found[: real_runs.SHOWN]]
    if len(found) > real_runs.SHOWN:
        v.table.append(f"| | | and {len(found) - real_runs.SHOWN} more | |")
    if not merged:
        v.unproven.append(f"{use}: its {what} changed from main's: only the maintainer can pass that")


def model_verdict(runs: Runs, main: dict[str, Any], baseline: dict[str, Any], merged: bool = False) -> Verdict:
    """`merged`: main's own run against its last, whose changes the maintainer passed in their PRs, so they are only
    listed."""
    v = Verdict()
    if "not_run" in runs:
        v.unproven.append(f"the model run did not run: {runs['not_run']}")
        return v
    for name in MODEL_RUN_FILES:
        use = baseline[name]["use"]
        if (seen := runs["items"].get(name)) is None:
            v.unproven.append(f"{use} is missing from the model run")
        elif not finished(v, use, seen):
            continue
        elif (was := main["items"].get(name)) is None:
            v.table.append(f"| {use} | | done, new to the model run | |")
        else:
            for what, found in real_runs.changes(name, was, seen).items():
                changed(v, use, what, found, merged)
            if name in SIZE_FILES:
                time_and_memory(v, use, seen, was, baseline["bars"])
    return v


def download_verdict(done: list[LinkRead]) -> Verdict:
    v = Verdict()
    for ran in done:
        v.table.append(f"| {ran['name']} | | {ran['outcome']} | {ran['seen'] or ''} |")
        if ran["outcome"] == "fail":
            v.worse.append(f"{ran['name']} failed")
        elif ran["outcome"] == "not_started":
            v.unproven.append(f"{ran['name']} did not run: {ran['seen']}")
        elif ran["outcome"] in ("blocked", "no_video"):
            v.unproven.append(f"{ran['name']}: {ran['seen']}, so it is not proven")
    return v


def real_verdict(real: Real, baseline: dict[str, Any]) -> Verdict:
    v = download_verdict(real["download"] or [])
    if (model := real["model"]) is not None:
        v.add(model_verdict(model["runs"], model["main"] or {"items": {}}, baseline))
    return v


def table(v: Verdict, this: str) -> list[str]:
    return [f"| What ran | main | {this} | |", "|---|---|---|---|", *v.table, ""] if v.table else []


def owed_line(c: Context) -> str:
    runs = ", ".join(OWES[area] for area in c.owed)
    paths = ", ".join(f"`{path}`" for path in c.paths)
    return f"`check.py prove` is owed: {runs}, for {paths}"


def judged(c: Context, fast: Fast, real: Real | None) -> Judged:
    v = fast_verdict(fast)
    if SETUP in c.paths:
        v.unproven.append(
            f"this PR changes `{SETUP}`, and the model run reads the tools and models main's setup built: prove a tool "
            "or model change with `verify` by hand, and only the maintainer passes it"
        )
    if c.owed and real is None:
        v.unproven.append(owed_line(c))
    real_v = real_verdict(real, c.baseline) if real else Verdict()
    v.add(real_v)
    v.notes += [f"these files ran again, {ran['at']}: {ran['rerun']}" for ran in (fast, real) if ran and ran["rerun"]]
    top = "Ready to merge" if v.state == "Green" else f"Waits for review: {'; '.join(v.worse + v.unproven)}"
    said = "; ".join(f"{name}: {done['last'] if done['ok'] else 'FAILED'}" for name, done in fast["steps"].items())
    lines = [f"**{top}.** On commit `{c.commit[:7]}`, against main at `{c.base[:7]}`.", ""]
    lines += ["| Test | Result | Time |", "|---|---|---|"]
    lines += [
        f"| Fast tests | {said} | {fast['wall_s']:.0f} s, run {fast['at']} |",
        real_runs_line(c, real, real_v),
        "",
    ]
    lines += [*table(v, "this commit"), *(f"- {note}" for note in v.notes)]
    if real is not None and real["model"] is not None:
        bars = c.baseline["bars"]
        lines.append(
            f"- The model run: {', '.join(MODEL_RUN_FILES)} must read the same words, at the same times, and the "
            f"same screen text as main's kept output; only the maintainer passes a change. Time and memory count on "
            f"{', '.join(SIZE_FILES)}: slower is over {bars['slower_by']:.0%} and over {bars['slower_min_s']} s more "
            f"time, larger over {bars['larger_by']:.0%} more peak memory, over the whole job and in the OCR alone, the "
            f"OCR's only past {bars['screen_larger_min_mb']} MB more."
        )
    lines.append(f"- A PR whose last commit is not `{c.commit[:7]}` waits for its own fast tests, or was {UNCHECKED}.")
    return Judged(v, "\n".join(lines))


def real_runs_line(c: Context, real: Real | None, v: Verdict) -> str:
    if not c.owed:
        return "| Real runs | not needed: this PR changes no model area or download file | 0 s of Mac time |"
    if real is None:
        return f"| Real runs | {owed_line(c)} | |"
    said = {"Green": "pass", "Red": "failed", "Not proven": "waits for review"}[v.state]
    runs = ", ".join(OWES[area] for area in c.owed)
    return f"| Real runs | {runs}: {said} | {real['wall_s'] / 60:.1f} min of Mac time, run {real['at']} |"


def save(c: Context, fast: Fast, real: Real | None) -> Verdict:
    v, said = judged(c, fast, real)
    keep(commit_file(c.commit), {"status": v.status, "headline": v.headline, "comment": said})
    print(said)
    return v


def set_status(commit: str, status: str, headline: str) -> None:
    fields = {"state": status, "context": STATUS, "description": headline[:140]}
    run(
        ["gh", "api", "-X", "POST", f"repos/{{owner}}/{{repo}}/statuses/{commit}", "--silent", "--input", "-"],
        input=json.dumps(fields),
    )
    print(f"status {STATUS}: {status} on {commit[:7]}")


def on_github(commit: str, wait_s: float) -> bool:
    deadline = time.monotonic() + wait_s
    while True:
        found = run(["gh", "api", f"repos/{{owner}}/{{repo}}/commits/{commit}", "--silent"], check=False)
        if found.returncode == 0:
            return True
        if "No commit found" not in found.stderr:
            raise SystemExit(f"check: gh could not look up {commit[:7]}: {found.stderr.strip()}")
        if time.monotonic() >= deadline:
            return False
        time.sleep(LAND_POLL_S)


class PR(TypedDict):
    number: int
    state: str
    body: str


def pr_of(branch: str) -> PR | None:
    pr = run(["gh", "pr", "view", branch, "--json", "number,state,body"], check=False)
    if "no pull requests found" in pr.stderr:
        return None
    if pr.returncode:
        raise SystemExit(f"check: gh pr view failed: {pr.stderr.strip()}")
    found: PR = json.loads(pr.stdout)
    return found


def local_paths_note(pr_body: str) -> str:
    if not (paths := sorted(set(LOCAL_PATH.findall(pr_body)))):
        return ""
    named = ", ".join(f"`{path}`" for path in paths)
    return f"\n- **Local folder:** the PR names {named}, which only the Mac can open. Copy what matters into the PR."


def post(commit: str, branch: str) -> None:
    if not on_github(commit, 0):
        print(f"{commit[:7]} is not on GitHub, nothing posted. A push posts it, or run check.py post once it is pushed")
        return
    saved = load(commit_file(commit))
    if saved is None:
        saved = {
            "status": "pending",
            "headline": "Not proven: the check has no result for this commit",
            "comment": f"**Not proven: the check has no result for commit `{commit[:7]}`, the PR's last commit.** "
            f"Its fast tests have not ended, or it was {UNCHECKED}.",
        }
    set_status(commit, saved["status"], saved["headline"])
    found = pr_of(branch)
    if found is None:
        print("no PR yet, the status is posted. Once the PR is open: uv run --locked python hooks/check.py post")
        return
    if found["state"] != "OPEN":
        print(f"the PR of this branch is {found['state'].lower()}: no comment posted")
        return
    body = f"{MARKER}\n{saved['comment']}{local_paths_note(found['body'])}"
    me = run(["gh", "api", "user", "--jq", ".login"]).stdout.strip()
    comments = f"repos/{{owner}}/{{repo}}/issues/{found['number']}/comments"
    mine = f'.[] | select(.user.login == "{me}" and (.body | startswith("{MARKER}"))) | .id'
    ids = run(["gh", "api", "--paginate", comments, "--jq", mine]).stdout.split()
    path = f"repos/{{owner}}/{{repo}}/issues/comments/{ids[0]}" if ids else comments
    sent = run(
        ["gh", "api", "-X", "PATCH" if ids else "POST", path, "--input", "-", "--jq", ".html_url"],
        input=json.dumps({"body": body}),
    )
    print(f"posted: {sent.stdout.strip()}")


def current_branch() -> str:
    return git("branch", "--show-current")


def prove(rerun: str | None) -> int:
    c, branch = context(checked_out()), current_branch()
    with check_lock():
        fast = fast_result(c, rerun)
        real = real_result(c, rerun) if c.owed else None
        v = save(c, fast, real)
    post(c.commit, branch)
    return 1 if v.state == "Red" else 0


def fast_command(commit: str, branch: str) -> int:
    """What `push` leaves in the background. A run that dies leaves its commit pending, which no merge passes."""
    if on_github(commit, LAND_WAIT_S) and not commit_file(commit).exists():
        set_status(commit, "pending", f"Not proven: the fast tests, started {now()}, have no result yet")
        try:
            c = context(commit)
            with check_lock():
                if git("ls-remote", "origin", f"refs/heads/{branch}").split()[:1] != [commit]:
                    print(f"no check: {commit[:7]} is no longer the last commit of {branch}")
                    return 0
                if not commit_file(commit).exists():
                    save(c, fast_result(c, None), load(real_file(c)) if c.owed else None)
        except (Exception, SystemExit) as error:
            set_status(commit, "pending", f"Not proven: {error}")
            raise
    post(commit, branch)
    return 0


def push() -> int:
    pushed = [
        (local, remote_ref.removeprefix("refs/heads/"))
        for _, local, remote_ref, _ in (line.split() for line in sys.stdin.read().splitlines() if line.strip())
        if remote_ref.startswith("refs/heads/") and local != NO_COMMIT
    ]
    if not pushed:
        return 0
    [(commit, branch), *others] = pushed
    if others or commit != git("rev-parse", "HEAD"):
        print(f"no check: this push sends {pushed}, not the checked out commit, so it gets no result")
        return 0
    try:
        # A push never waits for the Mac, and runs no real run: it reads a kept one or names `check.py prove`.
        c = context(checked_out())
        if fast_file(c.tree).exists():
            save(c, fast_result(c, None), load(real_file(c)) if c.owed else None)
        else:
            for name in SHOWN_BY_THE_PUSH:
                print(f"{name}: {'passes' if step(STEPS[name])['ok'] else 'FAILED'}")
    except SystemExit as error:
        print(f"CHECK FAILED, the push goes on with no result for this commit: {error}", file=sys.stderr)
        return 0
    # The commit reaches GitHub only after this hook exits, and a status needs it there.
    log = FOLDER / f"{commit}.post.log"
    with log.open("w") as out:
        subprocess.Popen(
            [sys.executable, __file__, "fast", commit, "--branch", branch],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=CHECKOUT,
            env=clean_env(),
            start_new_session=True,
        )
    print(f"`unreel/check` is pending once the push lands, then posts the result of the fast tests, log: {log}")
    return 0


def main_check(checkout: Path, rerun: str | None) -> int:
    def there(*args: str) -> str:
        return git("-C", str(checkout), *args)

    there("fetch", "-q", "origin", "main")
    head = there("rev-parse", "HEAD")
    if head != there("rev-parse", "origin/main") or there("status", "--porcelain"):
        raise SystemExit(
            f"check: {checkout} is not a clean checkout of origin/main. `check.py main` runs main's code: "
            "`git pull --ff-only` there, or pass `--checkout <folder>` of one"
        )
    if not (checkout / VENV_PYTHON).exists():
        raise SystemExit(f"check: {checkout} has no .venv: run `uv sync --locked` there")
    shape = output_shape(head, checkout)
    file = FOLDER / "main" / f"{head}-{shape}.json"
    if (done := load(file)) and done["state"] != "Not proven" and not rerun:
        reused("check of main", done["at"])
        print(done["said"])
        return 0 if done["state"] == "Green" else 1
    at = now()
    with check_lock():
        fast: Fast | None = load(fast_file(there("rev-parse", "HEAD^{tree}")))
        if rerun or not fast or fast_verdict(fast).worse:
            fast = fast_tests(checkout)
        else:
            reused("fast tests", fast["at"])
            fast["steps"]["sync"] = step(["uv", "sync", "--locked"], checkout)
        v = checked_main(checkout, head, shape, fast)
    installs = v.state == "Green"
    if installs:
        install(checkout, head, v)
    notes = [f"- {note}" for note in v.notes]
    said = "\n".join([f"**{v.headline}.** main at `{head[:7]}`.", "", *table(v, "this check"), *notes])
    if v.state != "Green":
        kept_theirs = "" if installs else "Your agents keep the unreel they had. "
        said += f"\n\n{kept_theirs}If main broke, open a revert PR of the merge before `{head[:7]}`."
    print(said)
    set_status(head, v.status, v.headline)
    keep(file, {"at": at, "state": v.state, "said": said, "rerun": rerun})
    return 0 if v.state == "Green" else 1


def checked_main(checkout: Path, head: str, shape: str, fast: Fast) -> Verdict:
    v = fast_verdict(fast)
    if v.worse:
        return v
    baseline = read_json(checkout / BASELINE_FILE)
    use = baseline[REEL_AFTER_A_MERGE]["use"]
    if real_runs.main_output(shape) is None:
        if failed := set_up(checkout):
            v.worse.append(f"main's own `unreel setup` failed: {failed}")
            return v
        runs = real_runs.run_files(list(MODEL_RUN_FILES), checkout)
        last = real_runs.last_main()
        model = model_verdict(runs, last or {"items": {}}, baseline, merged=True)
        if last is not None:
            model.notes.append(f"the model run is compared with main's last kept output, at `{last['commit'][:7]}`")
        if "items" in runs and model.state == "Green":
            real_runs.save_main(shape, head, runs)
            model.notes.append(f"kept main's model output at `{head[:7]}`")
        v.add(model)
    else:
        v.notes.append("the model area, its files and the lock are main's last: no model run")
        runs = real_runs.run_files([REEL_AFTER_A_MERGE], checkout)
        if "not_run" in runs:
            v.unproven.append(f"{use} did not run: {runs['not_run']}")
        elif finished(v, use, runs["items"][REEL_AFTER_A_MERGE]):
            v.table.append(f"| {use} | | done, {runs['items'][REEL_AFTER_A_MERGE]['wall_s']:.1f} s | |")
    reel = runs["items"].get(REEL_AFTER_A_MERGE) if "items" in runs else None
    if reel is not None and reel["state"] == "done" and reel["wall_s"] > REEL_LIMIT_S:
        v.worse.append(f"{use} took {reel['wall_s']:.1f} s, over the {REEL_LIMIT_S} s it may take")
    return v


def installed_unreel() -> Path:
    return Path(run(["uv", "tool", "dir", "--bin"]).stdout.strip()) / "unreel"


@contextmanager
def the_update_turn() -> Iterator[int]:
    """The turn, as `unreel update` holds it: no job running or waiting and no benchmark alive, so the install never
    swaps the command under a job."""
    began, waiting = time.monotonic(), False
    while True:
        with ExitStack() as held:
            turn = try_lock(machine.turn_file())
            if turn is not None:
                held.callback(os.close, turn)
                held.enter_context(machine.admitting())
                if not machine.alive_runs("benchmark", "waiting"):
                    if waiting:
                        print(f"check: waited {(time.monotonic() - began) / 60:.1f} minutes for no job to run or wait")
                    yield turn
                    return
        if not waiting:
            holds = machine.holder() or "a job waits its turn"
            print(f"check: waiting, as long as it takes, for no job to run or wait: {holds}", flush=True)
            waiting = True
        real_runs.sleep(MAC_POLL_S)


def set_up(checkout: Path) -> str:
    with the_update_turn() as turn:
        command: list[str | Path] = [
            checkout / ".venv" / "bin" / "unreel",
            "setup",
            "--with-hebrew",
            "--turn-fd",
            str(turn),
        ]
        done = run(command, check=False, cwd=checkout, fds=(turn,))
    return f"exit {done.returncode}: {done.stderr.strip()[-300:]}" if done.returncode else ""


def install(checkout: Path, head: str, v: Verdict) -> None:
    unreel = installed_unreel()
    wanted = f"git+file://{checkout}@{head}"
    with tempfile.TemporaryDirectory() as scratch:
        pins = Path(scratch) / "unreel.txt"
        export = [
            "uv",
            "export",
            "--quiet",
            "--locked",
            "--no-dev",
            "--no-hashes",
            "--no-emit-project",
            "-o",
            str(pins),
        ]
        python = (checkout / ".python-version").read_text().strip()
        tool = ["uv", "tool", "install", "--force", "--python", python, "--managed-python", "-c", str(pins)]
        with the_update_turn() as turn:
            git("-C", str(checkout), "fetch", "-q", "origin", "main")
            if (newer := git("-C", str(checkout), "rev-parse", "origin/main")) != head:
                v.notes.append(f"main moved to `{newer[:7]}` during this check: no install, the check of it installs")
                return
            for name, command, fds in (
                ("uv export", export, ()),
                ("uv tool install", [*tool, f"unreel @ {wanted}"], ()),
                ("unreel setup", [str(unreel), "setup", "--with-hebrew", "--turn-fd", str(turn)], (turn,)),
            ):
                if (done := run(list(command), check=False, cwd=checkout, fds=fds)).returncode:
                    said = (done.stderr or done.stdout).strip()[-300:]
                    v.worse.append(f"your agents run the old or a broken unreel: `{name}` failed: {said}")
                    return
    listed = run(["uv", "tool", "list", "--show-version-specifiers"], check=False).stdout
    status = run([unreel, "status"], check=False)
    lines = run([unreel, *NEWEST_DONE], check=False).stdout.splitlines()
    newest: str | None = json.loads(lines[0])["id"] if lines else None
    shown = run([unreel, "show", newest], check=False).stdout if newest else ""
    missed = [
        *([] if wanted in listed else [f"`uv tool list` does not name {wanted}"]),
        *([] if status.returncode == 0 else [f"`unreel status` exit {status.returncode}"]),
        *([f"`unreel {' '.join(NEWEST_DONE)}` names no done record"] if newest is None else []),
        *([f"`unreel show {newest}` is not done"] if newest and printed_state(shown) != "done" else []),
    ]
    if missed:
        v.worse.append(f"your agents run the old or a broken unreel: {'; '.join(missed)}")
    else:
        v.table.append(f"| the installed unreel | | {head[:7]}: status answers, {newest} done | |")


def printed_state(out: str) -> str | None:
    try:
        state: str | None = json.loads(out)["state"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    return state


def post_command(commit: str | None, branch: str | None) -> int:
    branch = branch or current_branch()
    head = commit or json.loads(run(["gh", "pr", "view", branch, "--json", "headRefOid"]).stdout)["headRefOid"]
    post(head, branch)
    return 0


def reason(text: str) -> str:
    if not text.strip():
        raise argparse.ArgumentTypeError("say why it runs again")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(prog="check.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    rerun = "run again on files that already have a result, only to find a root cause, saying why"
    sub.add_parser(
        "push", help="the pre-push hook: starts `fast` on the commit being pushed, never waits, never blocks"
    ).set_defaults(run=lambda _: push())
    testing = sub.add_parser("fast", help="once a pushed commit is on GitHub: its fast tests, then post")
    testing.add_argument("commit")
    testing.add_argument("--branch", required=True)
    testing.set_defaults(run=lambda args: fast_command(args.commit, args.branch))
    proving = sub.add_parser("prove", help="the fast tests and the real runs the PR's files owe, then post")
    proving.add_argument("--rerun", metavar="WHY", type=reason, help=rerun)
    proving.set_defaults(run=lambda args: prove(args.rerun))
    posting = sub.add_parser("post", help=f"post a commit's saved result as {STATUS} and a PR comment")
    posting.add_argument("commit", nargs="?", help="default: the last commit of this branch's PR")
    posting.add_argument("--branch", help="the PR's branch, default: the checked out one")
    posting.set_defaults(run=lambda args: post_command(args.commit, args.branch))
    mains = sub.add_parser(
        "main",
        help="after a merge: check main, keep its model output, and update the installed unreel only if it passes",
    )
    mains.add_argument("--checkout", type=Path, default=CHECKOUT, help="a clean checkout of origin/main, default: this")
    mains.add_argument("--rerun", metavar="WHY", type=reason, help=rerun)
    mains.set_defaults(run=lambda args: main_check(args.checkout.resolve(), args.rerun))
    args = parser.parse_args()
    FOLDER.mkdir(parents=True, exist_ok=True)
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
