import os
import shutil
import subprocess
import tarfile
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple

from . import funnel, machine
from . import settings as settings_module
from .model import models, pins
from .model.models import file_sha256
from .model.pins import Model, Role, Vision
from .settings import OCR_SOURCE, Settings
from .store import Failure

TOOLS_RELEASE = "https://github.com/BenEpstein/unreel/releases/download/tools-1"
OCR_BUILT_FROM = "e5aec5c917f3eef44084b0dc09ed879888d28fe3d4d127b617ee2c8749feb8d7"
NODE_BUILT_FROM = "e9359284e1c8f4a363e1fbf4c3c31254d9177f54ebe68b35b905075716608d13"
LLAMA_RELEASE = "https://github.com/ggml-org/llama.cpp/releases/download/b12662/llama-b12662-bin-macos-arm64.tar.gz"
# scripts/build_tools.py prints the hashes of the tools release.
WHISPER_CLI_SHA256 = "c921ecda7a728298262e404860bd2f161341b58dcecc7272fa7a6e0d24d0bf95"
WHISPER_LICENCE_SHA256 = "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d"
OCR_TOOL_SHA256 = "ef423a7372c90b9c4de729f543a68ce755b39727915b7193607bc03d37ec4d2f"
NODE_SHA256 = "4e1eb029d278e2dac8c58f0b2c982865f62c1e38479381ef33efca46f3d09305"
NODE_LICENCE_SHA256 = "8ce678ded51d4c1a25ea33ea43c120d2e5addba27b869faacdba0a74e9540742"
LLAMA_RELEASE_SHA256 = "766109a857b1f458c8c94908e0e7300a393c96aa927757a882a52db64b7dcd56"
FFMPEG_SHA256 = "02361b3969891622c0ace3f00099879caea988c956e2ad2a5761342967742899"
FFPROBE_SHA256 = "3e4f8e1b6e86bb3af6de0deb97a544dbd221e3d540928c2087161376e0e69eb3"
# Copied unchanged from the FFmpeg and dav1d sources scripts/build_tools.py pins.
FFMPEG_LICENCE_SHA256 = "246041b6ecf9bc32d718a62c57877c78b5eb397b6467e74ed7ae2626ab189c30"
DAV1D_LICENCE_SHA256 = "dd92c3c2247c5651606fc23a5e2d6a1ebc5ace9a3e49cbde0e12f05ad1cb1ee5"
DOWNLOAD_STALL_S = 60
STEP_LIMIT_S = 1800
GO_VERSION = "go1.27.4"
# From https://go.dev/dl/?mode=json, Go's own list of its releases and their sha256.
GO_SHA256 = "91a44a2b8a716600ad94a4f143e156116620db8828086a6e3602291be9bd0bb4"
GO_SIZE = 68_231_011


class Download(NamedTuple):
    file: Path
    url: str
    sha256: str
    size: int

    @property
    def name(self) -> str:
        return self.file.name


def _tools(settings: Settings) -> list[Download]:
    """docs/licences.md names ffmpeg's and ffprobe's source and licence, the LGPL."""
    ffmpeg = Download(settings.ffmpeg, _released(settings.ffmpeg), FFMPEG_SHA256, 8_585_448)
    ffprobe = Download(settings.ffprobe, _released(settings.ffprobe), FFPROBE_SHA256, 8_409_688)
    whisper = Download(settings.whisper_cli, _released(settings.whisper_cli), WHISPER_CLI_SHA256, 8_135_480)
    ocr = Download(settings.ocr_tool, _released(settings.ocr_tool), OCR_TOOL_SHA256, 112_904)
    return [ffmpeg, ffprobe, whisper, *([] if builds_ocr() else [ocr])]


def _llama(settings: Settings) -> list[Download]:
    if not models.uses_screen_model(settings):
        return []
    return [Download(_llama_archive(settings), LLAMA_RELEASE, LLAMA_RELEASE_SHA256, 16_647_860)]


def _node(settings: Settings) -> list[Download]:
    return [Download(funnel.program(settings), _released(funnel.program(settings)), NODE_SHA256, 27_716_354)]


