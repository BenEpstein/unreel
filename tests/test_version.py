import json
import subprocess
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

from unreel import cli, machine
from unreel.settings import Settings

CHECKOUT = Path(__file__).resolve().parents[1]
PACKAGE = tomllib.loads((CHECKOUT / "pyproject.toml").read_text())["project"]["version"]


def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direct_url: dict[str, object] | None) -> None:
    info = tmp_path / "unreel-2.3.4.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.4\nName: unreel\nVersion: 2.3.4\n")
    if direct_url is not None:
        (info / "direct_url.json").write_text(json.dumps(direct_url))
    monkeypatch.setattr(machine, "_CHECKOUT", tmp_path / "site-packages")
    found = metadata.distribution
    monkeypatch.setattr(
        metadata, "distribution", lambda name: metadata.PathDistribution(info) if name == "unreel" else found(name)
    )


@pytest.mark.parametrize(
    "direct_url",
    [None, {"url": "https://example.com/unreel-2.3.4-py3-none-any.whl", "archive_info": {}}],
    ids=["from an index", "from a release file"],
)
def test_a_release_install_names_the_package_version_alone(tmp_path, monkeypatch, direct_url):
    installed(tmp_path, monkeypatch, direct_url)
    assert machine.version() == "2.3.4"


def test_an_install_from_a_folder_is_refused_since_its_commit_is_unknown(tmp_path, monkeypatch):
    installed(tmp_path, monkeypatch, {"url": "file:///src/unreel", "dir_info": {}})
    with pytest.raises(SystemExit, match="installed from a folder"):
        machine.version()


def test_an_install_from_a_git_commit_names_the_version_and_the_commit(tmp_path, monkeypatch):
    commit = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b"
    installed(tmp_path, monkeypatch, {"url": "file:///src/unreel", "vcs_info": {"vcs": "git", "commit_id": commit}})
    assert machine.version() == "2.3.4+1a2b3c4d5e6f"


def test_a_checkout_names_the_version_and_its_commit_even_once_a_tag_exists(tmp_path, monkeypatch):
    def git(*args: str) -> str:
        return subprocess.check_output(["/usr/bin/git", "-C", str(tmp_path), *args], text=True).strip()

    (tmp_path / "file").write_text("a")
    git("init", "--quiet")
    git("add", "file")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "a")
    git("tag", "v2.3.4")
    head = git("rev-parse", "--short=12", "HEAD")
    monkeypatch.setattr(machine, "_CHECKOUT", tmp_path)
    assert machine.version() == f"{PACKAGE}+{head}"
    (tmp_path / "file").write_text("b")
    assert machine.version() == f"{PACKAGE}+{head}.dirty"


def test_status_names_the_version(tmp_path, monkeypatch):
    installed(tmp_path, monkeypatch, None)
    (tmp_path / "library").mkdir()
    assert cli.status(Settings(library=tmp_path / "library"))["version"] == "2.3.4"


def test_a_run_of_the_installed_unreel_names_no_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(machine, "FOLDER", tmp_path)
    monkeypatch.setattr(machine, "_CHECKOUT", tmp_path / "site-packages")
    with machine.announce("job", tmp_path / "library"):
        assert [run["checkout"] for run in machine.alive_runs("job")] == ["installed"]
