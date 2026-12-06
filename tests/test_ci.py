import re
import shlex
import subprocess
import sys

import pytest
import sharding
import tlc

import check
import ci_local


def _without_no_sync(cmd: list[str]) -> list[str]:
    return [arg for arg in cmd if arg != "--no-sync"]


def test_github_runs_the_fast_steps_of_the_macs_check_word_for_word_after_fetching_what_they_need():
    jobs = ci_local.workflow("check")["jobs"]
    go_fetch = ["uv", "run", "--locked", "python", "hooks/go.py", "fetch"]
    expanded = ci_local.expand("tests", jobs["tests"])
    shards = len(expanded) + 1
    lint_runs = [shlex.split(step["run"]) for step in jobs["lint"]["steps"] if "run" in step]
    assert lint_runs[0][:3] == ["uv", "sync", "--locked"]
    assert [_without_no_sync(cmd) for cmd in lint_runs[1:]] == [
        check.STEPS["lint"],
        check.STEPS["format"],
        check.STEPS["types"],
    ]
    go_runs = [shlex.split(step["run"]) for step in jobs["go"]["steps"] if "run" in step]
    assert go_runs[0][:3] == ["uv", "sync", "--locked"]
    assert [_without_no_sync(cmd) for cmd in go_runs[1:]] == [
        shlex.split(tlc.FETCH),
        go_fetch,
        check.STEPS["go"],
        [*check.STEPS["tests"], "--shard", f"{shards}/{shards}"],
    ]
    for i, (_, job) in enumerate(expanded, 1):
        runs = [shlex.split(step["run"]) for step in job["steps"] if "run" in step]
        assert runs[0][:3] == ["uv", "sync", "--locked"]
        assert [_without_no_sync(cmd) for cmd in runs[1:]] == [
            [*check.STEPS["tests"], "--shard", f"{i}/{shards}"],
        ]
    assert set(check.STEPS) == {"lint", "format", "types", "tests", "go"}


def test_every_job_of_both_workflows_runs_on_a_runner_and_uses_pinned_actions_ci_local_stands_in_for():
    jobs = [job for name in ("check", "release") for job in ci_local.workflow(name)["jobs"].values()]
    assert {job["runs-on"] for job in jobs} <= ci_local.RUNNER
    uses = [step["uses"] for job in jobs for step in job["steps"] if "uses" in step]
    assert {u.split("@")[0] for u in uses} <= set(ci_local.USES)
    assert all(re.fullmatch(r"[0-9a-f]{40}", u.split("@", 1)[1]) for u in uses)


def test_sharding_partitions_every_test_file_once_and_pins_formal_to_the_last_shard():
    assigned = sharding.plan(ci_local.REPO, 5)
    actual = sorted(path.relative_to(ci_local.REPO).as_posix() for path in (ci_local.REPO / "tests").rglob("test_*.py"))
    assert sorted(assigned) == actual
    assert set(assigned.values()) == {1, 2, 3, 4, 5}
    for pinned in sharding.FORMAL_FILES:
        assert assigned[pinned] == 5
    for bad in ("0/5", "6/5", "1/0", "abc"):
        with pytest.raises(ValueError, match="--shard"):
            sharding.parse(bad)
    failed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--shard", "0/5", "tests/test_fold.py"],
        capture_output=True,
        text=True,
    )
    assert failed.returncode == 4


def test_only_the_release_jobs_run_in_the_sandbox():
    assert set(ci_local.workflow("release")["jobs"]) == ci_local.SANDBOXED


def test_a_workflow_that_is_not_there_is_refused_by_name():
    with pytest.raises(SystemExit, match=r"want one nothing\.yml"):
        ci_local.workflow("nothing")


# GitHub's default shell runs `bash -e`, and `shell: bash` adds pipefail: a failed command before a pipe fails
# only the second.
@pytest.mark.parametrize(("shell", "pipe_fails"), [(None, False), ("bash", True)])
def test_a_step_runs_in_the_shell_github_would_run_it_in(tmp_path, shell, pipe_fails):
    command = ci_local.shell(shell)
    assert command is not None

    def runs(script: str) -> int:
        (tmp_path / "step.sh").write_text(script)
        return subprocess.run([*command, tmp_path / "step.sh"]).returncode

    assert runs("true | true\n") == 0
    assert runs("false\necho after\n") != 0
    assert (runs("false | true\n") != 0) == pipe_fails


def test_a_shell_this_script_cannot_run_is_named_as_none():
    assert ci_local.shell("pwsh") is None
