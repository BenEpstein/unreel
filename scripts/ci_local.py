"""Runs every step of the check and release workflows on this Mac, as a fresh GitHub runner would, and times each.

uv run --locked python scripts/ci_local.py

Each job gets its own clone of this checkout's HEAD, a fresh HOME (so its own uv cache and Python), and a PATH of uv and
the system folders only. The release jobs also get a sandbox that denies the real home folder: nothing of this Mac's
library, tools folder, settings or caches can reach them. The check job runs outside it, as `check.py push` runs the
same tests, since macOS's sandbox refuses every setuid program, such as the /bin/ps its tests list processes with. The
runner's `uses:` steps are the clone (checkout) and uv on PATH (setup-uv). Only GitHub can attest and publish, so the
attestation is skipped and named, and a stand-in `gh` checks each file a release would upload and makes no release.
Everything is deleted at the end.
"""

import itertools
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
SANDBOXED = {"tools", "wheel"}
RUNNER = {"macos-15", "ubuntu-24.04"}
JOB_IF = re.compile(r"startsWith\(github\.ref, '([^']+)'\)")
TOKEN = {"${{ github.token }}": "ci-local-no-token"}
USES = {
    "actions/checkout": "as the job's clone",
    "astral-sh/setup-uv": "as uv on PATH",
    "actions/cache": None,
    "actions/attest-build-provenance": None,
}
GH = """#!/bin/sh
[ "$1 $2" = "release create" ] || { echo "ci_local's gh stands in for release create only, not: $*" >&2; exit 1; }
tag=$3
shift 3
for arg; do
  case $arg in
    -*) ;;
    */*) [ -f "$arg" ] || { echo "no matches found for \\`$arg\\`" >&2; exit 1; }; shasum -a 256 "$arg" ;;
  esac
done
echo "ci_local: would release $tag"
"""


def shell(name: str | None) -> list[str] | None:
    """GitHub's own command for a step's `shell:`, or None for one this script does not run."""
    return {None: ["bash", "-e"], "bash": ["bash", "--noprofile", "--norc", "-eo", "pipefail"]}.get(name)


def workflow(name: str) -> dict[Any, Any]:
    found = list(REPO.glob(f".github/workflows*/{name}.yml"))
    if len(found) != 1:
        raise SystemExit(f"ci_local: want one {name}.yml under .github/workflows*/, found {found}")
    loaded: dict[Any, Any] = yaml.safe_load(found[0].read_text())
    return loaded


def events(version: str) -> dict[str, tuple[str, str]]:
    return {
        "lint": ("pull_request", "refs/pull/1/merge"),
        "go": ("pull_request", "refs/pull/1/merge"),
        "tests": ("pull_request", "refs/pull/1/merge"),
        "tools": ("workflow_dispatch", "refs/tags/tools-1"),
        "wheel": ("push", f"refs/tags/v{version}"),
    }


