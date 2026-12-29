import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

import check
import real_runs
from unreel import machine
from unreel.store import is_locked

BARS = {"slower_by": 0.25, "slower_min_s": 0.5, "larger_by": 0.10, "screen_larger_min_mb": 25}
BRANCH = {"bars": BARS} | {name: {"use": name.replace("-", " ").title()} for name in real_runs.MODEL_RUN_FILES}
STEPS = ["step"] * len(check.STEPS)
RUN = check.run
HOOKS = str(Path(check.__file__).parent)


def git(repo, *args):
    settings = ("user.name=t", "user.email=t@t", "commit.gpgsign=false", "core.hooksPath=/dev/null")
    flags = [arg for setting in settings for arg in ("-c", setting)]
    return subprocess.run(
        ["git", "-C", str(repo), *flags, *args],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ | {"GIT_CONFIG_GLOBAL": "/dev/null"},
    ).stdout.strip()


def commit(repo, path, text=None):
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text if text is not None else f"{path} {git(repo, 'rev-list', '--all', '--count')}")
    git(repo, "add", path)
    git(repo, "commit", "-qm", path)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="session")
def fresh_repos(tmp_path_factory):
    folder = tmp_path_factory.mktemp("repos")
    git(folder, "init", "-q", "--bare", "-b", "main", "origin.git")
    clone = folder / "clone"
    git(folder, "clone", "-q", "origin.git", "clone")
    # After a commit or a push git starts upkeep in the background, whose lock file can vanish while `repo` copies it.
    for made in (folder / "origin.git", clone):
        git(made, "config", "maintenance.auto", "false")
    git(clone, "checkout", "-qb", "main")
    files = {path: f"{path} on main" for path in ("src/unreel/model/words.py", *check.MODEL_FILES)}
    files[".gitignore"] = ".venv\n"
    for path, text in files.items():
        (clone / path).parent.mkdir(parents=True, exist_ok=True)
        (clone / path).write_text(text)
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "main")
    commit(clone, check.BASELINE_FILE, json.dumps(BRANCH))
    git(clone, "push", "-q", "origin", "main")
    return folder


@pytest.fixture
def repo(fresh_repos, tmp_path, monkeypatch):
    shutil.copytree(fresh_repos, tmp_path, dirs_exist_ok=True)
    clone = tmp_path / "clone"
    git(clone, "remote", "set-url", "origin", str(tmp_path / "origin.git"))
    monkeypatch.setattr(check, "CHECKOUT", clone)
    monkeypatch.setattr(real_runs, "machine_key", lambda: ["25G342", "/tools/whisper-cli 845096 1"])
    monkeypatch.setattr(real_runs, "kept_screen", lambda sha: tmp_path / "screens" / f"{sha}.jsonl")
    return clone


def a_pr(repo, *paths):
    git(repo, "checkout", "-qb", "pr")
    for path in paths:
        commit(repo, path)


def done(name: str, words: str = "the same words") -> real_runs.Measured:
    for file, text in (
        (real_runs.kept_transcript(name), json.dumps({"start": 1.0, "text": words}) + "\n"),
        (real_runs.kept_screen(name), ""),
    ):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    return {
        "state": "done",
        "failure": None,
        "transcript_sha": name,
        "screen_sha": name,
        "wall_s": 30.0,
        "load": None,
        "peak_mb": 2200,
        "screen_peak_mb": 130,
    }


def every_file(**changed: real_runs.Measured) -> real_runs.Ran:
    return {"items": {name: done("main") for name in real_runs.MODEL_RUN_FILES} | changed}


class Mac:
    def __init__(self, monkeypatch, tests_ok=True, runs=None, downloads=(), reel=None, no_sync=""):
        self.ran: list[str] = []
        self.no_sync = no_sync
        self.tests_ok, self.runs, self.downloads = tests_ok, runs, list(downloads)
        self.reel = reel or {"items": {check.REEL_AFTER_A_MERGE: done("reel")}}
        monkeypatch.setattr(check, "step", self.step)
        monkeypatch.setattr(check, "run", self.run)
        monkeypatch.setattr(real_runs, "run_files", self.run_files)
        monkeypatch.setattr(real_runs, "download_check", self.download_check)
        monkeypatch.setattr(check, "post", lambda *args: self.ran.append("post"))
        monkeypatch.setattr(check, "set_status", self.set_status)
        monkeypatch.setattr(check, "set_up", self.set_up)
        monkeypatch.setattr(check, "install", lambda checkout, head, v: self.ran.append(f"install {head[:7]}"))

    def set_status(self, commit, status, headline):
        self.ran.append(f"status {status}")
        self.headline = headline

    def run(self, command, **kw):
        if command[:2] == ["uv", "sync"]:
            if self.no_sync:
                raise SystemExit(f"check: uv sync failed: {self.no_sync}")
            return subprocess.CompletedProcess(command, 0, "", "")
        return RUN(command, **kw)

    def set_up(self, checkout: Path) -> str:
        self.ran.append("setup")
        return ""

    def step(self, command: list[str], cwd: Path | None = None) -> check.Step:
        self.ran.append("step")
        ok = self.tests_ok or command != check.STEPS["tests"]
        failed = [] if ok else ["tests/test_a.py::test_b"]
        return {"ok": ok, "last": "1 passed", "failed": failed, "seed": 7}

    def run_files(self, names, at):
        self.ran.append(f"run {' '.join(names)}")
        assert is_locked(check.FOLDER / "check.lock")
        if names == [check.REEL_AFTER_A_MERGE]:
            return self.reel
        return self.runs if self.runs is not None else every_file()

    def download_check(self):
        self.ran.append("downloads")
        assert is_locked(check.FOLDER / "check.lock")
        return self.downloads