def _licences(settings: Settings, node: list[Download]) -> list[Download]:
    """The licences and notices of the code built into each program the release ships, on the Mac beside it, as the
    LGPL and dav1d's BSD licence ask of ffmpeg's. The OCR tool is unreel's own code alone."""
    return [
        _licence(settings.ffmpeg_dir / "COPYING.LGPLv2.1", FFMPEG_LICENCE_SHA256, 26_517),
        _licence(settings.ffmpeg_dir / "COPYING.dav1d", DAV1D_LICENCE_SHA256, 1_317),
        _licence(_notices(settings.whisper_cli), WHISPER_LICENCE_SHA256, 1_078),
        *([_licence(_notices(funnel.program(settings)), NODE_LICENCE_SHA256, 124_059)] if node else []),
    ]


def _notices(program: Path) -> Path:
    return program.with_name(f"{program.name}.LICENSE")


def _licence(file: Path, sha256: str, size: int) -> Download:
    return Download(file, _released(file), sha256, size)


def _released(file: Path) -> str:
    return f"{TOOLS_RELEASE}/{file.name}"


def builds_ocr() -> bool:
    return settings_module.OCR_BUILD != OCR_BUILT_FROM


def builds_node() -> bool:
    return funnel.source_digest() != NODE_BUILT_FROM


def _llama_archive(settings: Settings) -> Path:
    return settings.llama_server.parent.with_suffix(".tar.gz")


class Choice(NamedTuple):
    role: Role
    value: str | None
    model: Model | Vision


def _models(settings: Settings, chosen: dict[Role, Model | Vision]) -> list[Model]:
    def of(role: Role) -> list[Model]:
        try:
            found = chosen[role] if role in chosen else models.model(settings, role)
        except Failure as failure:
            raise SystemExit(failure.detail) from None
        return [] if isinstance(found, str) else [found, *([found.mmproj] if found.mmproj else [])]

    english = [*of("speech"), pins.VAD.at(settings.models), *of("screen")]
    hebrew = [*of("hebrew_speech"), *of("hebrew_screen")] if settings.with_hebrew else []
    return list(dict.fromkeys([*english, *hebrew]))


def installs(settings: Settings) -> list[Path]:
    return [
        settings.ffmpeg,
        settings.ffprobe,
        settings.whisper_cli,
        settings.ocr_tool,
        *([settings.llama_server] if models.uses_screen_model(settings) else []),
        *(model.file for model in _models(settings, {})),
    ]


def folders(settings: Settings) -> list[Path]:
    return [
        settings.ffmpeg_dir,
        settings.llama_server.parent,
        _llama_archive(settings),
        settings.ocr_builds,
        settings.models,
        _go_folder(settings),
        # An older setup built the tools here, from git.
        settings.tools / "whisper.cpp",
        settings.tools / "llama.cpp",
    ]


def not_ready(settings: Settings) -> list[Path]:
    return [file for file in installs(settings) if not file.exists()]


def take_turn(command: str) -> int:
    return machine.take_turn(f"{command} refused", f"Run `{machine.command()} {command}` again when it has ended")


def setup(
    settings: Settings,
    turn: int | None = None,
    *,
    with_funnel: bool = False,
    with_hebrew: bool = False,
    chosen: tuple[Choice, ...] = (),
) -> list[dict[str, Any]]:
    lock = take_turn("setup") if turn is None else turn
    try:
        after = models.with_models(
            replace(settings, with_hebrew=settings.with_hebrew or with_hebrew),
            {c.role: c.value or pins.default(c.role) for c in chosen},
        )
        _install(after, {c.role: c.model for c in chosen}, with_funnel)
        if with_funnel:
            build_node(settings)
        saved = _commit(settings, after, chosen)
        print(f"ready. tools: {settings.tools}  library: {settings.library}  command: {machine.command()}")
        return saved
    finally:
        os.close(lock)


