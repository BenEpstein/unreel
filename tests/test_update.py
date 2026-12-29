import json
import os
import sys
import tomllib
from pathlib import Path

import pytest
from fake_install import installed
from packaging.version import Version
from program import program

from unreel import cli, machine, update
from unreel.settings import Settings
from unreel.store import try_lock

CHECKOUT = Path(__file__).resolve().parents[1]
WHEEL = "https://github.com/BenEpstein/unreel/releases/download/v0.3.0/unreel-0.3.0-py3-none-any.whl"
TESTED_PYTHON = (CHECKOUT / ".python-version").read_text().strip()


def release(tag, *files):
    url = f"https://github.com/BenEpstein/unreel/releases/download/{tag}"
    return {"tag_name": tag, "assets": [{"name": file, "browser_download_url": f"{url}/{file}"} for file in files]}


def script(file: Path, *lines: str) -> None:
    program(file, "\n".join([*lines, ""]))


class Tool:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fakes: Path) -> None:
        self.environment = tmp_path / "uv-tools" / "unreel"
        self.environment.mkdir(parents=True)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.command = self.bin / "unreel"
        (self.environment / "uv-receipt.toml").write_text(
            f'[tool]\nentrypoints = [{{ name = "unreel", install-path = "{self.command}", from = "unreel" }}]\n'
        )
        monkeypatch.setattr(sys, "prefix", str(self.environment))
        self.uv_said = tmp_path / "uv.json"
        self.setup_said = tmp_path / "setup.json"
        uv = tmp_path / "path" / "uv"
        uv.parent.mkdir()
        monkeypatch.setenv("PATH", f"{uv.parent}:{fakes}:/usr/bin:/bin")
        script(
            uv,
            "import json, os, sys",
            "said = [os.environ['UV_TOOL_DIR'], os.environ['UV_TOOL_BIN_DIR'], *sys.argv[1:]]",
            f"json.dump(said, open({str(self.uv_said)!r}, 'w'))",
        )
        script(
            self.command,
            "import fcntl, json, os, sys",
            f"turn = os.open({str(machine.turn_file())!r}, os.O_RDWR)",
            "try:",
            "    fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)",
            "    held = False",
            "except BlockingIOError:",
            "    held = True",
            "handed = os.fstat(int(sys.argv[3])).st_ino == os.fstat(turn).st_ino",
            "said = {'argv': sys.argv[1:3], 'turn_held': held, 'turn_handed': handed}",
            f"json.dump(said, open({str(self.setup_said)!r}, 'w'))",
        )
        self.releases = tmp_path / "releases.json"
        monkeypatch.setattr(update, "RELEASES", self.releases.as_uri())
        monkeypatch.setattr(machine, "version", lambda: "0.1.0")


@pytest.fixture
def tool(tmp_path, monkeypatch, fakes):
    return Tool(tmp_path, monkeypatch, fakes.folder)


def test_update_installs_the_newest_release_and_yt_dlp_then_sets_up_from_it_holding_the_turn(tool):
    tool.releases.write_text(
        json.dumps(
            [
                release("tools-1", "whisper-cli", "unreel-ocr"),
                release(
                    "v0.3.0", "unreel-0.3.0-py3-none-any.whl", "unreel-0.3.0-constraints.txt", "unreel-0.3.0.tar.gz"
                ),
                release("v0.2.0", "unreel-0.2.0-py3-none-any.whl", "unreel-0.2.0-constraints.txt"),
            ]
        )
    )
    assert update.update() == 0
    assert json.loads(tool.uv_said.read_text()) == [
        str(tool.environment.parent),
        str(tool.bin),
        "tool",
        "install",
        "--force",
        "--python",
        TESTED_PYTHON,
        "--managed-python",
        "--upgrade-package",
        "yt-dlp",
        "-c",
        "https://github.com/BenEpstein/unreel/releases/download/v0.3.0/unreel-0.3.0-constraints.txt",
        f"unreel @ {WHEEL}",
    ]
    assert json.loads(tool.setup_said.read_text()) == {
        "argv": ["setup", "--turn-fd"],
        "turn_held": True,
        "turn_handed": True,
    }
    turn = try_lock(machine.turn_file())
    assert turn is not None
    os.close(turn)


@pytest.mark.parametrize(
    "listing",
    [[], [release("tools-1", "whisper-cli")], [release("v1", "yt_dlp-2026.1.1-py3-none-any.whl")]],
    ids=["no release", "only the tools release", "another package's wheel"],
)
def test_update_with_no_release_of_unreel_says_so_and_installs_nothing(tool, listing):
    tool.releases.write_text(json.dumps(listing))
    with pytest.raises(SystemExit, match=r"no release at .* holds an unreel wheel"):
        update.update()
    assert not tool.uv_said.exists()


def test_update_refuses_a_release_without_its_constraints_and_installs_nothing(tool):
    tool.releases.write_text(
        json.dumps([release("v0.3.0", "unreel-0.3.0-py3-none-any.whl", "unreel-0.2.0-constraints.txt")])
    )
    with pytest.raises(SystemExit, match=r"the release v0\.3\.0 holds no unreel-0\.3\.0-constraints\.txt"):
        update.update()
    assert not tool.uv_said.exists()


def test_update_that_cannot_read_the_releases_names_the_link_and_installs_nothing(tool):
    with pytest.raises(SystemExit, match=f"cannot read the releases at {tool.releases.as_uri()}"):
        update.update()
    assert not tool.uv_said.exists()


def test_update_is_refused_while_a_job_holds_the_turn(tool):
    tool.releases.write_text(
        json.dumps([release("v0.3.0", "unreel-0.3.0-py3-none-any.whl", "unreel-0.3.0-constraints.txt")])
    )
    job = try_lock(machine.turn_file())
    assert job is not None
    try:
        with pytest.raises(SystemExit, match="update refused: a job"):
            update.update()
    finally:
        os.close(job)
    assert not tool.uv_said.exists()


def test_update_is_refused_while_a_job_waits_its_turn(tool, tmp_path):
    tool.releases.write_text(
        json.dumps([release("v0.3.0", "unreel-0.3.0-py3-none-any.whl", "unreel-0.3.0-constraints.txt")])
    )
    with machine.announce("waiting", tmp_path / "library", id="abc"), pytest.raises(SystemExit, match="abc waits"):
        update.update()
    assert not tool.uv_said.exists()
    turn = try_lock(machine.turn_file())
    assert turn is not None
    os.close(turn)


def test_update_of_an_install_from_a_git_commit_is_refused_and_installs_nothing(tool, monkeypatch):
    tool.releases.write_text(
        json.dumps([release("v0.3.0", "unreel-0.3.0-py3-none-any.whl", "unreel-0.3.0-constraints.txt")])
    )
    commit = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b"
    installed(tool.environment, monkeypatch, {"url": "file:///src", "vcs_info": {"vcs": "git", "commit_id": commit}})
    with pytest.raises(SystemExit, match=r"update refused: .* git commit 1a2b3c4d5e6f"):
        update.update()
    assert not tool.uv_said.exists()


def test_update_from_a_checkout_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    with pytest.raises(SystemExit, match="not from `uv tool install`"):
        update.update()


def test_status_names_the_yt_dlp_version_the_lock_pins(tmp_path):
    lock = tomllib.loads((CHECKOUT / "uv.lock").read_text())
    pinned = next(package["version"] for package in lock["package"] if package["name"] == "yt-dlp")
    assert Version(cli.status(Settings(library=tmp_path / "library"))["yt_dlp_version"]) == Version(pinned)