def commented(repo: Path) -> str:
    said: str = json.loads(check.commit_file(git(repo, "rev-parse", "HEAD")).read_text())["comment"]
    return said


def test_a_pr_of_no_model_area_or_download_file_is_ready_to_merge_on_its_fast_tests_with_no_mac_time(repo, monkeypatch):
    a_pr(repo, "src/unreel/cli.py", "hooks/check.py")
    mac = Mac(monkeypatch)
    assert check.prove(None) == 0
    assert mac.ran == [*STEPS, "post"]
    said = commented(repo).splitlines()
    assert said[0].startswith("**Ready to merge.** On commit ")
    assert "| Real runs | not needed: this PR changes no model area or download file | 0 s of Mac time |" in said


def test_failed_fast_tests_are_red_naming_the_test_and_seed_kept_for_the_files_and_run_again_only_on_a_rerun(
    repo, monkeypatch
):
    a_pr(repo, "src/unreel/cli.py")
    mac = Mac(monkeypatch, tests_ok=False)
    assert check.prove(None) == 1
    assert "**Waits for review: tests failed: tests/test_a.py::test_b, order seed 7.**" in commented(repo)
    git(repo, "commit", "-q", "--amend", "-m", "the same files, another message")
    mac = Mac(monkeypatch)
    assert (check.prove(None), mac.ran) == (1, ["post"])
    assert check.prove("the tests failed on a loaded Mac") == 0
    assert mac.ran == ["post", *STEPS, "post"]
    assert ": the tests failed on a loaded Mac" in commented(repo)


def test_a_model_area_pr_runs_its_model_run_once_and_a_merge_of_main_keeps_it_but_a_review_fix_does_not(
    repo, monkeypatch
):
    main = git(repo, "rev-parse", "HEAD")
    real_runs.save_main(check.output_shape(main, repo), main, every_file())
    a_pr(repo, "src/unreel/model/words.py")
    mac = Mac(monkeypatch)
    assert (check.prove(None), check.prove(None)) == (0, 0)
    assert mac.ran == [*STEPS, f"run {' '.join(real_runs.MODEL_RUN_FILES)}", "post", "post"]
    assert "| Real runs | the model run: pass |" in commented(repo)
    git(repo, "checkout", "-q", "main")
    commit(repo, "src/unreel/job.py")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "pr")
    git(repo, "merge", "-q", "--no-edit", "main")
    mac = Mac(monkeypatch)
    check.prove(None)
    assert mac.ran == [*STEPS, "post"]
    commit(repo, "src/unreel/model/words.py")
    mac = Mac(monkeypatch)
    check.prove(None)
    assert mac.ran == [*STEPS, f"run {' '.join(real_runs.MODEL_RUN_FILES)}", "post"]


def test_a_model_run_with_no_kept_output_of_main_runs_nothing_and_says_what_to_run(repo, monkeypatch):
    a_pr(repo, "src/unreel/model/words.py")
    mac = Mac(monkeypatch)
    assert check.prove(None) == 0
    assert mac.ran == [*STEPS, "post"]
    assert "the model run did not run: main at " in commented(repo)
    assert "has no kept model output: run `check.py main` in a clean checkout of main" in commented(repo)