def _commit(settings: Settings, after: Settings, chosen: tuple[Choice, ...]) -> list[dict[str, Any]]:
    changed = {
        name: getattr(after, name)
        for name in ("with_hebrew", *(pins.setting(c.role) for c in chosen))
        if getattr(after, name) != getattr(settings, name)
    }
    saved = {name: value if value != getattr(Settings(), name) else None for name, value in changed.items()}
    pinned = models.manifest(settings)
    new_pins = [
        (c.value, c.model)
        for c in chosen
        if c.value and isinstance(c.model, Model) and pinned.get(c.value) != models.entry(settings, c.model)
    ]
    if not saved and not new_pins:
        return []
    with machine.admitting():
        if waiting := machine.alive_runs("waiting"):
            raise SystemExit(
                f"setup refused: job {waiting[0]['id']} waits its turn, and it read the settings when it came in. "
                f"Nothing was switched: run `{machine.command()} setup` again when no job runs or waits"
            )
        for value, model in new_pins:
            models.save_pins(settings, value, model)
        return settings_module.save(saved) if saved else []


def choose(settings: Settings, role: Role, value: str) -> Choice:
    if value in (pins.DEFAULT, pins.default(role)):
        return Choice(role, None, models.model(models.with_models(settings, {role: pins.default(role)}), role))
    if value == pins.VISION:
        raise SystemExit(f"{pins.flag(role)}: Apple Vision has no Hebrew, and reads no speech: it is for the screen")
    try:
        where = pins.address(value)
    except ValueError as error:
        raise SystemExit(f"{pins.flag(role)}: {error}") from None
    screen = role not in pins.SPEECH_ROLES
    if isinstance(where, Path):
        if not where.is_file():
            raise SystemExit(f"{pins.flag(role)}: no file {where}")
        size = where.stat().st_size
        models.refuse_too_big(settings, role, value, size)
        with where.open("rb") as f:
            models.refuse_unfit(role, f.read(models.HEADER_BYTES), value)
        mmproj = None
        if screen:
            beside = [str(file) for file in where.parent.iterdir()]
            found = Path(models.one_mmproj(beside, str(where), str(where.parent)))
            mmproj = pins.local(found, file_sha256(found), found.stat().st_size)
        chosen = pins.local(where, file_sha256(where), size, mmproj)
    elif (entry := models.manifest(settings).get(value)) is not None:
        try:
            chosen = models.pinned(settings, role, value, entry)
        except Failure as failure:
            raise SystemExit(f"{pins.flag(role)}: {failure.detail}") from None
        models.refuse_too_big(settings, role, value, chosen.size)
    else:
        try:
            pin = models.resolve(where, with_mmproj=screen)
            models.refuse_too_big(settings, role, value, pin.size)
            head = models.header_of(pin.url)
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{pins.flag(role)} {value}: Hugging Face answered {error.code} {error.reason}") from None
        models.refuse_unfit(role, head, value)
        chosen = pin.at(settings.models)
    files = [chosen, *([chosen.mmproj] if chosen.mmproj else [])]
    if todo := [model for model in files if not _is_here(model)]:
        _check_free_disk(settings, todo)
        for model in todo:
            _download(model)
    engine = (
        f"Surya, {models.SURYA_ARCHITECTURE}, {chosen.mmproj.name}" if chosen.mmproj else "whisper.cpp, multilingual"
    )
    print(f"{pins.setting(role)}: {chosen.name}, {engine}", flush=True)
    return Choice(role, value, chosen)


def _install(settings: Settings, chosen: dict[Role, Model | Vision], with_funnel: bool = False) -> None:
    node = _node(settings) if with_funnel and not builds_node() else []
    programs = _tools(settings) + node
    downloads: list[Model | Download] = [
        *programs,
        *_licences(settings, node),
        *_llama(settings),
        *_models(settings, chosen),
    ]
    todo = [download for download in downloads if not _is_here(download)]
    _check_free_disk(settings, todo)
    if builds_ocr() and not shutil.which("swiftc"):
        raise SystemExit(
            "missing on PATH: swiftc, for an ocr.swift that is not the release's. "
            "It comes with the Xcode command line tools"
        )
    settings.models.mkdir(parents=True, exist_ok=True)
    settings.library.mkdir(parents=True, exist_ok=True)
    surya = models.uses_screen_model(settings)
    if not settings.with_hebrew:
        skipped = [
            *([] if surya else [settings.llama_server.name]),
            "the Hebrew speech model",
            "the Hebrew screen model",
        ]
        print(f"skipped, Hebrew is off: {', '.join(skipped)}. `{machine.command()} setup --with-hebrew` adds them")
    if builds_ocr():
        _build_ocr(settings)
    for download in downloads:
        if download in todo:
            _download(download)
        else:
            print(f"{download.name}: already here")
        if download in programs:
            download.file.chmod(0o755)
    if not machine.in_checkout():
        _keep_only_own_ocr(settings)
    if node:
        funnel.stamp(settings).write_text(NODE_BUILT_FROM)
    if surya:
        _unpack_llama_server(settings)