def expand(name: str, job: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    matrix: dict[str, list[object]] = job.get("strategy", {}).get("matrix") or {}
    if not matrix:
        return [(name, job)]
    keys = list(matrix)
    expanded: list[tuple[str, dict[str, Any]]] = []
    for values in itertools.product(*(matrix[k] for k in keys)):
        combo = dict(zip(keys, values, strict=True))
        label = f"{name} ({', '.join(f'{k}={v}' for k, v in combo.items())})"
        steps_out = []
        for step in job["steps"]:
            if "run" in step:
                script = step["run"]
                for k, v in combo.items():
                    script = script.replace(f"${{{{ matrix.{k} }}}}", str(v))
                steps_out.append({**step, "run": script})
            else:
                steps_out.append(step)
        expanded.append((label, {**job, "steps": steps_out}))
    return expanded


def run_job(name: str, job: dict[str, Any], triggers: dict[str, Any], event: str, ref: str) -> tuple[list[str], bool]:
    if event not in triggers:
        raise SystemExit(f"ci_local: job {name} is run as {event}, which its workflow does not trigger on")
    if "if" in job:
        found = JOB_IF.fullmatch(job["if"])
        if not found:
            raise SystemExit(f"ci_local: cannot read job {name}'s if: {job['if']}")
        if not ref.startswith(found[1]):
            raise SystemExit(f"ci_local: job {name} would not run on {ref}")
    if job["runs-on"] not in RUNNER:
        raise SystemExit(f"ci_local: job {name} runs on {job['runs-on']}, not one of {sorted(RUNNER)}")
    safe = re.sub(r"\W+", "-", name).strip("-")
    scratch = Path(tempfile.mkdtemp(prefix=f"unreel-ci-{safe}-"))
    try:
        return steps(name, job, event, ref, scratch)
    finally:
        subprocess.run(["chmod", "-R", "u+w", scratch], check=True)
        shutil.rmtree(scratch)


def steps(name: str, job: dict[str, Any], event: str, ref: str, scratch: Path) -> tuple[list[str], bool]:
    repo, home, on_path, tmp = (scratch / part for part in ("repo", "home", "bin", "tmp"))
    for folder in (home, on_path, tmp):
        folder.mkdir()
    sha = subprocess.check_output(["git", "-C", REPO, "rev-parse", "HEAD"], text=True).strip()
    subprocess.run(["git", "clone", "--quiet", "--no-local", REPO, repo], check=True)
    subprocess.run(["git", "-C", repo, "checkout", "--quiet", "--detach", sha], check=True)
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("ci_local: uv is not on PATH")
    (on_path / "uv").symlink_to(uv)
    (on_path / "gh").write_text(GH)
    (on_path / "gh").chmod(0o755)
    summary = scratch / "summary.md"
    env = {
        "HOME": str(home),
        "PATH": f"{on_path}:/usr/bin:/bin:/usr/sbin:/sbin",
        "TMPDIR": str(tmp),
        "LANG": "en_US.UTF-8",
        "CI": "true",
        "GITHUB_ACTIONS": "true",
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REF": ref,
        "GITHUB_REF_NAME": ref.removeprefix("refs/tags/").removeprefix("refs/pull/"),
        "GITHUB_SHA": sha,
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_WORKSPACE": str(repo),
        "RUNNER_TEMP": str(tmp),
    }
    sandbox = f'(version 1)(allow default)(deny file-read* file-write* (subpath "{Path.home()}"))'
    done = []
    for number, step in enumerate(job["steps"], 1):
        if "uses" in step:
            action = step["uses"].split("@")[0]
            if action not in USES:
                raise SystemExit(f"ci_local: job {name} uses {action}, which this script does not stand in for")
            done.append(f"| `{name}` | {number} | `{action}` | {USES[action] or 'skipped, GitHub only'} |")
            continue
        script = step["run"]
        runs_in = shell(step.get("shell"))
        if "${{" in script or runs_in is None:
            raise SystemExit(f"ci_local: cannot run job {name}'s step {number} locally: {step}")
        step_env = {key: TOKEN.get(value, value) for key, value in step.get("env", {}).items()}
        if any("${{" in str(value) for value in step_env.values()):
            raise SystemExit(f"ci_local: cannot fill job {name}'s step {number} env: {step['env']}")
        file = scratch / f"step-{number}.sh"
        file.write_text(script)
        command = ["sandbox-exec", "-p", sandbox, *runs_in, str(file)] if name in SANDBOXED else [*runs_in, str(file)]
        began = time.monotonic()
        got = subprocess.run(command, cwd=repo, env=env | step_env, text=True, capture_output=True)
        seconds = time.monotonic() - began
        result = f"| `{name}` | {number} | `{script.splitlines()[0][:70]}` | exit {got.returncode}, {seconds:.1f} s |"
        tail = (got.stdout + got.stderr).strip().splitlines()[-(30 if got.returncode else 4) :]
        print(result + "".join(f"\n  | {line}" for line in tail), flush=True)
        done.append(result)
        if got.returncode:
            return done, False
    if summary.exists():
        print(f"  {name} step summary:\n" + "".join(f"  | {line}\n" for line in summary.read_text().splitlines()))
    return done, True


def machine() -> str:
    def say(*command: str) -> str:
        return subprocess.run(command, text=True, capture_output=True).stdout.strip()

    return (
        f"macOS {platform.mac_ver()[0]}, SDK {say('xcrun', '--show-sdk-version')}, "
        f"{say('swiftc', '--version').splitlines()[0]}, {say('sysctl', '-n', 'machdep.cpu.brand_string')}, "
        f"{os.cpu_count()} cores"
    )


def main() -> None:
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    print(f"ci_local: {machine()}", flush=True)
    rows = ["| Job | Step | Runs | Result |", "|---|---|---|---|"]
    failed = []
    for file in ("check", "release"):
        found = workflow(file)
        for name, job in found["jobs"].items():
            if name not in events(version):
                raise SystemExit(f"ci_local: no local event for job {name}: add it to events()")
            for label, expanded_job in expand(name, job):
                done, ok = run_job(label, expanded_job, found[True], *events(version)[name])
                rows += done
                failed += [] if ok else [label]
    print("\n" + "\n".join(rows))
    if failed:
        raise SystemExit(f"ci_local: failed: {failed}")


if __name__ == "__main__":
    main()
