import shlex
import subprocess

import pytest
import tlc

import check
import ci_local


def test_github_runs_the_fast_steps_of_the_macs_check_word_for_word_after_fetching_what_they_need():
    steps = ci_local.workflow("check")["jobs"]["check"]["steps"]
    runs = [shlex.split(step["run"]) for step in steps if "run" in step]
    go_fetch = ["uv", "run", "--locked", "python", "hooks/go.py", "fetch"]
    assert runs == [["uv", "sync", "--locked"], shlex.split(tlc.FETCH), go_fetch, *check.STEPS.values()]


def test_every_job_of_both_workflows_runs_on_a_runner_ci_local_stands_in_for():
    jobs = [job for name in ("check", "release") for job in ci_local.workflow(name)["jobs"].values()]
    assert {job["runs-on"] for job in jobs} <= ci_local.RUNNER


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