def test_a_model_run_that_changes_words_waits_for_the_maintainer_and_one_slower_is_red_by_main_s_bars(
    repo, monkeypatch
):
    main = git(repo, "rev-parse", "HEAD")
    real_runs.save_main(check.output_shape(main, repo), main, every_file())
    a_pr(repo, "src/unreel/model/words.py")
    commit(repo, check.BASELINE_FILE, json.dumps(BRANCH | {"bars": BARS | {"slower_by": 10.0}}))
    slower = done("pr", "other words") | {"screen_sha": "main", "wall_s": 200.0}
    Mac(monkeypatch, runs=every_file(**{"talk-20-ted": slower}))
    assert check.prove(None) == 1
    said = commented(repo)
    assert "Talk 20 Ted is slower: 200.0 s against 30.0 s" in said
    assert "Talk 20 Ted: its words changed from main's: only the maintainer can pass that" in said
    assert "| | | at 0:01: 2 words became 1 word | |" in said
    assert "- The model run: reel-en-nasa, reel-music-spring" in said


@pytest.mark.parametrize(
    ("downloads", "kept", "said"),
    [
        ([{"name": "x-video", "outcome": "fail", "seen": "items [], not ['video']"}], True, "x-video failed"),
        ([{"name": "tiktok", "outcome": "blocked", "seen": "the site answered blocked"}], False, "so it is not proven"),
        ([{"name": "the download check", "outcome": "not_started", "seen": "busy"}], False, "did not run: busy"),
    ],
    ids=["failed", "blocked", "never_started"],
)
def test_a_download_check_that_failed_is_kept_and_one_a_site_or_the_mac_stopped_runs_again(
    repo, monkeypatch, downloads, kept, said
):
    a_pr(repo, "src/unreel/fetch.py")
    Mac(monkeypatch, downloads=downloads)
    check.prove(None)
    assert said in commented(repo)
    mac = Mac(monkeypatch, downloads=downloads)
    check.prove(None)
    assert ("downloads" in mac.ran) is not kept


def test_a_model_run_the_mac_stopped_runs_again_and_a_red_download_check_is_kept_beside_it(repo, monkeypatch):
    main = git(repo, "rev-parse", "HEAD")
    real_runs.save_main(check.output_shape(main, repo), main, every_file())
    a_pr(repo, "uv.lock")
    no_room = every_file()
    no_room["items"]["talk-20-ted"] = {"state": "failed", "failure": "no_headroom"}
    Mac(monkeypatch, runs=no_room)
    check.prove(None)
    assert "Talk 20 Ted did not run: no_headroom" in commented(repo)
    failed: list[real_runs.LinkRead] = [{"name": "x-video", "outcome": "fail", "seen": "items [], not ['video']"}]
    mac = Mac(monkeypatch, runs=no_room, downloads=failed)
    assert check.prove(None) == 1
    assert mac.ran == ["downloads", f"run {' '.join(real_runs.MODEL_RUN_FILES)}", "post"]
    mac = Mac(monkeypatch, runs=no_room, downloads=failed)
    assert check.prove(None) == 1
    assert mac.ran == ["post"]


def test_a_setup_change_waits_for_the_maintainer_whatever_its_model_run_says(repo, monkeypatch):
    main = git(repo, "rev-parse", "HEAD")
    real_runs.save_main(check.output_shape(main, repo), main, every_file())
    a_pr(repo, check.SETUP)
    Mac(monkeypatch)
    assert check.prove(None) == 0
    assert f"**Waits for review: this PR changes `{check.SETUP}`" in commented(repo)


@pytest.mark.parametrize(
    ("path", "areas"),
    [
        ("src/unreel/job.py", set()),
        (".python-version", {"model"}),
        ("src/unreel/model/a_new_file.py", {"model"}),
        ("SRC/Unreel/Model/Screen.py", {"model"}),
        ("Src/Unreel/Fetch.py", {"download"}),
        ("uv.lock", {"download", "model"}),
    ],
)
def test_only_the_model_area_the_download_files_and_the_lock_owe_a_real_run(path, areas):
    assert check.areas_of(path) == areas


