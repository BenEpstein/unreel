import contextlib
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from unreel import cli, funnel, machine, setup
from unreel import settings as settings_module
from unreel.model import models, pins
from unreel.model.guard import MB
from unreel.model.models import file_sha256
from unreel.model.pins import Model, Pin
from unreel.settings import Settings
from unreel.setup import Download, _download
from unreel.store import is_locked, try_lock

BUILD_OCR = setup._build_ocr
TOOLS = setup._tools
LICENCES = setup._licences
SHA256_OF_MODEL_BYTES = "9cb7487000bc86ac36ce83c4acfabe8878552be99572a6770f65ab1d048a5c48"


@pytest.fixture
def upstream(tmp_path):
    file = tmp_path / "upstream" / "ggml-model.bin"
    file.parent.mkdir()
    file.write_bytes(b"model bytes")
    return file


@pytest.fixture
def installed(tmp_path):
    return tmp_path / "models" / "hebrew.bin"


def free_disk(monkeypatch, free):
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=free))


@pytest.fixture
def no_builds(monkeypatch):
    for step in ("_build_ocr", "_unpack_llama_server"):
        monkeypatch.setattr(setup, step, lambda *_: None)
    monkeypatch.setattr(setup, "_tools", lambda _: [])
    monkeypatch.setattr(setup, "_licences", lambda *_: [])


@pytest.fixture
def one_model(tmp_path, installed, upstream, monkeypatch, no_builds):
    model = Model(installed, upstream.as_uri(), SHA256_OF_MODEL_BYTES, 885_098, "ivrit-ai/repo/hebrew.bin@2130c78")
    monkeypatch.setattr(setup, "_tools", lambda _: [])
    monkeypatch.setattr(setup, "_models", lambda *_: [model])
    free_disk(monkeypatch, 10**12)
    return Settings(library=tmp_path / "library", tools=tmp_path)


def test_a_model_is_installed_under_unreels_name_and_a_second_run_downloads_nothing(
    one_model, installed, upstream, capsys
):
    setup._install(one_model, {})
    assert installed.read_bytes() == b"model bytes"
    upstream.unlink()
    setup._install(one_model, {})
    assert installed.read_bytes() == b"model bytes"
    said = capsys.readouterr().out.splitlines()
    assert [line for line in said if line.startswith(("disk:", "hebrew.bin", "ivrit-ai/"))] == [
        "disk: 1 to download, 0.9 MB, and 1000.0 GB free",
        f"hebrew.bin: downloading 0.9 MB from {upstream.as_uri()}",
        "disk: 0 to download, 0.0 MB, and 1000.0 GB free",
        "ivrit-ai/repo/hebrew.bin@2130c78: already here",
    ]


def test_a_download_with_the_wrong_bytes_is_refused_and_not_installed(one_model, installed, upstream):
    upstream.write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="sha256"):
        setup._install(one_model, {})
    assert not installed.exists()


def test_a_damaged_model_is_replaced(one_model, installed):
    installed.parent.mkdir()
    installed.write_bytes(b"cut short")
    setup._install(one_model, {})
    assert installed.read_bytes() == b"model bytes"


ADMITTED = """
import sys, time
from pathlib import Path
from unreel import machine
machine.FOLDER = Path(sys.argv[1])
with machine.admitting():
    print("admitting", flush=True)
    time.sleep(0.5)
    waits = machine.announce("waiting", Path(sys.argv[2]), id="abc")
    waits.__enter__()
time.sleep(60)
"""


def test_setup_leaves_the_turn_to_a_save_still_being_admitted(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "_install", lambda *_: pytest.fail("setup installed ahead of a save"))
    cmd = [sys.executable, "-c", ADMITTED, str(machine.FOLDER), str(tmp_path / "library")]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as admitted:
        try:
            assert admitted.stdout is not None and admitted.stdout.readline() == "admitting\n"
            with pytest.raises(SystemExit, match="setup refused: job abc waits its turn"):
                setup.setup(Settings(library=tmp_path / "library", tools=tmp_path / "tools"))
        finally:
            admitted.kill()


