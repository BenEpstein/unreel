import re
import shlex
import subprocess

import pytest
import tlc

import check
import ci_local

# No command runs inside it: its quotes hold no `(` and no backtick.
NAMES_A_VALUE = re.compile(r'echo "\w+=[^"`(]*" >> "\$GITHUB_OUTPUT"')


def runs(job):
    """Every command of the job but a step that only names values for a later step, such as what a cache keeps."""
    commands = [step["run"] for step in job["steps"] if "run" in step]
    return [
        shlex.split(command)
        for command in commands
        if not all(NAMES_A_VALUE.fullmatch(line) for line in command.splitlines())
    ]


def test_github_runs_the_fast_steps_of_the_macs_check_word_for_word_after_fetching_what_they_need():
    jobs = ci_local.workflow("check")["jobs"]
    parts = jobs["tests"]["strategy"]["matrix"]["part"]
    assert parts == list(range(1, len(parts) + 1))
    sync = ["uv", "sync", "--locked"]
    go_fetch = ["uv", "run", "--locked", "python", "hooks/go.py", "fetch"]
    part = shlex.split(f"--part ${{{{ matrix.part }}}}/{len(parts)}")
    steps = {**check.STEPS, "tests": [*check.STEPS["tests"], *part]}
    assert {name: runs(job) for name, job in jobs.items()} == {
        "lint": [sync, steps.pop("lint"), steps.pop("format"), steps.pop("types")],
        "tests": [sync, shlex.split(tlc.FETCH), steps.pop("tests")],
        "go": [sync, go_fetch, steps.pop("go")],
    }
    assert steps == {}


# A sixth Mac job would wait for one of the 5 GitHub runs at once for an account.
def test_every_part_of_the_tests_is_a_job_of_its_own_and_one_push_starts_no_more_than_5_mac_jobs():
    jobs = ci_local.workflow("check")["jobs"]
    tests = ci_local.each("tests", jobs["tests"])
    assert [(name, runs(job)[-1][-2:]) for name, job in tests] == [
        (f"tests ({n})", ["--part", f"{n}/4"]) for n in (1, 2, 3, 4)
    ]
    on_a_mac = [
        job
        for name, matrix in jobs.items()
        for _, job in ci_local.each(name, matrix)
        if job["runs-on"] != "ubuntu-24.04"
    ]
    assert len(on_a_mac) <= 5


def test_every_job_of_both_workflows_runs_on_a_runner_and_an_action_ci_local_stands_in_for_pinned_by_its_commit():
    jobs = [job for name in ("check", "release") for job in ci_local.workflow(name)["jobs"].values()]
    assert {job["runs-on"] for job in jobs} <= ci_local.RUNNER
    uses = [step["uses"].split("@") for job in jobs for step in job["steps"] if "uses" in step]
    assert {action for action, _ in uses} <= set(ci_local.USES)
    assert all(re.fullmatch("[0-9a-f]{40}", commit) for _, commit in uses)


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
