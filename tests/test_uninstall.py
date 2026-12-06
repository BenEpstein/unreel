import os
import sys
from pathlib import Path

import pytest
from fake_funnel import node
from fake_home import SAID, Home
from fake_tailscale import Fakes
from program import program

from unreel import audit, cli, door_setup, funnel, launchd, machine
from unreel import settings as settings_module
from unreel.model.guard import TOOL_SLOTS
from unreel.store import read_jsonl, try_lock, write_json

# Go keeps its module cache read only.
MODULE = "go/path/pkg/mod/tailscale.com@v1.106.3/go.mod"
UNREELS_OWN = [
    "bin/ffmpeg",
    "bin/whisper-cli",
    "bin/whisper-cli.LICENSE",
    "whisper.cpp/build/bin/whisper-cli",
    "llama.cpp/build/bin/llama-server",
    "llama-server/llama-server",
    "llama-server/libllama.1.dylib",
    "llama-server.tar.gz",
    "ocr/unreel-ocr",
    "ocr/0123456789abcdef/unreel-ocr",
    "models/large-v3-turbo.bin",
    "bench/library/a record/log.jsonl",
    "door.log",
    ".lock",
    ".admit",
    ".instagram-last",
    ".blocked",
    ".child.tmp",
    "runs/job-1-abcdef01.json",
    "bin/unreel-funnel",
    "bin/unreel-funnel.source",
    "funnel.log",
    "go/go/bin/go",
    MODULE,
]


@pytest.fixture
def home(fakes, tmp_path, monkeypatch):
    home = Home(tmp_path / "home")
    monkeypatch.setenv("HOME", str(home.folder))
    monkeypatch.delenv("UNREEL_SETTINGS", raising=False)
    monkeypatch.setattr(settings_module, "DEFAULT_FILE", home.folder / ".config" / "unreel" / "settings.toml")
    monkeypatch.setattr(machine, "FOLDER", home.settings.tools)
    monkeypatch.setattr(launchd, "LAUNCH_AGENTS", home.folder / "Library" / "LaunchAgents")
    yield home
    home.unreel("stop")


def files(*folders: Path) -> set[Path]:
    return {path for folder in folders for path in folder.rglob("*") if not path.is_dir()}


def uninstall(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *args: str) -> list[str]:
    monkeypatch.setattr(sys, "argv", ["unreel", "uninstall", *args])
    assert cli.main() == 0
    return capsys.readouterr().out.splitlines()


def door_on(fakes: Fakes) -> None:
    door_setup.open_door(door_setup.ready(), settings_module.load(), with_funnel=False)
    assert fakes.serve() and fakes.loaded()


def test_uninstall_leaves_only_the_library_and_a_reinstall_reads_it(home, fakes, monkeypatch, capsys):
    unreels = [home.folder / ".local", home.folder / ".config", home.folder / "Library"]
    library = home.settings.library
    id = home.read(home.talk([(0.5, 2.5, SAID[0])]))["id"]
    node(home.settings)
    for made in UNREELS_OWN:
        (home.settings.tools / made).parent.mkdir(parents=True, exist_ok=True)
        (home.settings.tools / made).touch()
    (home.settings.tools / MODULE).chmod(0o444)
    (home.settings.tools / MODULE).parent.chmod(0o555)
    for slot in TOOL_SLOTS:
        write_json(
            machine.child_file(slot),
            {"boot": "an earlier boot", "worker": 1, "worker_started": 0, "pid": 1, "members": []},
        )
    door_on(fakes)
    funnel.turn_on(home.settings)
    door_setup.make_token("claude-ai")
    capsys.readouterr()
    records = files(library)
    assert records
    for _ in range(2):
        said = uninstall(monkeypatch, capsys)
        assert said[:2] == ["door: off", "funnel: off"] and said[2].startswith(f"library: kept at {library}, ")
        assert said[3:] == [
            "a reinstall reads it",
            f"command: kept, this unreel runs from {sys.prefix}, not a uv tool install",
        ]
        assert (files(*unreels), fakes.serve(), fakes.loaded()) == (records, None, {})
    assert home.unreel("show", id)["state"] == "done"
    assert uninstall(monkeypatch, capsys, "--with-library")[2] == f"library: deleted {library}"
    assert files(*unreels) == set()
    assert not (home.folder / ".local" / "share" / "unreel").exists()
    assert not (home.folder / ".config" / "unreel").exists()
    assert uninstall(monkeypatch, capsys)[2] == f"library: none at {library}"


