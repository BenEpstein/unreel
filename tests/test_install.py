import json
import re
import subprocess
from pathlib import Path

import program
import pytest
from yt_dlp.utils import parse_bytes

from unreel import cli, update
from unreel.model import limits
from unreel.settings import Settings

CHECKOUT = Path(__file__).resolve().parents[1]
INSTALL = CHECKOUT / "install.sh"
PYTHON = (CHECKOUT / ".python-version").read_text().strip()
GITHUB = "https://github.com/BenEpstein/unreel/releases/download"


def release(tag, *files):
    return {
        "tag_name": tag,
        "assets": [{"name": file, "browser_download_url": f"{GITHUB}/{tag}/{file}"} for file in files],
    }


UNAME = "import sys\nprint({{'-s': '{kernel}', '-m': '{machine}'}}[sys.argv[1]])"
DF = "print('Filesystem 1024-blocks Used Available')\nprint('/dev/disk 9 9 {available}')"
NEWEST_WHEEL = [
    release("tools-1", "whisper-cli", "unreel-ocr"),
    release("v0.3.0", "unreel-0.3.0.tar.gz", "unreel-0.3.0-py3-none-any.whl", "unreel-0.3.0-constraints.txt"),
    release("v0.2.0", "unreel-0.2.0-py3-none-any.whl", "unreel-0.2.0-constraints.txt"),
]