def test_a_push_leaves_the_fast_tests_to_the_background_which_read_the_commit_not_a_later_edit_and_post(
    repo, monkeypatch
):
    a_pr(repo, "uv.lock")
    pushed = (repo / "uv.lock").read_text()
    mac = Mac(monkeypatch)
    left, read, popen = [], [], subprocess.Popen

    def step(command, at=None):
        read.append(at and (at / "uv.lock").read_text())
        return mac.step(command)

    monkeypatch.setattr(
        subprocess, "Popen", lambda command, **kw: left.append(command) if "fast" in command else popen(command, **kw)
    )
    monkeypatch.setattr(check, "on_github", lambda commit, wait_s: True)
    monkeypatch.setattr(check, "step", step)

    def push():
        head = git(repo, "rev-parse", "HEAD")
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"refs/heads/pr {head} refs/heads/pr {check.NO_COMMIT}\n"))
        assert check.push() == 0
        git(repo, "push", "-qf", "origin", "pr")
        assert left[-1][3] == head
        return head

    first = push()
    assert (left[-1][2], read, mac.ran) == ("fast", [None] * 3, ["step"] * 3)
    (repo / "uv.lock").write_text("edited after the push")
    commit(repo, "src/unreel/fetch.py")
    mac.ran.clear()
    assert check.fast_command(first, "pr") == 0
    assert mac.ran == ["status pending", *STEPS, "post"]
    assert read[3:] == [pushed] * len(STEPS)
    saved = json.loads(check.commit_file(first).read_text())
    assert saved["status"] == "pending"
    assert "`check.py prove` is owed: the download check, the model run, for `uv.lock`" in saved["comment"]

    (repo / "uv.lock").write_text("not in the commit pushed")
    head = git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"refs/heads/pr {head} refs/heads/pr {check.NO_COMMIT}\n"))
    assert (check.push(), len(left)) == (0, 1)

    git(repo, "checkout", "-qf", "--detach", first)
    git(repo, "commit", "-q", "--amend", "-m", "the same files, another message")
    git(repo, "checkout", "-qB", "pr")
    mac.ran.clear()
    again = push()
    assert mac.ran == []
    assert check.fast_command(again, "pr") == 0
    assert mac.ran == ["post"]


def test_a_waiting_commit_is_skipped_once_its_branch_has_a_newer_one(repo, monkeypatch):
    a_pr(repo, "src/unreel/cli.py")
    old = git(repo, "rev-parse", "HEAD")
    commit(repo, "src/unreel/cli.py")
    git(repo, "push", "-q", "origin", "pr")
    mac = Mac(monkeypatch)
    monkeypatch.setattr(check, "on_github", lambda commit, wait_s: True)
    assert check.fast_command(old, "pr") == 0
    assert (mac.ran, check.commit_file(old).exists()) == (["status pending"], False)


def test_a_background_run_that_cannot_test_the_commit_says_why_on_it_and_keeps_no_result(repo, monkeypatch):
    a_pr(repo, "src/unreel/cli.py")
    git(repo, "push", "-q", "origin", "pr")
    mac = Mac(monkeypatch, no_sync="no such wheel")
    monkeypatch.setattr(check, "on_github", lambda commit, wait_s: True)
    with pytest.raises(SystemExit, match="no such wheel"):
        check.fast_command(git(repo, "rev-parse", "HEAD"), "pr")
    assert mac.ran == ["status pending", "status pending"]
    assert mac.headline == "Not proven: check: uv sync failed: no such wheel"
    assert not list(check.FOLDER.glob("*/*.json"))


def test_a_step_stopped_by_a_signal_is_no_failed_test():
    with pytest.raises(SystemExit, match="was stopped, exit -15"):
        check.step(["/bin/sh", "-c", "kill $$"])


HOLDER = """import sys
from pathlib import Path
import check
check.FOLDER = Path(sys.argv[1])
with check.check_lock():
    check.run(["/bin/sh", "-c", 'echo $$ > "$0" && exec sleep 60', sys.argv[1] + "/child"], cwd=check.FOLDER)
"""


def test_the_lock_of_a_killed_check_holds_until_the_tests_it_started_end(tmp_path):
    def until(happens):
        deadline = time.monotonic() + 30
        while not happens():
            assert time.monotonic() < deadline
            time.sleep(0.05)

    child, lock = tmp_path / "child", tmp_path / "check.lock"
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path)], env=os.environ | {"PYTHONPATH": HOOKS})
    until(lambda: child.exists() and child.read_text().strip())
    holder.kill()
    holder.wait()
    assert is_locked(lock)
    os.kill(int(child.read_text()), signal.SIGTERM)
    until(lambda: not is_locked(lock))


def test_on_main_the_check_compares_with_the_commit_before_not_with_itself(repo):
    before = git(repo, "rev-parse", "HEAD")
    head = commit(repo, "src/unreel/job.py")
    git(repo, "push", "-q", "origin", "main")
    c = check.context(head)
    assert (c.base, c.owed, c.paths) == (before, (), ())


def test_a_real_run_is_not_kept_when_the_checkout_moved_while_it_ran(repo, monkeypatch):
    a_pr(repo, "src/unreel/fetch.py")
    first = git(repo, "rev-parse", "HEAD")
    mac = Mac(monkeypatch)

    def moves():
        commit(repo, "src/unreel/fetch.py")
        return mac.download_check()

    monkeypatch.setattr(real_runs, "download_check", moves)
    with pytest.raises(SystemExit, match=f"the checkout moved from {first} to "):
        check.prove(None)
    assert not list(check.FOLDER.glob("real/*.json"))