def _check_free_disk(settings: Settings, todo: Sequence[Model | Download]) -> None:
    needed = sum(download.size for download in todo)
    parts = (_part(download.file) for download in todo)
    free = machine.free_disk(settings.models) + sum(part.stat().st_size for part in parts if part.exists())
    if needed > free:
        raise SystemExit(
            f"setup refused: it downloads {_size(needed)} into {settings.tools}, and that disk has "
            f"{_size(free)} free. Free {_size(needed - free)}, then run `{machine.command()} setup` again"
        )
    print(f"disk: {len(todo)} to download, {_size(needed)}, and {_size(free)} free")


def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB"


def _run(*cmd: str | Path, cwd: Path) -> str:
    return subprocess.run(
        ["nice", "-n", "10", *cmd], cwd=cwd, check=True, text=True, stdout=subprocess.PIPE, timeout=STEP_LIMIT_S
    ).stdout


def _unpack_llama_server(settings: Settings) -> None:
    """Every setup unpacks it again (16 MB, under a second), so no crash leaves another build in its place."""
    folder = settings.llama_server.parent
    part = folder.with_name(folder.name + ".part")
    if part.exists():
        shutil.rmtree(part)
    with tarfile.open(_llama_archive(settings)) as tar:
        tar.extractall(part, filter="data")
    [unpacked] = part.iterdir()
    if folder.exists():
        shutil.rmtree(folder)
    unpacked.rename(folder)
    part.rmdir()
    print(f"{folder.name}: unpacked {_llama_archive(settings).name}")


def _build_ocr(settings: Settings) -> None:
    tool = settings.ocr_tool
    if tool.exists():
        print(f"{tool.name}: already built from this ocr.swift")
    else:
        tool.parent.mkdir(parents=True, exist_ok=True)
        building = tool.with_name(f"{tool.name}.building")
        print(f"{tool.name}: building in {tool.parent}", flush=True)
        _run("swiftc", "-O", "-o", building, OCR_SOURCE, cwd=tool.parent)
        building.replace(tool)


def _keep_only_own_ocr(settings: Settings) -> None:
    for build in settings.ocr_builds.iterdir():
        if build == settings.ocr_tool.parent:
            continue
        if build.is_dir():
            shutil.rmtree(build)
        else:
            build.unlink()
        print(f"{settings.ocr_tool.name}: removed {build}: the installed unreel keeps only its own build")


def _is_here(model: Model | Download) -> bool:
    return model.file.exists() and file_sha256(model.file) == model.sha256


def _part(file: Path) -> Path:
    return file.with_name(file.name + ".part")


def _download(model: Model | Download) -> None:
    if model.url is None:
        raise SystemExit(
            f"{model.file} is gone or changed since setup pinned it: set it again with its role's flag, such as "
            f"`{machine.command()} setup --speech-model <model>`"
        )
    model.file.parent.mkdir(parents=True, exist_ok=True)
    part = _part(model.file)
    print(f"{model.file.name}: downloading {_size(model.size)} from {model.url}", flush=True)
    with urllib.request.urlopen(model.url, timeout=DOWNLOAD_STALL_S) as response, part.open("wb") as out:
        shutil.copyfileobj(response, out)
    if (got := file_sha256(part)) != model.sha256:
        raise SystemExit(f"{part}: sha256 is {got}, expected {model.sha256}")
    part.replace(model.file)


def _writable_then_again(remove: Callable[[str], object], path: str, _: BaseException) -> None:
    """Go without -modcacherw, as unreel's setup ran it before, leaves its module cache read only."""
    Path(path).parent.chmod(0o700)
    remove(path)


def remove_tree(folder: Path) -> None:
    shutil.rmtree(folder, onexc=_writable_then_again)


