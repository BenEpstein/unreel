import re
import shlex
import subprocess

import pytest
import tlc

import check
import ci_local


def runs(job):
    """Every command of the job but the one that names what its cache keeps."""
    return [shlex.split(step["run"]) for step in job["steps"] if "run" in step and step.get("id") != "kept"]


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


def test_every_part_of_the_tests_is_a_matrix_job_of_its_own_as_ci_local_runs_it():
    job = ci_local.workflow("check")["jobs"]["tests"]
    named = [(name, runs(each)[-1][-2:]) for name, each in ci_local.each("tests", job)]
    assert named == [(f"tests ({n})", ["--part", f"{n}/4"]) for n in (1, 2, 3, 4)]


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