def test_an_untracked_file_anywhere_stops_the_check_before_it_tests_files_a_push_would_not_send(repo):
    path = "scripts/new_tool.py"
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text("not committed")
    with pytest.raises(SystemExit, match="untracked files would be tested but not pushed"):
        check.checked_out()


ORDER_DEPENDENT = """written = []

def test_reads():
    assert written == []

def test_writes():
    written.append(1)
"""
SIDE_BY_SIDE = """import logging
import pytest

@pytest.mark.parametrize("n", range(20))
def test_passes(n):
    pass

@pytest.mark.parametrize("value", ["a b"])
def test_fails(value):
    logging.error("a log line in the report")
    print("ERROR printed by the test")
    assert value == "c"
"""


def suite(tmp_path: Path, tests: str) -> list[str]:
    shutil.copy(Path(__file__).with_name("conftest.py"), tmp_path)
    (tmp_path / "test_suite.py").write_text(tests)
    paths = f"{Path(__file__).parents[1] / 'hooks'} {Path(__file__).parent / 'fakes'}"
    plugins = ["--disable-plugin-autoload", "-p", "xdist.plugin", "-p", "no:cacheprovider"]
    return [sys.executable, "-m", "pytest", "-q", *plugins, "-o", f"pythonpath={paths}", str(tmp_path)]


def test_the_tests_run_in_random_order_and_a_failure_keeps_the_seed_that_repeats_it(tmp_path):
    pytest = suite(tmp_path, ORDER_DEPENDENT)
    assert isinstance(check.step(pytest)["seed"], int)
    failed = next(done for seed in range(20) if not (done := check.step([*pytest, f"--order-seed={seed}"]))["ok"])
    again = check.step([*pytest, f"--order-seed={failed['seed']}"])
    assert (again["ok"], again["failed"]) == (False, failed["failed"])
    assert [name.rsplit("::", 1)[-1] for name in failed["failed"]] == ["test_reads"]


def test_side_by_side_every_worker_takes_the_one_order_and_a_failure_is_named(tmp_path):
    done = check.step([*suite(tmp_path, SIDE_BY_SIDE), "-n", "2"])
    assert (done["ok"], [name.rsplit("/", 1)[-1] for name in done["failed"]]) == (
        False,
        ["test_suite.py::test_fails[a b]"],
    )
    assert "1 failed, 20 passed" in done["last"]


def test_the_parts_github_splits_the_tests_into_hold_every_test_once_and_a_part_that_is_none_is_refused(tmp_path):
    pytest = [*suite(tmp_path, SIDE_BY_SIDE), "--collect-only"]
    (tmp_path / "test_other.py").write_text("def test_one():\n    pass\n\ndef test_two():\n    pass\n")

    def collect(part: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*pytest, *part], capture_output=True, text=True)

    with ThreadPoolExecutor() as pool:
        *listed, refused = pool.map(collect, [[], *(["--part", f"{n}/3"] for n in (1, 2, 3, 4))])
    assert [done.returncode for done in listed] == [0] * 4
    whole, *parts = [sorted(line for line in done.stdout.splitlines() if "::" in line) for done in listed]
    assert sorted(test for part in parts for test in part) == whole
    assert [len(part) for part in parts] in ([7, 8, 8], [8, 7, 8], [8, 8, 7])
    assert (refused.returncode, "want a part of the tests such as 2/5, not 4/3" in refused.stderr) == (4, True)


class FakeGitHub:
    """`gh` as `post` calls it: a PR of the given body, none, or a failure."""

    def __init__(self, pr):
        self.pr = pr
        self.sent: dict[str, Any] = {}

    def run(self, command, check=True, input=None, **_):
        said = " ".join(map(str, command))
        if command[:3] == ["gh", "pr", "view"]:
            if self.pr is None:
                return subprocess.CompletedProcess(command, 1, "", 'no pull requests found for branch "pr"')
            if self.pr == "down":
                return subprocess.CompletedProcess(command, 1, "", "HTTP 502")
            return subprocess.CompletedProcess(command, 0, json.dumps(self.pr), "")
        if "/statuses/" in said:
            self.sent["status"] = json.loads(input)["state"]
        elif "-X" in command:
            self.sent["comment"] = json.loads(input)["body"]
        return subprocess.CompletedProcess(command, 0, "", "")


PR_WITH_A_LOCAL_FOLDER = {"number": 7, "state": "OPEN", "body": "Evidence in ~/.cache/x"}
LOCAL_FOLDER = (
    "\n- **Local folder:** the PR names `~/.cache/x`, which only the Mac can open. Copy what matters into the PR."
)