def _go_folder(settings: Settings) -> Path:
    return settings.tools / "go"


def _go(folder: Path) -> Path:
    return folder / "go" / "bin" / "go"


def _go_modules(folder: Path) -> Path:
    return folder / "path" / "pkg" / "mod"


def _go_environment(folder: Path, *, online: bool) -> dict[str, str]:
    """`go` reads its settings from the environment and from `go env -w`'s file: neither of the caller's reaches it."""
    return {
        "PATH": f"{_go(folder).parent}:/usr/bin:/bin",
        "HOME": str(folder),
        "GOROOT": str(_go(folder).parent.parent),
        "GOPATH": str(folder / "path"),
        "GOMODCACHE": str(_go_modules(folder)),
        "GOCACHE": str(folder / "cache"),
        "GOENV": "off",
        "GOWORK": "off",
        "GOTOOLCHAIN": "local",
        # -modcacherw: Go keeps its module cache read only, which nothing but Go itself can then remove.
        "GOFLAGS": "-mod=readonly -modcacherw",
        "GOPROXY": "https://proxy.golang.org" if online else "off",
        "GOSUMDB": "sum.golang.org",
        "GONOSUMDB": "",
        "GOPRIVATE": "",
        "GONOPROXY": "",
        "GOINSECURE": "",
        "CGO_ENABLED": "0",
    }


def _run_go(folder: Path, *args: str, online: bool) -> None:
    print(f"go {' '.join(args)}", flush=True)
    subprocess.run(
        ["nice", "-n", "10", str(_go(folder)), *args],
        cwd=funnel.SOURCE,
        env=_go_environment(folder, online=online),
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=STEP_LIMIT_S,
    )


def fetch_go(folder: Path) -> None:
    """Go itself, checked by its sha256, and the Funnel node's modules, checked by go.sum and sum.golang.org."""
    tarball = Download(
        folder / f"{GO_VERSION}.darwin-arm64.tar.gz",
        f"https://go.dev/dl/{GO_VERSION}.darwin-arm64.tar.gz",
        GO_SHA256,
        GO_SIZE,
    )
    # The tarball goes only once Go is unpacked, so one still here is an unpack cut short.
    if tarball.file.exists() or not _go(folder).exists():
        _download(tarball)
        subprocess.run(["tar", "-xzf", str(tarball.file), "-C", str(folder)], check=True)
        tarball.file.unlink()
    said = subprocess.run(
        [_go(folder), "version"],
        capture_output=True,
        text=True,
        check=True,
        env=_go_environment(folder, online=False),
    ).stdout
    if not said.startswith(f"go version {GO_VERSION} darwin/arm64"):
        raise SystemExit(f"{_go(folder)} is {said.strip()!r}, not {GO_VERSION}: delete {folder} and run again")
    _run_go(folder, "mod", "download", online=True)


def test_node(folder: Path) -> None:
    """The Funnel node's own tests, offline, with the Go and the modules `fetch_go` got into `folder`."""
    if not _go(folder).exists() or not _go_modules(folder).is_dir():
        raise SystemExit(
            f"no Go or no modules for the Funnel node in {folder}: "
            "`uv run --locked python hooks/go.py fetch` fetches them"
        )
    _run_go(folder, "test", "-count=1", f"-tags={funnel.tags()}", ".", online=False)


def go_build(folder: Path, built: Path) -> None:
    built.parent.mkdir(parents=True, exist_ok=True)
    _run_go(
        folder, "build", "-trimpath", "-buildvcs=false", f"-tags={funnel.tags()}", "-o", str(built), ".", online=False
    )


def build_node(settings: Settings) -> None:
    """Only for a Funnel node source that is not the release's. Go is 2 GB for a 26 MB node: it is fetched for a
    build and deleted after it, also after a failed one, and so is one an older setup left, even when the node is
    built."""
    folder = _go_folder(settings)
    try:
        if funnel.is_built(settings):
            print(f"{funnel.program(settings).name}: already built from this source")
            return
        fetch_go(folder)
        go_build(folder, funnel.program(settings))
        funnel.stamp(settings).write_text(funnel.source_digest())
    finally:
        if folder.exists():
            remove_tree(folder)