def test_setup_refuses_while_a_job_holds_the_machine_and_builds_nothing(tmp_path):
    tools = tmp_path / "tools"
    job = try_lock(machine.turn_file())
    assert job is not None
    with pytest.raises(SystemExit, match="a job starting, setup or a repo tool holds the turn"):
        setup.setup(Settings(library=tmp_path / "library", tools=tools))
    os.close(job)
    assert not tools.exists()


def test_setup_holds_the_turn_while_it_installs(tmp_path, monkeypatch):
    held = []
    monkeypatch.setattr(setup, "_install", lambda *_: held.append(is_locked(machine.turn_file())))
    setup.setup(Settings(library=tmp_path / "library", tools=tmp_path / "tools"))
    assert held == [True]
    assert not is_locked(machine.turn_file())


def test_a_download_that_stalls_fails_instead_of_holding_the_machine(installed, monkeypatch):
    monkeypatch.setattr(setup, "DOWNLOAD_STALL_S", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        with pytest.raises(TimeoutError):
            _download(Download(installed, f"http://127.0.0.1:{port}/model.bin", SHA256_OF_MODEL_BYTES, 11))


def test_a_build_step_that_hangs_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "STEP_LIMIT_S", 0.2)
    with pytest.raises(subprocess.TimeoutExpired):
        setup._run("sleep", "30", cwd=tmp_path)


def test_setup_names_a_missing_tool_and_installs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_module, "OCR_BUILD", "another")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    tools = tmp_path / "tools"
    with pytest.raises(SystemExit, match="missing on PATH: swiftc"):
        setup.setup(Settings(library=tmp_path / "library", tools=tools))
    assert not tools.exists()


@pytest.fixture
def swiftc(tmp_path, monkeypatch):
    source = tmp_path / "ocr.swift"
    builds = []

    def source_is(text):
        source.write_text(text)
        monkeypatch.setattr(setup, "OCR_SOURCE", source)
        monkeypatch.setattr(settings_module, "OCR_BUILD", sha(text))

    def run(*cmd, cwd):
        out = Path(cmd[cmd.index("-o") + 1])
        out.write_text(Path(cmd[-1]).read_text())
        builds.append(out.read_text())
        return ""

    source_is("first")
    monkeypatch.setattr(setup, "_run", run)
    return SimpleNamespace(source_is=source_is, builds=builds)


def built(tools):
    return {str(tool.relative_to(tools)): tool.read_text() for tool in tools.rglob("*") if tool.is_file()}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_the_ocr_tool_is_built_once_per_source_beside_the_others(tmp_path, swiftc):
    settings = Settings(tools=tmp_path / "tools")
    setup._build_ocr(settings)
    setup._build_ocr(settings)
    swiftc.source_is("changed")
    setup._build_ocr(settings)
    assert swiftc.builds == ["first", "changed"]
    assert built(settings.tools) == {
        f"ocr/{sha('first')}/unreel-ocr": "first",
        f"ocr/{sha('changed')}/unreel-ocr": "changed",
    }


@pytest.mark.parametrize("in_checkout", [True, False])
def test_a_checkouts_setup_keeps_every_ocr_tool_and_the_installed_ones_only_its_own(
    tmp_path, swiftc, install_steps, monkeypatch, in_checkout
):
    monkeypatch.setattr(setup, "_build_ocr", BUILD_OCR)
    code = tmp_path / "code"
    (code / (".git" if in_checkout else "lib")).mkdir(parents=True)
    monkeypatch.setattr(machine, "_CHECKOUT", code)
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    setup._install(settings, {})
    old_layout = settings.tools / "ocr" / "unreel-ocr"
    old_layout.write_text("old")
    old_layout.with_suffix(".sha256").write_text(sha("old"))
    swiftc.source_is("main")
    setup._install(settings, {})
    mains = {f"ocr/{sha('main')}/unreel-ocr": "main"}
    others = {f"ocr/{sha('first')}/unreel-ocr": "first", "ocr/unreel-ocr": "old", "ocr/unreel-ocr.sha256": sha("old")}
    ocr_tools = {name: text for name, text in built(settings.tools).items() if name.startswith("ocr/")}
    assert ocr_tools == (mains | others if in_checkout else mains)