class Mac:
    """A scratch HOME, a PATH of fakes, and a release listing on disk: no network, no real uv."""

    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.path = tmp_path / "path"
        self.path.mkdir()
        self.tool_bin = self.home / ".local" / "bin"
        self.said = tmp_path / "said.jsonl"
        self.releases = tmp_path / "releases.json"
        self.releases.write_text(json.dumps(NEWEST_WHEEL))
        record = ["import json, sys", f"open({str(self.said)!r}, 'a').write(json.dumps(sys.argv) + '\\n')"]
        unreel = tmp_path / "unreel"
        program.program(unreel, "\n".join(record))
        # The uv in PATH installs into the folder UV_TOOL_BIN_DIR names, so a run without it fails.
        self.fake(
            "uv",
            "import os, pathlib",
            *record,
            "if sys.argv[1:3] == ['tool', 'install']:",
            "    bin = pathlib.Path(os.environ['UV_TOOL_BIN_DIR'])",
            "    bin.mkdir(parents=True, exist_ok=True)",
            "    (bin / 'unreel').unlink(missing_ok=True)",
            f"    (bin / 'unreel').symlink_to({str(unreel)!r})",
            # As uv does: the shell's file changes only when the PATH it is given lacks the folder,
            # and a second change, before a new shell has read the first, fails.
            "if sys.argv[1:3] == ['tool', 'update-shell']:",
            "    zshenv = pathlib.Path(os.environ['HOME'], '.zshenv')",
            "    if os.environ['UV_TOOL_BIN_DIR'] in os.environ['PATH'].split(':'):",
            "        print('already in PATH')",
            "    elif zshenv.exists():",
            "        sys.exit('error: not in PATH, but the Zsh configuration files are already up-to-date')",
            "    else:",
            "        zshenv.write_text('export PATH')",
            "        print('Restart your shell to apply changes')",
        )
        self.fake(
            "curl",
            "import os, sys",
            "if sys.argv[2].startswith('file://'):",
            "    os.execv('/usr/bin/curl', ['/usr/bin/curl', *sys.argv[1:]])",
            "print('no network:', *sys.argv[1:], file=sys.stderr)",
            "sys.exit(7)",
        )

    def fake(self, tool: str, *lines: str) -> None:
        (self.path / tool).unlink(missing_ok=True)
        program.program(self.path / tool, "\n".join(lines))

    def install(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {"HOME": str(self.home), "PATH": f"{self.path}:/usr/bin:/bin", "UNREEL_RELEASES": self.releases.as_uri()}
        return subprocess.run(["/bin/bash", INSTALL, *args], env=env, text=True, capture_output=True)

    def calls(self) -> list[list[str]]:
        if not self.said.exists():
            return []
        return [[Path(argv[0]).name, *argv[1:]] for argv in map(json.loads, self.said.read_text().splitlines())]


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


@pytest.mark.parametrize("args", [[], ["--with-hebrew"]], ids=["english", "hebrew"])
def test_install_twice_installs_the_newest_wheel_then_sets_up_each_time(mac, args):
    wheel = f"{GITHUB}/v0.3.0/unreel-0.3.0-py3-none-any.whl"
    constraints = f"{GITHUB}/v0.3.0/unreel-0.3.0-constraints.txt"
    once = [
        ["uv", "tool", "install", "--python", PYTHON, "--managed-python", "-c", constraints, f"unreel @ {wheel}"],
        ["uv", "tool", "update-shell"],
        ["unreel", "setup", *args],
    ]
    for _ in range(2):
        done = mac.install(*args)
        assert done.returncode == 0, done.stderr
        assert done.stdout.endswith("Open a new terminal, and `unreel` works there.\n")
    assert mac.calls() == once + once


def test_install_finds_the_newest_constraints_at_the_top_of_a_listing_longer_than_a_pipe_holds(mac):
    older = [
        release(f"v0.2.{n}", f"unreel-0.2.{n}-py3-none-any.whl", f"unreel-0.2.{n}-constraints.txt") for n in range(400)
    ]
    mac.releases.write_text(json.dumps([*NEWEST_WHEEL, *older], indent=2))
    assert mac.releases.stat().st_size > 128 * 1024
    done = mac.install()
    assert done.returncode == 0, done.stderr
    assert mac.calls()[0][-2] == f"{GITHUB}/v0.3.0/unreel-0.3.0-constraints.txt"


def test_install_finds_the_uv_it_installed_before_the_shell_has_it_on_path(mac):
    mac.tool_bin.mkdir(parents=True)
    (mac.path / "uv").rename(mac.tool_bin / "uv")
    done = mac.install()
    assert done.returncode == 0, done.stderr
    assert "uv: installing" not in done.stdout
    assert "Restart your shell to apply changes" in done.stdout
    assert mac.calls()[-1] == ["unreel", "setup"]


def test_install_and_update_take_the_same_wheel_and_constraints(mac, monkeypatch):
    monkeypatch.setattr(update, "RELEASES", mac.releases.as_uri())
    assert mac.install().returncode == 0
    wheel, constraints = update.newest_release()
    assert mac.calls()[0][-3:] == ["-c", constraints, f"unreel @ {wheel}"]


def test_install_refuses_a_release_without_its_constraints_and_installs_nothing(mac):
    mac.releases.write_text(
        json.dumps([release("v0.3.0", "unreel-0.3.0-py3-none-any.whl", "unreel-0.2.0-constraints.txt")])
    )
    done = mac.install()
    assert done.returncode == 1
    assert (
        f"the release of {GITHUB}/v0.3.0/unreel-0.3.0-py3-none-any.whl holds no unreel-0.3.0-constraints.txt"
        in done.stderr
    )
    assert mac.calls() == []


def test_install_installs_on_the_python_the_tests_run_on():
    assert f"PYTHON={PYTHON}\n" in INSTALL.read_text()


HOW_IT_WORKS = (CHECKOUT / "docs" / "how-it-works.md").read_text()
USAGE = (CHECKOUT / "docs" / "usage.md").read_text()
DEFAULTS = Settings()


@pytest.mark.parametrize(
    ("page", "number"),
    [
        (HOW_IT_WORKS, f"{limits.PDF_MAX_PAGES} pages"),
        (HOW_IT_WORKS, f"{DEFAULTS.max_duration_s / 3600:g} hours"),
        (HOW_IT_WORKS, f"{parse_bytes(DEFAULTS.max_download) / 2**30:g} GB"),
        (HOW_IT_WORKS, f"every {DEFAULTS.instagram_gap_s} s"),
        (HOW_IT_WORKS, f"{DEFAULTS.keep_days} days by default"),
        (USAGE, f"up to {cli._read_parser().get_default('wait'):g} s"),
    ],
    ids=[
        "pdf pages",
        "longest source",
        "biggest download",
        "instagram gap",
        "keep days",
        "first wait",
    ],
)
def test_the_docs_name_the_numbers_the_code_holds(page, number):
    assert re.search(rf"(?<![\d.]){re.escape(number)}", page), number


def test_install_reads_the_releases_update_reads():
    assert f'RELEASES="${{UNREEL_RELEASES:-{update.RELEASES}}}"' in INSTALL.read_text()


@pytest.mark.parametrize(
    "listing", [[], [release("tools-1", "whisper-cli")]], ids=["no release", "only the tools release"]
)
def test_install_with_no_release_of_unreel_says_so_and_installs_nothing(mac, listing):
    mac.releases.write_text(json.dumps(listing))
    done = mac.install()
    assert done.returncode == 1
    assert f"install refused: no release at {mac.releases.as_uri()} holds an unreel wheel" in done.stderr
    assert mac.calls() == []


def test_install_that_cannot_read_the_releases_names_the_link_and_installs_nothing(mac):
    mac.releases.unlink()
    done = mac.install()
    assert done.returncode == 1
    assert f"install refused: cannot read the releases at {mac.releases.as_uri()}" in done.stderr
    assert mac.calls() == []


@pytest.mark.parametrize(
    ("tool", "lines", "said"),
    [
        ("uname", [UNAME.format(kernel="Darwin", machine="x86_64")], "a Mac with Apple silicon"),
        ("uname", [UNAME.format(kernel="Linux", machine="arm64")], "a Mac with Apple silicon"),
        ("df", [DF.format(available=2048000)], "needs 2200 MB free"),
    ],
    ids=["intel", "linux", "low disk"],
)
def test_install_refuses_before_anything_on_the_wrong_machine(mac, tool, lines, said):
    mac.fake(tool, *lines)
    done = mac.install()
    assert done.returncode == 1
    assert said in done.stderr
    assert mac.calls() == []


def test_install_hebrew_needs_more_disk(mac):
    mac.fake("df", DF.format(available=3072000))
    assert mac.install().returncode == 0
    done = mac.install("--with-hebrew")
    assert done.returncode == 1
    assert "needs 5200 MB free" in done.stderr


def test_install_refuses_an_unknown_argument(mac):
    done = mac.install("--hebrew")
    assert done.returncode == 1
    assert "unknown arguments: --hebrew. The only one is --with-hebrew" in done.stderr
    assert mac.calls() == []