@pytest.mark.parametrize(
    ("pr", "checked", "status", "comment"),
    [
        (None, True, "failure", None),
        (PR_WITH_A_LOCAL_FOLDER, True, "failure", f"{check.MARKER}\nRed here{LOCAL_FOLDER}"),
        (
            {"number": 7, "state": "OPEN", "body": ""},
            False,
            "pending",
            f"{check.MARKER}\n**Not proven: the check has no result for commit `1111111`, the PR's last commit.** "
            f"Its fast tests have not ended, or it was {check.UNCHECKED}.",
        ),
    ],
    ids=["no-pr", "pr", "pr-no-check"],
)
def test_post_sends_the_saved_result_as_the_status_and_the_pr_comment_noting_a_local_folder(
    monkeypatch, pr, checked, status, comment
):
    github = FakeGitHub(pr)
    monkeypatch.setattr(check, "run", github.run)
    if checked:
        check.keep(check.commit_file("1" * 40), {"status": "failure", "headline": "Red", "comment": "Red here"})
    check.post("1" * 40, "pr")
    assert (github.sent["status"], github.sent.get("comment")) == (status, comment)


def test_a_pr_github_cannot_read_stops_the_check(monkeypatch):
    monkeypatch.setattr(check, "run", FakeGitHub("down").run)
    with pytest.raises(SystemExit, match="gh pr view failed: HTTP 502"):
        check.pr_of("pr")


@pytest.fixture
def main_head(repo):
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").touch()
    return git(repo, "rev-parse", "HEAD")


def test_after_a_model_area_merge_main_runs_setup_the_model_run_and_the_reel_keeps_its_output_then_installs(
    repo, main_head, monkeypatch, capsys
):
    mac = Mac(monkeypatch)
    assert check.main_check(repo, None) == 0
    model_run, reel = f"run {' '.join(real_runs.MODEL_RUN_FILES)}", f"run {check.REEL_AFTER_A_MERGE}"
    head = main_head[:7]
    assert mac.ran == [*STEPS, "setup", model_run, f"install {head}", "status success"]
    assert "| Reel En Nasa | | done, new to the model run | |" in capsys.readouterr().out
    assert (real_runs.main_output(check.output_shape(main_head, repo)) or {}).get("commit") == main_head
    mac = Mac(monkeypatch)
    assert (check.main_check(repo, None), mac.ran) == (0, [])
    assert check.main_check(repo, "the install failed while a job ran") == 0
    assert mac.ran == [*STEPS, reel, f"install {head}", "status success"]
    assert "| Reel En Nasa | | done, 30.0 s | |" in capsys.readouterr().out
    monkeypatch.setattr(real_runs, "machine_key", lambda: ["25G400", "/tools/whisper-cli 845096 1"])
    mac = Mac(monkeypatch, runs=every_file(**{"talk-20-ted": done("main") | {"wall_s": 200.0}}))
    assert check.main_check(repo, None) == 1
    assert mac.ran == [*STEPS, "setup", model_run, "status failure"]
    said = capsys.readouterr().out
    assert "Talk 20 Ted is slower: 200.0 s against 30.0 s" in said
    assert f"compared with main's last kept output, at `{head}`" in said
    assert "Your agents keep the unreel they had. If main broke, open a revert PR" in said
    assert real_runs.main_output(check.output_shape(main_head, repo)) is None


@pytest.mark.parametrize(
    ("tests_passed", "rerun", "tests"), [(True, None, ["step"]), (True, "a broken .venv", STEPS), (False, None, STEPS)]
)
def test_main_only_syncs_when_its_exact_files_passed_and_runs_the_fast_tests_when_not_or_when_you_ask(
    repo, main_head, monkeypatch, tests_passed, rerun, tests
):
    real_runs.save_main(check.output_shape(main_head, repo), main_head, every_file())
    Mac(monkeypatch, tests_ok=tests_passed)
    check.keep(check.fast_file(git(repo, "rev-parse", "HEAD^{tree}")), check.fast_tests(repo))
    mac = Mac(monkeypatch)
    assert check.main_check(repo, rerun) == 0
    assert mac.ran == [*tests, f"run {check.REEL_AFTER_A_MERGE}", f"install {main_head[:7]}", "status success"]


@pytest.mark.usefixtures("main_head")
def test_a_check_of_main_whose_status_did_not_reach_github_posts_it_when_run_again(repo, monkeypatch):
    def offline(*_: object) -> None:
        raise SystemExit("gh: error connecting to api.github.com")

    Mac(monkeypatch)
    monkeypatch.setattr(check, "set_status", offline)
    with pytest.raises(SystemExit, match="error connecting"):
        check.main_check(repo, None)
    mac = Mac(monkeypatch)
    assert (check.main_check(repo, None), mac.ran[-1]) == (0, "status success")