@pytest.fixture
def install_steps(monkeypatch, no_builds):
    fetched = []
    monkeypatch.setattr(setup, "_check_free_disk", lambda *_: None)
    monkeypatch.setattr(setup, "_tools", TOOLS)
    monkeypatch.setattr(setup, "_licences", LICENCES)
    monkeypatch.setattr(setup, "_unpack_llama_server", lambda _: fetched.append("unpacked llama-server"))
    monkeypatch.setattr(setup, "_build_ocr", lambda _: fetched.append("built unreel-ocr"))

    def download(model):
        fetched.append(model.file.name)
        model.file.parent.mkdir(parents=True, exist_ok=True)
        model.file.touch()

    monkeypatch.setattr(setup, "_download", download)
    return fetched


def test_setup_without_hebrew_fetches_only_what_english_needs(tmp_path, install_steps, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    setup._install(settings, {})
    assert install_steps == [
        "ffmpeg",
        "ffprobe",
        "whisper-cli",
        "unreel-ocr",
        "COPYING.LGPLv2.1",
        "COPYING.dav1d",
        "whisper-cli.LICENSE",
        "ggml-large-v3-turbo.bin",
        "ggml-silero-v5.1.2.bin",
    ]
    assert (
        "skipped, Hebrew is off: llama-server, the Hebrew speech model, the Hebrew screen model. "
        f"`{machine.command()} setup --with-hebrew` adds them"
    ) in capsys.readouterr().out
    assert [str(path.relative_to(settings.tools)) for path in setup.installs(settings)] == [
        "bin/ffmpeg",
        "bin/ffprobe",
        "bin/whisper-cli",
        f"ocr/{settings_module.OCR_BUILD}/unreel-ocr",
        "models/hf/ggerganov/whisper.cpp/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3-turbo.bin",
        "models/hf/ggml-org/whisper-vad/9ffd54a1e1ee413ddf265af9913beaf518d1639b/ggml-silero-v5.1.2.bin",
    ]


@pytest.mark.parametrize("screen_model", ["apple-vision", pins.SURYA.address], ids=["vision", "the_same_surya"])
def test_setup_with_hebrew_fetches_the_hebrew_speech_model_and_the_hebrew_ocr(
    tmp_path, install_steps, capsys, screen_model
):
    settings = Settings(
        library=tmp_path / "library", tools=tmp_path / "tools", with_hebrew=True, screen_model=screen_model
    )
    if screen_model != pins.VISION:
        models.save_pins(settings, screen_model, pins.SURYA.at(settings.models))
    setup._install(settings, {})
    assert "skipped" not in capsys.readouterr().out
    tools, fetched, unpacked = install_steps[:8], install_steps[8:-1], install_steps[-1]
    assert (tools, sorted(fetched), unpacked) == (
        [
            "ffmpeg",
            "ffprobe",
            "whisper-cli",
            "unreel-ocr",
            "COPYING.LGPLv2.1",
            "COPYING.dav1d",
            "whisper-cli.LICENSE",
            "llama-server.tar.gz",
        ],
        [
            "ggml-large-v3-turbo.bin",
            "ggml-model.bin",
            "ggml-silero-v5.1.2.bin",
            "surya-2.5-mmproj.gguf",
            "surya-2.5.gguf",
        ],
        "unpacked llama-server",
    )
    assert sorted(str(path.relative_to(settings.tools)) for path in setup.installs(settings)[4:]) == [
        "llama-server/llama-server",
        "models/hf/datalab-to/surya-ocr-2.5-gguf/eb78671ae9af9bdddfac2e25507c55337b6098e2/surya-2.5-mmproj.gguf",
        "models/hf/datalab-to/surya-ocr-2.5-gguf/eb78671ae9af9bdddfac2e25507c55337b6098e2/surya-2.5.gguf",
        "models/hf/ggerganov/whisper.cpp/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3-turbo.bin",
        "models/hf/ggml-org/whisper-vad/9ffd54a1e1ee413ddf265af9913beaf518d1639b/ggml-silero-v5.1.2.bin",
        "models/hf/ivrit-ai/whisper-large-v3-turbo-ggml/2130c78e4a9cb4914cc4df91a1c3031407789705/ggml-model.bin",
    ]


@pytest.fixture
def installs_nothing(monkeypatch):
    installed = []
    monkeypatch.setattr(setup, "_install", lambda settings, chosen, with_funnel: installed.append((settings, chosen)))
    monkeypatch.setattr(cli, "recheck", lambda settings: {})
    return installed


def test_setup_with_hebrew_sets_up_hebrew_then_saves_it_in_the_settings(tmp_path, run_cli, installs_nothing, capsys):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    assert run_cli(settings, "setup", "--with-hebrew") == 0
    assert [given.with_hebrew for given, _ in installs_nothing] == [True]
    file = tmp_path / "settings.toml"
    assert file.read_text() == f'library = "{settings.library}"\ntools = "{settings.tools}"\nwith_hebrew = true\n'
    saved = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"set"')]
    assert saved == [{"set": "with_hebrew", "old": False, "new": True, "file": str(file)}]


def test_a_setup_with_hebrew_that_fails_saves_nothing(tmp_path, run_cli, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")

    def refused(*_):
        raise SystemExit("the download failed")

    monkeypatch.setattr(setup, "_install", refused)
    with pytest.raises(SystemExit, match="the download failed"):
        run_cli(settings, "setup", "--with-hebrew")
    assert "with_hebrew" not in tomllib.loads((tmp_path / "settings.toml").read_text())


def test_a_switch_is_refused_and_saves_nothing_when_a_job_came_in_while_setup_installed(tmp_path, run_cli, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    with contextlib.ExitStack() as waiting:
        came_in = machine.announce("waiting", settings.library, id="abc")
        monkeypatch.setattr(setup, "_install", lambda *_: waiting.enter_context(came_in))
        with pytest.raises(SystemExit, match="setup refused: job abc waits its turn, and it read the settings"):
            run_cli(settings, "setup", "--with-hebrew")
    assert "with_hebrew" not in tomllib.loads((tmp_path / "settings.toml").read_text())


def test_setup_without_the_flag_keeps_hebrew_as_the_settings_say(tmp_path, run_cli, installs_nothing):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    run_cli(settings, "setup")
    assert [given.with_hebrew for given, _ in installs_nothing] == [False]
    assert "with_hebrew" not in tomllib.loads((tmp_path / "settings.toml").read_text())


def whisper_model(file, vocabulary, size=8):
    """A ggml file's header as whisper.cpp reads it: the magic, then the vocabulary size, both little endian."""
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("wb") as out:
        out.write(b"lmgg" + vocabulary.to_bytes(4, "little"))
        out.truncate(size)
    return file


def test_a_local_model_is_pinned_switched_to_set_again_for_nothing_pinned_again_once_changed_and_switched_back(
    tmp_path, run_cli, installs_nothing, capsys
):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    model = whisper_model(tmp_path / "mine" / "ggml-small.bin", 51865)
    sha256 = hashlib.sha256(model.read_bytes()).hexdigest()
    mine = Model(model, None, sha256, 8, f"ggml-small.bin@{sha256[:8]}")
    run_cli(settings, "setup", "--speech-model", str(model))
    file = tmp_path / "settings.toml"
    assert tomllib.loads(file.read_text())["speech_model"] == str(model)
    pinned = settings_module.load()
    assert models.manifest(pinned) == {str(model): {"revision": None, "sha256": sha256, "size": 8}}
    assert models.model(pinned, "speech") == mine
    capsys.readouterr()
    cli.main()
    assert '"set"' not in capsys.readouterr().out
    whisper_model(model, 51866)
    changed = hashlib.sha256(model.read_bytes()).hexdigest()
    cli.main()
    assert models.manifest(pinned)[str(model)]["sha256"] == changed
    sys.argv[2:] = ["--speech-model", "default"]
    cli.main()
    assert "speech_model" not in tomllib.loads(file.read_text())
    assert [chosen for _, chosen in installs_nothing] == [
        {"speech": mine},
        {"speech": mine},
        {"speech": Model(model, None, changed, 8, f"ggml-small.bin@{changed[:8]}")},
        {"speech": pins.DEFAULTS["speech"].at(settings.models)},
    ]


@pytest.mark.parametrize(
    "role, path, mmproj, other, set_up_as",
    [
        ("speech", "ggml-small.bin", None, "screen", "speech"),
        ("hebrew_screen", "ocr.gguf", "ocr-mmproj.gguf", "speech", "screen"),
    ],
)
def test_switching_back_to_a_hugging_face_model_set_up_before_neither_looks_it_up_nor_downloads_it(
    tmp_path, monkeypatch, role, path, mmproj, other, set_up_as
):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    value = f"someone/models/{path}"
    at = settings.models / "hf" / "someone" / "models" / ("a" * 40)
    file = whisper_model(at / path, 51865)
    beside = None
    if mmproj:
        projector = gguf_model(at / mmproj, "clip")
        sha = hashlib.sha256(projector.read_bytes()).hexdigest()
        beside = Pin("someone", "models", mmproj, "a" * 40, sha, projector.stat().st_size)
    sha256 = hashlib.sha256(file.read_bytes()).hexdigest()
    before = Pin("someone", "models", path, "a" * 40, sha256, 8, beside).at(settings.models)
    models.save_pins(settings, value, before)
    monkeypatch.setattr(models, "resolve", lambda *_, **__: pytest.fail("looked up again"))
    monkeypatch.setattr(setup, "_download", lambda model: pytest.fail("downloaded again"))
    assert setup.choose(settings, role, value).model == before
    with pytest.raises(SystemExit, match=f"is set up as a {set_up_as} model"):
        setup.choose(settings, other, value)


@pytest.mark.parametrize(
    "flag, vocabulary, magic, size, refused",
    [
        ("--speech-model", 51864, b"lmgg", 8, "is English only, a vocabulary of 51864"),
        ("--speech-model", 51866, b"GGUF", 8, "is a GGUF file, and the speech role needs a whisper.cpp ggml model"),
        ("--speech-model", 51866, b"PK\x03\x04", 8, "is not a whisper.cpp ggml model"),
        ("--speech-model", 51866, b"lmgg", 3001 * MB, "bigger than memory_limit_mb, 3000 MB"),
    ],
)
def test_setup_refuses_a_model_its_role_cannot_use_and_saves_nothing(
    tmp_path, run_cli, installs_nothing, flag, vocabulary, magic, size, refused
):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    model = whisper_model(tmp_path / "mine.bin", vocabulary, size)
    with model.open("r+b") as file:
        file.write(magic)
    with pytest.raises(SystemExit, match=refused):
        run_cli(settings, "setup", "--with-hebrew", flag, str(model))
    assert installs_nothing == []
    assert not models.manifest_file(settings).exists()


def gguf_model(file, architecture, size=None):
    file.parent.mkdir(parents=True, exist_ok=True)
    key, value = b"general.architecture", architecture.encode()
    head = b"GGUF" + (3).to_bytes(4, "little") + (0).to_bytes(8, "little") + (1).to_bytes(8, "little")
    head += len(key).to_bytes(8, "little") + key + (8).to_bytes(4, "little") + len(value).to_bytes(8, "little") + value
    with file.open("wb") as out:
        out.write(head)
        out.truncate(size or len(head))
    return file


@pytest.mark.parametrize(
    "flag, value, architecture, mmprojs, size, refused",
    [
        ("--screen-model", None, "clip", 1, None, "is a GGUF model of architecture clip, and the screen role needs"),
        ("--screen-model", None, "qwen35", 0, None, "holds 0 mmproj files beside"),
        ("--screen-model", None, "qwen35", 2, None, "holds 2 mmproj files beside"),
        ("--screen-model", None, "qwen35", 1, 3501 * MB, "bigger than screen_model_memory_limit_mb, 3500 MB"),
        ("--hebrew-screen-model", "apple-vision", "qwen35", 1, None, "Apple Vision has no Hebrew"),
    ],
)
def test_setup_refuses_a_screen_model_its_role_cannot_use_and_saves_nothing(
    tmp_path, run_cli, installs_nothing, flag, value, architecture, mmprojs, size, refused
):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    model = gguf_model(tmp_path / "mine" / "ocr.gguf", architecture, size)
    for n in range(mmprojs):
        gguf_model(tmp_path / "mine" / f"ocr-mmproj-{n}.gguf", "clip")
    with pytest.raises(SystemExit, match=refused):
        run_cli(settings, "setup", "--with-hebrew", flag, value or str(model))
    assert installs_nothing == []
    assert not models.manifest_file(settings).exists()


def test_a_local_screen_model_is_pinned_with_its_one_mmproj_and_with_hebrew_off_fetches_llama_server(
    tmp_path, run_cli, install_steps, monkeypatch
):
    monkeypatch.setattr(cli, "recheck", lambda settings: {})
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    model = gguf_model(tmp_path / "mine" / "ocr.gguf", "qwen35")
    mmproj = gguf_model(tmp_path / "mine" / "ocr-mmproj.gguf", "clip")
    run_cli(settings, "setup", "--screen-model", str(model))
    pinned = settings_module.load()
    sha = {file: hashlib.sha256(file.read_bytes()).hexdigest() for file in (model, mmproj)}
    assert pinned.screen_model == str(model)
    size = {file: file.stat().st_size for file in (model, mmproj)}
    assert models.manifest(pinned)[str(model)]["mmproj"] == {
        "path": str(mmproj),
        "sha256": sha[mmproj],
        "size": size[mmproj],
    }
    assert models.model(pinned, "screen") == pins.local(
        model, sha[model], size[model], pins.local(mmproj, sha[mmproj], size[mmproj])
    )
    assert install_steps == [
        "ffmpeg",
        "ffprobe",
        "whisper-cli",
        "unreel-ocr",
        "COPYING.LGPLv2.1",
        "COPYING.dav1d",
        "whisper-cli.LICENSE",
        "llama-server.tar.gz",
        "ggml-large-v3-turbo.bin",
        "ggml-silero-v5.1.2.bin",
        "unpacked llama-server",
    ]
    assert {pinned.llama_server, model, mmproj} <= set(setup.installs(pinned))


# The sizes setup pins: the models, ffmpeg, ffprobe, whisper-cli and unreel-ocr, and with Hebrew llama-server's archive.
@pytest.mark.parametrize("with_hebrew, downloads", [(False, "1.7 GB"), (True, "4.7 GB")])
def test_setup_refuses_with_the_numbers_when_the_disk_cannot_hold_what_it_downloads(
    tmp_path, monkeypatch, with_hebrew, downloads
):
    free_disk(monkeypatch, 500_000_000)
    tools = tmp_path / "tools"
    settings = Settings(library=tmp_path / "library", tools=tools, with_hebrew=with_hebrew)
    with pytest.raises(SystemExit) as refused:
        setup._install(settings, {})
    assert str(refused.value).startswith(
        f"setup refused: it downloads {downloads} into {settings.tools}, and that disk has 500.0 MB free. Free "
    )
    assert not tools.exists()


@pytest.fixture
def one_here_one_not(tmp_path, installed, upstream, monkeypatch, no_builds):
    installed.parent.mkdir()
    installed.write_bytes(b"model bytes")
    missing = Model(tmp_path / "models" / "other.bin", "", "0" * 64, 2_000_000_000, "other")
    wanted = [Model(installed, upstream.as_uri(), SHA256_OF_MODEL_BYTES, 11, "hebrew"), missing]
    monkeypatch.setattr(setup, "_tools", lambda _: [])
    monkeypatch.setattr(setup, "_models", lambda *_: wanted)
    downloaded = []
    monkeypatch.setattr(setup, "_download", lambda model: downloaded.append(model.file.name))
    return Settings(library=tmp_path / "library", tools=tmp_path), downloaded


def test_the_disk_check_counts_only_what_is_not_already_here(one_here_one_not, monkeypatch, capsys):
    settings, downloaded = one_here_one_not
    free_disk(monkeypatch, 1_500_000_000)
    with pytest.raises(SystemExit, match=r"downloads 2\.0 GB .* has 1\.5 GB free\. Free 500\.0 MB, then run `"):
        setup._install(settings, {})
    assert downloaded == []
    free_disk(monkeypatch, 3_000_000_000)
    setup._install(settings, {})
    assert downloaded == ["other.bin"]
    assert "disk: 1 to download, 2.0 GB, and 3.0 GB free\n" in capsys.readouterr().out


def test_a_part_left_by_a_download_that_died_counts_as_free(one_here_one_not, monkeypatch):
    settings, downloaded = one_here_one_not
    with (settings.models / "other.bin.part").open("wb") as part:
        part.truncate(1_000_000_000)
    free_disk(monkeypatch, 1_500_000_000)
    setup._install(settings, {})
    assert downloaded == ["other.bin"]


RELEASE = (
    "ffmpeg",
    "ffprobe",
    "whisper-cli",
    "unreel-ocr",
    "unreel-funnel",
    "COPYING.LGPLv2.1",
    "COPYING.dav1d",
    "whisper-cli.LICENSE",
    "unreel-funnel.LICENSE",
)


@pytest.fixture
def release(tmp_path, monkeypatch, no_builds):
    folder = tmp_path / "tools-1"
    folder.mkdir()
    for name in RELEASE:
        (folder / name).write_text(f"{name} build\n")
    pins = {name: file_sha256(folder / name) for name in RELEASE}

    def released(file):
        return Download(file, (folder / file.name).as_uri(), pins[file.name], 1)

    def tools(settings):
        return [released(tool) for tool in (settings.ffmpeg, settings.ffprobe, settings.whisper_cli, settings.ocr_tool)]

    monkeypatch.setattr(setup, "_tools", tools)
    monkeypatch.setattr(setup, "_node", lambda settings: [released(funnel.program(settings))])
    monkeypatch.setattr(setup, "_licences", LICENCES)
    monkeypatch.setattr(setup, "_licence", lambda file, *_: released(file))
    monkeypatch.setattr(setup, "_models", lambda *_: [])
    free_disk(monkeypatch, 10**12)
    return folder


def test_a_fresh_setup_installs_the_pinned_tools_as_programs_and_a_second_downloads_nothing(tmp_path, release):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    setup._install(settings, {})
    for tool in (settings.ffmpeg, settings.ffprobe, settings.whisper_cli, settings.ocr_tool):
        assert (tool.read_text(), tool.stat().st_mode & 0o777) == (f"{tool.name} build\n", 0o755)
    for notice in ("COPYING.LGPLv2.1", "COPYING.dav1d", "whisper-cli.LICENSE"):
        assert (settings.ffmpeg_dir / notice).read_text() == f"{notice} build\n"
    assert not funnel.program(settings).exists()
    shutil.rmtree(release)
    setup._install(settings, {})
    assert settings.whisper_cli.read_text() == "whisper-cli build\n"


def test_the_pinned_ffmpeg_replaces_the_link_an_older_setup_made_as_a_program_file(tmp_path, release):
    homebrews = tmp_path / "homebrew" / "ffmpeg"
    homebrews.parent.mkdir()
    homebrews.write_text("homebrew ffmpeg\n")
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    settings.ffmpeg.parent.mkdir(parents=True)
    settings.ffmpeg.symlink_to(homebrews)
    setup._install(settings, {})
    assert not settings.ffmpeg.is_symlink()
    assert (settings.ffmpeg.read_text(), settings.ffmpeg.stat().st_mode & 0o777) == ("ffmpeg build\n", 0o755)
    assert homebrews.read_text() == "homebrew ffmpeg\n"


def test_a_program_downloaded_runs_even_when_a_later_download_fails(tmp_path, release, monkeypatch):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    model = Download(settings.models / "a.bin", (release / "whisper-cli").as_uri(), "0" * 64, 1)
    monkeypatch.setattr(setup, "_models", lambda *_: [model])
    with pytest.raises(SystemExit, match="sha256 is"):
        setup._install(settings, {})
    assert settings.whisper_cli.stat().st_mode & 0o777 == 0o755


def test_setup_with_the_funnel_downloads_the_release_node_and_its_notices_and_never_fetches_go(tmp_path, release):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    setup.setup(settings, with_funnel=True)
    node = funnel.program(settings)
    assert (node.read_text(), node.stat().st_mode & 0o777) == ("unreel-funnel build\n", 0o755)
    assert (settings.ffmpeg_dir / "unreel-funnel.LICENSE").read_text() == "unreel-funnel.LICENSE build\n"
    assert funnel.is_built(settings)
    assert not (settings.tools / "go").exists()


@pytest.mark.parametrize(("source", "downloaded"), [(setup.NODE_BUILT_FROM, True), ("another", False)])
def test_the_release_node_is_downloaded_only_for_the_source_it_was_built_from(
    tmp_path, release, monkeypatch, source, downloaded
):
    monkeypatch.setattr(funnel, "source_digest", lambda: source)
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    setup._install(settings, {}, with_funnel=True)
    assert funnel.program(settings).exists() == downloaded


@pytest.mark.parametrize(("ocr_build", "downloaded"), [(setup.OCR_BUILT_FROM, True), ("another", False)])
def test_the_release_ocr_tool_is_downloaded_only_for_the_ocr_swift_it_was_built_from(
    tmp_path, monkeypatch, ocr_build, downloaded
):
    monkeypatch.setattr(settings_module, "OCR_BUILD", ocr_build)
    names = [download.file.name for download in setup._tools(Settings(tools=tmp_path / "tools"))]
    assert names == ["ffmpeg", "ffprobe", "whisper-cli", *(["unreel-ocr"] if downloaded else [])]


def upstream_llama(tmp_path, monkeypatch, said):
    built = tmp_path / "built" / said
    shutil.rmtree(built.parent, ignore_errors=True)
    built.mkdir(parents=True)
    (built / "llama-server").write_text(said)
    (built / "libllama.1.0.0.dylib").write_text(said)
    (built / "libllama.1.dylib").symlink_to("libllama.1.0.0.dylib")
    settings = Settings(tools=tmp_path / "tools", with_hebrew=True)
    archive = setup._llama(settings)[0].file
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(built, arcname=said)
    return settings


def test_llama_server_runs_from_upstreams_folder_and_a_new_release_replaces_the_old_one_and_a_dead_unpack(
    tmp_path, monkeypatch
):
    setup._unpack_llama_server(upstream_llama(tmp_path, monkeypatch, "llama-b1"))
    settings = upstream_llama(tmp_path, monkeypatch, "llama-b2")
    (settings.tools / "llama-server.part" / "llama-b0").mkdir(parents=True)
    setup._unpack_llama_server(settings)
    assert settings.llama_server.read_text() == "llama-b2"
    assert (settings.llama_server.parent / "libllama.1.dylib").read_text() == "llama-b2"
    assert sorted(path.name for path in settings.tools.iterdir()) == ["llama-server", "llama-server.tar.gz"]


def test_the_release_node_was_built_from_this_funnel_source():
    assert funnel.source_digest() == setup.NODE_BUILT_FROM, (
        "the Funnel node's source changed: tag a tools release at this commit, and pin its unreel-funnel, its "
        "notices and NODE_BUILT_FROM in setup.py"
    )


def test_the_release_ocr_tool_was_built_from_this_ocr_swift():
    assert file_sha256(settings_module.OCR_SOURCE) == setup.OCR_BUILT_FROM, (
        "ocr.swift changed: tag a tools release at this commit, and pin its unreel-ocr and OCR_BUILT_FROM in setup.py"
    )


def test_an_installed_setup_on_a_fresh_mac_keeps_the_ocr_tool_it_downloads(tmp_path, install_steps, monkeypatch):
    (tmp_path / "code" / "lib").mkdir(parents=True)
    monkeypatch.setattr(machine, "_CHECKOUT", tmp_path / "code")
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools")
    setup._install(settings, {})
    assert "unreel-ocr" in install_steps
    assert settings.ocr_tool.exists()