@pytest.mark.parametrize("uv", ["exit 2", None])
def test_uninstall_of_a_uv_tool_install_fails_loudly_with_uv(home, fakes, tmp_path, monkeypatch, uv):
    tool = tmp_path / "uv tools" / "unreel"
    tool.mkdir(parents=True)
    (tool / "uv-receipt.toml").touch()
    monkeypatch.setattr(sys, "prefix", str(tool))
    called = tmp_path / "uv called"
    path = tmp_path / "path"
    path.mkdir()
    monkeypatch.setenv("PATH", f"{path}:{fakes.folder}:/usr/bin:/bin")
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "another tool folder"))
    monkeypatch.setattr(sys, "argv", ["unreel", "uninstall"])
    if uv is None:
        with pytest.raises(SystemExit, match="uninstall refused: uv is not on PATH"):
            cli.main()
        assert home.settings.models.exists()
        return
    said = f"open({str(called)!r}, 'w').write(f'{{sys.argv[1:]}} in {{os.environ[\"UV_TOOL_DIR\"]}}')"
    program(path / "uv", f"import os, sys\n{said}\nsys.exit(2)\n")
    with pytest.raises(SystemExit, match="failed with exit 2"):
        cli.main()
    assert called.read_text() == f"['tool', 'uninstall', 'unreel'] in {tool.parent}"


def test_a_shared_tools_folder_and_a_library_elsewhere_keep_all_unreel_did_not_make(home, monkeypatch, capsys):
    shared, library = home.folder / "shared", home.folder / "records"
    elsewhere = f'tools = "{shared}"\nlibrary = "{library}"\n'
    settings_module.DEFAULT_FILE.write_text(elsewhere)
    (shared / "photos").mkdir(parents=True)
    (shared / "photos" / "a.jpg").touch()
    (home.folder / "another disk").mkdir()
    (home.folder / "another disk" / "large-v3-turbo.bin").touch()
    (shared / "models").symlink_to(home.folder / "another disk")
    (library / "a record").mkdir(parents=True)
    older = home.settings.library / "an older record"
    older.mkdir(parents=True)
    said = uninstall(monkeypatch, capsys)
    assert said[3] == f"after a reinstall, `unreel settings set library '{library}'` reads it"
    assert files(shared) == {shared / "photos" / "a.jpg"}
    assert (library / "a record").exists() and older.exists()
    assert (home.folder / "another disk" / "large-v3-turbo.bin").exists()
    assert not os.path.lexists(shared / "models")
    settings_module.DEFAULT_FILE.parent.mkdir()
    settings_module.DEFAULT_FILE.write_text(elsewhere)
    uninstall(monkeypatch, capsys, "--with-library")
    assert (library.exists(), older.exists(), (shared / "photos" / "a.jpg").exists()) == (False, True, True)


def test_uninstall_leaves_its_line_in_the_library_it_kept_once_its_settings_are_gone(home, monkeypatch, capsys):
    library = home.folder / "records"
    settings_module.DEFAULT_FILE.write_text(f'library = "{library}"\n')
    uninstall(monkeypatch, capsys)
    [line] = read_jsonl(audit.log_file(settings_module.Settings(library=library)))
    assert (line["command"], line["outcome"]) == ("uninstall", "answered")
    assert not audit.log_file(settings_module.load()).exists()


def test_uninstall_refuses_under_unreel_settings_and_changes_nothing(home, monkeypatch, tmp_path):
    scratch = tmp_path / "scratch.toml"
    scratch.write_text(f'library = "{tmp_path / "scratch library"}"\n')
    monkeypatch.setenv("UNREEL_SETTINGS", str(scratch))
    monkeypatch.setattr(sys, "argv", ["unreel", "uninstall"])
    before = files(home.folder)
    with pytest.raises(SystemExit, match="uninstall refused: UNREEL_SETTINGS names"):
        cli.main()
    assert files(home.folder) == before


def test_uninstall_refuses_while_a_job_holds_the_machine_and_changes_nothing(home, fakes, monkeypatch):
    door_on(fakes)
    job = try_lock(machine.turn_file())
    assert job is not None
    before = files(home.folder)
    monkeypatch.setattr(sys, "argv", ["unreel", "uninstall", "--with-library"])
    with pytest.raises(SystemExit, match="uninstall refused: a job starting, setup or a repo tool holds the turn"):
        cli.main()
    os.close(job)
    assert files(home.folder) == before | {audit.log_file(home.settings)}
    assert fakes.serve() and fakes.loaded()


def test_a_failed_uninstall_gives_the_turn_back(home, fakes, monkeypatch, capsys):
    door_on(fakes)
    fakes.net({}, fakes.serve())
    monkeypatch.setattr(sys, "argv", ["unreel", "uninstall"])
    with pytest.raises(SystemExit, match="tailscale serve failed"):
        cli.main()
    assert home.settings.models.exists()
    turn = try_lock(machine.turn_file())
    assert turn is not None
    os.close(turn)
