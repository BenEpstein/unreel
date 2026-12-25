import json
import os
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

from . import audit, machine
from .setup import DOWNLOAD_STALL_S, take_turn

RELEASES = "https://api.github.com/repos/BenEpstein/unreel/releases"
# uv reads no .python-version for a tool: without --python it takes the newest Python it has, else the first on
# PATH, else downloads its newest.
PYTHON = "3.13"


WHEEL = "-py3-none-any.whl"
# Beside each wheel, the release's uv.lock as `uv export --prune yt-dlp` writes it: the versions the release was tested
# with. yt-dlp and what only it needs stay out, so install and update take the newest: a new yt-dlp pins its own
# yt-dlp-ejs and caps curl-cffi, and a lock's would hold it back.
CONSTRAINTS = "-constraints.txt"


def newest_release() -> tuple[str, str]:
    """The newest release's wheel and its constraints."""
    try:
        with urllib.request.urlopen(RELEASES, timeout=DOWNLOAD_STALL_S) as response:
            releases = json.load(response)
    except urllib.error.URLError as error:
        raise SystemExit(f"update refused: cannot read the releases at {RELEASES}: {error}") from error
    for release in releases:
        assets = {asset["name"]: str(asset["browser_download_url"]) for asset in release["assets"]}
        for name, url in assets.items():
            if name.startswith("unreel-") and name.endswith(WHEEL):
                constraints = name.removesuffix(WHEEL) + CONSTRAINTS
                if constraints not in assets:
                    raise SystemExit(f"update refused: the release {release['tag_name']} holds no {constraints}")
                return url, assets[constraints]
    raise SystemExit(f"update refused: no release at {RELEASES} holds an unreel wheel")


def update() -> int:
    uv = machine.uv_tool("update")
    if uv is None:
        raise SystemExit(
            f"update refused: this unreel runs from {sys.prefix}, not from `uv tool install`. "
            "A checkout updates with git pull and uv sync"
        )
    if commit := machine.git_commit():
        raise SystemExit(
            f"update refused: this unreel was installed from the git commit {commit}, and the newest release can be "
            "older. Install a newer commit the way this one was installed"
        )
    entrypoints = tomllib.loads((Path(sys.prefix) / "uv-receipt.toml").read_text())["tool"]["entrypoints"]
    command = next(Path(entry["install-path"]) for entry in entrypoints if entry["name"] == "unreel")
    wheel, constraints = newest_release()
    turn = take_turn("update")
    try:
        with machine.admitting():
            if waiting := machine.alive_runs("waiting"):
                raise SystemExit(
                    f"update refused: job {waiting[0]['id']} waits its turn. Run update when no job runs or waits"
                )
            print(f"unreel {machine.version()}: installing {wheel} and the newest yt-dlp", flush=True)
            env = {**os.environ, "UV_TOOL_DIR": str(Path(sys.prefix).parent), "UV_TOOL_BIN_DIR": str(command.parent)}
            install = [
                uv,
                "tool",
                "install",
                "--force",
                "--python",
                PYTHON,
                "--managed-python",
                "--upgrade-package",
                "yt-dlp",
                "-c",
                constraints,
                f"unreel @ {wheel}",
            ]
            if subprocess.run(install, env=env).returncode:
                raise SystemExit(f"update stopped: uv tool install of {wheel} failed, said above")
        setup = [str(command), "setup", "--turn-fd", str(turn)]
        return subprocess.run(setup, pass_fds=(turn,), env=audit.child_environment()).returncode
    finally:
        os.close(turn)