@pytest.mark.usefixtures("main_head")
@pytest.mark.parametrize(
    ("mac", "said"),
    [
        ({"tests_ok": False}, "tests failed: tests/test_a.py::test_b"),
        ({"runs": {"items": {}}}, "Reel En Nasa is missing from the model run"),
    ],
)
def test_main_with_failed_fast_tests_or_a_model_run_short_of_a_file_installs_nothing(
    repo, monkeypatch, capsys, mac, said
):
    ran = Mac(monkeypatch, **mac).ran
    assert check.main_check(repo, None) == 1
    assert not [step for step in ran if step.startswith("install")]
    assert said in capsys.readouterr().out


@pytest.mark.parametrize(
    ("reel", "said"),
    [
        (
            lambda: {"items": {"reel-en-nasa": {"state": "failed", "failure": "whisper_error"}}},
            "Reel En Nasa failed: whisper_error",
        ),
        # Built in the test, once the repo fixture points done()'s files at tmp_path.
        (
            lambda: {"items": {"reel-en-nasa": done("slow") | {"wall_s": 41.0}}},
            "Reel En Nasa took 41.0 s, over the 40 s",
        ),
        (
            lambda: {"not_run": "machine not ready: busy"},
            "Not proven: Reel En Nasa did not run: machine not ready: busy",
        ),
    ],
    ids=["failed", "slow", "not_run"],
)
def test_main_whose_reel_failed_is_slow_or_did_not_run_installs_nothing_and_a_not_proven_one_runs_again(
    repo, main_head, monkeypatch, capsys, reel, said
):
    real_runs.save_main(check.output_shape(main_head, repo), main_head, every_file())
    reel = reel()
    mac = Mac(monkeypatch, reel=reel)
    assert check.main_check(repo, None) == 1
    assert said in capsys.readouterr().out
    status = "pending" if "not_run" in reel else "failure"
    assert mac.ran == [*STEPS, f"run {check.REEL_AFTER_A_MERGE}", f"status {status}"]
    mac = Mac(monkeypatch)
    check.main_check(repo, None)
    assert bool(mac.ran) is ("not_run" in reel)


@pytest.mark.usefixtures("main_head")
def test_main_whose_own_setup_fails_is_red_and_runs_no_model_run(repo, monkeypatch, capsys):
    mac = Mac(monkeypatch)
    monkeypatch.setattr(check, "set_up", lambda checkout: "swiftc: error")
    assert check.main_check(repo, None) == 1
    assert mac.ran == [*STEPS, "status failure"]
    assert "main's own `unreel setup` failed: swiftc: error" in capsys.readouterr().out


def test_the_check_of_main_runs_only_in_a_clean_checkout_of_origin_main(repo, monkeypatch):
    Mac(monkeypatch)
    commit(repo, "src/unreel/model/words.py")
    with pytest.raises(SystemExit, match="clean checkout of origin/main"):
        check.main_check(repo, None)
    git(repo, "reset", "-q", "--hard", "origin/main")
    (repo / "README.md").write_text("dirty")
    git(repo, "add", "README.md")
    with pytest.raises(SystemExit, match="clean checkout of origin/main"):
        check.main_check(repo, None)


def test_mains_output_holds_while_the_model_area_and_its_files_stay_the_same(repo):
    shape = check.output_shape(git(repo, "rev-parse", "HEAD"), repo)
    assert check.output_shape(commit(repo, "README.md"), repo) == shape
    assert check.output_shape(commit(repo, "src/unreel/job.py"), repo) == shape
    for path in (*check.MODEL_FILES, "src/unreel/model/screen.py"):
        assert check.output_shape(commit(repo, path), repo) != shape


HEAD = "c" * 40
NEWEST = "0123456789abcdef"


def installing(
    monkeypatch, tmp_path, turn_held=(), alive=(), listed=None, newest=NEWEST, shown="done", failing="", main_now=HEAD
):
    """`turn_held` answers each try for the turn, `alive` the runs each try that got it finds; then all is free."""
    installed = tmp_path / "bin" / "unreel"
    listed = listed or f"unreel v0.1.0 [required:  git+file://{tmp_path}@{HEAD}]"
    held, runs = iter(turn_held), iter(alive)
    ran: list[str] = []

    def answer(said):
        if said == "uv tool dir --bin":
            return str(installed.parent)
        if said == "uv tool list --show-version-specifiers":
            return listed
        if said == "unreel list --state done --last 1":
            return json.dumps({"id": newest, "state": "done"}) + "\n" if newest else ""
        if said == f"unreel show {newest}":
            return json.dumps({"id": newest, "state": shown})
        if said == "git -C checkout rev-parse origin/main":
            return main_now
        return "{}"

    def run(command, check=True, input=None, cwd=None, fds=()):
        said = " ".join(map(str, command)).replace(str(installed), "unreel")
        said = said.replace(f" {tmp_path} ", " checkout ")
        named = said.split(" -c ")[0].split(" -o ")[0].split(" --turn-fd ")[0]
        ran.append(named + (" holding the turn" if fds and said.endswith(f"--turn-fd {fds[0]}") else ""))
        return subprocess.CompletedProcess(command, int(bool(failing) and failing in said), answer(said), "refused")

    def try_lock(path):
        return None if next(held, False) else os.open(path, os.O_RDWR | os.O_CREAT)

    monkeypatch.setattr(check, "run", run)
    monkeypatch.setattr(check, "try_lock", try_lock)
    monkeypatch.setattr(machine, "alive_runs", lambda *kinds: [run for run in next(runs, []) if run["kind"] in kinds])
    monkeypatch.setattr(machine, "holder", lambda: "job a holds the machine")
    monkeypatch.setattr(real_runs, "sleep", lambda seconds: None)
    (tmp_path / ".python-version").write_text("3.13\n")
    return ran


def test_the_install_waits_for_the_turn_with_no_benchmark_or_waiting_job_then_reads_back_what_your_agents_run(
    monkeypatch, tmp_path, capsys
):
    benchmark_run = {"kind": "benchmark", "checkout": "unreel"}
    waiting = {"kind": "waiting", "id": "abc"}
    ran = installing(monkeypatch, tmp_path, turn_held=[True, False, False], alive=[[benchmark_run], [waiting]])
    slept: list[float] = []
    monkeypatch.setattr(real_runs, "sleep", slept.append)
    v = check.Verdict()
    check.install(tmp_path, HEAD, v)
    assert slept == [real_runs.MAC_POLL_S] * 3
    assert (v.state, v.table) == ("Green", [f"| the installed unreel | | ccccccc: status answers, {NEWEST} done | |"])
    assert ran == [
        "uv tool dir --bin",
        "git -C checkout fetch -q origin main",
        "git -C checkout rev-parse origin/main",
        "uv export --quiet --locked --no-dev --no-hashes --no-emit-project",
        "uv tool install --force --python 3.13 --managed-python",
        "unreel setup --with-hebrew holding the turn",
        "uv tool list --show-version-specifiers",
        "unreel status",
        "unreel list --state done --last 1",
        f"unreel show {NEWEST}",
    ]
    assert capsys.readouterr().out.splitlines() == [
        "check: waiting, as long as it takes, for no job to run or wait: job a holds the machine",
        "check: waited 0.0 minutes for no job to run or wait",
    ]


def test_an_older_check_of_main_installs_nothing_once_main_moved_on(monkeypatch, tmp_path):
    ran = installing(monkeypatch, tmp_path, main_now="d" * 40)
    v = check.Verdict()
    check.install(tmp_path, HEAD, v)
    assert (v.state, v.notes) == (
        "Green",
        ["main moved to `ddddddd` during this check: no install, the check of it installs"],
    )
    assert not [said for said in ran if "uv tool install" in said or "setup" in said]


@pytest.mark.parametrize(
    ("given", "missed"),
    [
        ({"listed": "unreel v0.1.0 [required:  git+file:///old@abc]"}, "`uv tool list` does not name git+file://"),
        ({"shown": "failed"}, f"`unreel show {NEWEST}` is not done"),
        ({"failing": "setup"}, "`unreel setup` failed: refused"),
        ({"newest": None}, "`unreel list --state done --last 1` names no done record"),
    ],
)
def test_an_install_that_reads_back_wrong_is_red_saying_your_agents_run_the_old_or_a_broken_unreel(
    monkeypatch, tmp_path, given, missed
):
    installing(monkeypatch, tmp_path, **given)
    v = check.Verdict()
    check.install(tmp_path, HEAD, v)
    [said] = v.worse
    assert said.startswith("your agents run the old or a broken unreel: ")
    assert missed in said


def test_mains_own_setup_waits_for_the_update_turn_and_says_what_failed(monkeypatch, tmp_path):
    ran = installing(monkeypatch, tmp_path, turn_held=[True, False])
    assert check.set_up(tmp_path) == ""
    assert ran == [f"{tmp_path}/.venv/bin/unreel setup --with-hebrew holding the turn"]
    installing(monkeypatch, tmp_path, failing="setup")
    assert check.set_up(tmp_path) == "exit 1: refused"
