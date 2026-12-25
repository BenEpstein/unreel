"""Builds whisper-cli, unreel-ocr, unreel-funnel, ffmpeg and ffprobe as files that run on any Apple silicon Mac from
macOS 13.3, and proves it.

uv run --locked python scripts/build_tools.py <folder> [whisper-cli] [unreel-ocr] [unreel-funnel] [ffmpeg]

With no tool named it builds all four. ffmpeg brings ffprobe, both with dav1d inside to decode AV1.

Each program links only system libraries, targets the M1's chip level, and is ad hoc signed by the linker. Beside
whisper-cli and unreel-funnel goes a `.LICENSE` file with the notices of the code built into it, and beside ffmpeg
what the LGPL asks the release to hold: both sources' tarballs and their licences (docs/licences.md). It prints each
file's SHA-256 and size, the pins `setup` installs by. llama-server is upstream's own build, not built here.
"""

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

from unreel import funnel, setup
from unreel.model.models import file_sha256
from unreel.model.screen import IMAGE_KINDS
from unreel.model.words import KINDS
from unreel.settings import OCR_SOURCE

REPO = Path(__file__).resolve().parent.parent
LICENCE_FILE = re.compile(r"(?i)^(licen[cs]e|copying|notice|patents)(\.\w+)?$")

WHISPER_REPO = "https://github.com/ggml-org/whisper.cpp.git"
WHISPER_COMMIT = "5eaee0cc9024eb9e9a99469199920c8b7f5cb9ec"
OLDEST_MACOS = "13.3"
CHIP = "apple-m1"
SYSTEM_LIBRARIES = ("/usr/lib/", "/System/Library/")
NOT_ON_M1 = frozenset(
    {
        "smmla",
        "ummla",
        "usmmla",
        "usdot",
        "sudot",
        "bfdot",
        "bfmmla",
        "bfmlal",
        "bfmlalb",
        "bfmlalt",
        "bfcvt",
        "bfcvtn",
        "bfcvtn2",
        "smstart",
        "smstop",
    }
)
LITERAL_LOAD = re.compile(r"\tldr\t([wxsdq])\d+, 0x([0-9a-f]+)$")
LITERAL_BYTES = {"w": 4, "s": 4, "x": 8, "d": 8, "q": 16}
SVE_REGISTER = re.compile(r"\b(z\d{1,2}\.[bhsdq]|za\d*[hv]?)\b")
WHISPER_FLAGS = [
    "-DCMAKE_BUILD_TYPE=Release",
    "-DBUILD_SHARED_LIBS=OFF",
    f"-DCMAKE_OSX_DEPLOYMENT_TARGET={OLDEST_MACOS}",
    "-DGGML_NATIVE=OFF",
    # ggml links OpenMP when the builder's Mac has Homebrew's libomp, which a user's Mac lacks.
    "-DGGML_OPENMP=OFF",
    f"-DCMAKE_C_FLAGS=-mcpu={CHIP}",
    f"-DCMAKE_CXX_FLAGS=-mcpu={CHIP}",
    "-DGGML_METAL=ON",
    "-DGGML_METAL_EMBED_LIBRARY=ON",
    "-DWHISPER_BUILD_TESTS=OFF",
]
DAV1D_SOURCE = "https://downloads.videolan.org/pub/videolan/dav1d/1.5.5/dav1d-1.5.5.tar.xz"
DAV1D_SOURCE_SHA256 = "ca96b1d0ba3f01f55de7231d775892b64994ba061aaeeaaa4f662a390b3abf9e"
DAV1D_FLAGS = [
    "--default-library=static",
    "-Denable_tools=false",
    "-Denable_tests=false",
    f"-Dc_args=-mmacosx-version-min={OLDEST_MACOS}",
]
# dav1d has no switch for the i8mm and SVE code it picks at run time, which the M1 lacks, and the portability check
# reads every instruction, so its config.h turns them off.
NOT_ON_M1_IN_DAV1D = re.compile(r"^#define HAVE_(I8MM|SVE|SVE2) 1$", re.MULTILINE)
FFMPEG_SOURCE = "https://ffmpeg.org/releases/ffmpeg-9.0.3.tar.xz"
FFMPEG_SOURCE_SHA256 = "ca9648b3add91f598ae8fecdddc18d8e58adc210efff22fd14a3ed39664aa7da"
PCM = (
    "pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be,pcm_s32le,pcm_s32be,pcm_f32le,pcm_f32be,pcm_f64le,pcm_f64be,pcm_u8,pcm_s8,"
    "pcm_alaw,pcm_mulaw"
)
# No --enable-gpl, --enable-version3 or --enable-nonfree keeps it LGPL 2.1 (docs/licences.md). --disable-i8mm and
# --disable-sve: as in dav1d. configure links CoreFoundation, CoreMedia and CoreVideo even with VideoToolbox off, and
# nothing then calls them, so -dead_strip_dylibs leaves them out.
FFMPEG_FLAGS = [
    "--disable-everything",
    "--disable-autodetect",
    "--disable-network",
    "--disable-avdevice",
    "--disable-doc",
    "--disable-i8mm",
    "--disable-sve",
    "--pkg-config-flags=--static",
    "--enable-zlib",
    "--enable-libdav1d",
    "--enable-protocol=file",
    f"--enable-demuxer={KINDS},image2,{','.join(f'image_{kind}' for kind in IMAGE_KINDS.split(','))}",
    "--enable-decoder=h264,hevc,vp8,vp9,libdav1d,mpeg4,h263,prores,mjpeg,png,webp,"
    f"aac,alac,ac3,eac3,mp2float,mp3float,opus,vorbis,flac,amrnb,amrwb,adpcm_ima_wav,adpcm_ms,{PCM}",
    "--enable-parser=h264,hevc,vp8,vp9,av1,mpeg4video,h263,mjpeg,png,webp,aac,ac3,opus,mpegaudio,vorbis,flac,amr",
    "--enable-filter=select,settb,scale,aresample",
    "--enable-encoder=pcm_s16le,mjpeg",
    "--enable-muxer=wav,image2",
    f"--extra-cflags=-mmacosx-version-min={OLDEST_MACOS}",
    f"--extra-ldflags=-mmacosx-version-min={OLDEST_MACOS} -Wl,-dead_strip_dylibs",
]


def run(*cmd: str | Path, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    return subprocess.run(cmd, cwd=cwd, env=env, check=True, text=True, stdout=subprocess.PIPE).stdout


def build_whisper(out: Path) -> tuple[list[Path], list[Path]]:
    source = out / "src" / "whisper.cpp"
    if source.exists():
        shutil.rmtree(source)
    source.mkdir(parents=True)
    cmake = Path(sys.executable).parent / "cmake"
    run("git", "init", "--quiet", cwd=source)
    run("git", "fetch", "--quiet", "--depth", "1", WHISPER_REPO, WHISPER_COMMIT, cwd=source)
    run("git", "checkout", "--quiet", "--detach", "FETCH_HEAD", cwd=source)
    run(cmake, "-B", "build", *WHISPER_FLAGS, cwd=source)
    run(cmake, "--build", "build", "-j", "4", "--config", "Release", "--target", "whisper-cli", cwd=source)
    binary = out / "whisper-cli"
    shutil.copy2(source / "build" / "bin" / "whisper-cli", binary)
    shutil.copy2(source / "LICENSE", licence(binary))
    return [binary], [licence(binary)]


def build_ocr(out: Path) -> tuple[list[Path], list[Path]]:
    binary = out / "unreel-ocr"
    run("swiftc", "-O", "-target", f"arm64-apple-macos{OLDEST_MACOS}", "-o", binary, OCR_SOURCE)
    return [binary], []


def unpacked(url: str, sha256: str, out: Path) -> Path:
    tarball = out / "src" / url.rpartition("/")[2]
    tarball.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as response, tarball.open("wb") as file:
        shutil.copyfileobj(response, file)
    if (got := file_sha256(tarball)) != sha256:
        raise SystemExit(f"build-tools: {tarball.name} has sha256 {got}, not {sha256}")
    source = tarball.with_name(tarball.name.removesuffix(".tar.xz"))
    if source.exists():
        shutil.rmtree(source)
    with tarfile.open(tarball) as tar:
        tar.extractall(source.parent, filter="data")
    return source


def build_ffmpeg(out: Path) -> tuple[list[Path], list[Path]]:
    dav1d = unpacked(DAV1D_SOURCE, DAV1D_SOURCE_SHA256, out)
    prefix = dav1d / "installed"
    # meson, ninja and pkg-config are dev packages, which uv puts beside this Python.
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
    env = os.environ | {"PATH": path, "PKG_CONFIG_PATH": str(prefix / "lib" / "pkgconfig")}
    run("meson", "setup", "build", f"--prefix={prefix}", *DAV1D_FLAGS, cwd=dav1d, env=env)
    config = dav1d / "build" / "config.h"
    config.write_text(NOT_ON_M1_IN_DAV1D.sub(r"#define HAVE_\1 0", config.read_text()))
    run("ninja", "-C", "build", "-j", "4", "install", cwd=dav1d, env=env)
    source = unpacked(FFMPEG_SOURCE, FFMPEG_SOURCE_SHA256, out)
    run("./configure", *FFMPEG_FLAGS, cwd=source, env=env)
    run("make", "-j", "4", "ffmpeg", "ffprobe", cwd=source, env=env)
    binaries = [out / "ffmpeg", out / "ffprobe"]
    for binary in binaries:
        shutil.copy2(source / binary.name, binary)
    beside = {
        source / "COPYING.LGPLv2.1": out / "COPYING.LGPLv2.1",
        dav1d / "COPYING": out / "COPYING.dav1d",
        source.with_name(f"{source.name}.tar.xz"): out / f"{source.name}.tar.xz",
        dav1d.with_name(f"{dav1d.name}.tar.xz"): out / f"{dav1d.name}.tar.xz",
    }
    for made, kept in beside.items():
        shutil.copy2(made, kept)
    return binaries, list(beside.values())


def build_funnel(out: Path) -> tuple[list[Path], list[Path]]:
    folder = out / "go"
    setup.fetch_go(folder)
    binary = out / "unreel-funnel"
    setup.go_build(folder, binary)
    licence(binary).write_text(funnel_notices(folder))
    return [binary], [licence(binary)]


def funnel_notices(folder: Path) -> str:
    """unreel's licence, Go's, and each linked module's: at its root, and in each linked package's folder up to it,
    where a module keeps the notice of code it took in."""
    go = setup._go(folder)
    each = "{{with .Module}}{{.Path}}\t{{.Version}}\t{{.Dir}}\t{{end}}{{.Dir}}"
    listed = subprocess.run(
        [go, "list", "-deps", f"-tags={funnel.tags()}", "-f", each, "."],
        cwd=funnel.SOURCE,
        env=setup._go_environment(folder, online=False),
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    ).stdout
    modules: dict[str, tuple[Path, list[Path]]] = {}
    for line in listed.splitlines():
        *module, package = line.split("\t")
        # Go's own packages have no module, and unreel's own has no version.
        if not module or not module[1]:
            continue
        name, version, folder_of_module = module
        root = Path(folder_of_module)
        _, files = modules.setdefault(f"{name} {version}", (root, licence_files(root)))
        at = Path(package)
        while at != root:
            files += [file for file in licence_files(at) if file not in files]
            at = at.parent
    goroot = go.parent.parent
    parts = [("unreel", (REPO, licence_files(REPO))), (setup.GO_VERSION, (goroot, licence_files(goroot)))]
    notices = [
        "unreel-funnel is built from src/unreel/funnel_go in unreel, with Go and the modules below built in. Each "
        "part is under its own licence, as follows.\n"
    ]
    for name, (root, files) in [*parts, *sorted(modules.items())]:
        if not files:
            raise SystemExit(f"build-tools: {name} has no licence file in {root}")
        notices += [f"\n==== {name}: {file.relative_to(root)} ====\n\n{file.read_text()}" for file in files]
    return "".join(notices)


def licence_files(folder: Path) -> list[Path]:
    return sorted(file for file in folder.iterdir() if LICENCE_FILE.match(file.name))


def licence(binary: Path) -> Path:
    return binary.with_name(f"{binary.name}.LICENSE")


BUILDS = {"whisper-cli": build_whisper, "unreel-ocr": build_ocr, "unreel-funnel": build_funnel, "ffmpeg": build_ffmpeg}


def not_portable(binary: Path) -> list[str]:
    problems = []
    archs = run("lipo", "-archs", binary).split()
    if archs != ["arm64"]:
        problems.append(f"built for {archs}, not arm64 alone")
    for line in run("otool", "-L", binary).splitlines()[1:]:
        library = line.split()[0]
        if not library.startswith(SYSTEM_LIBRARIES):
            problems.append(f"links {library}, not a system library")
    found = re.search(r"cmd LC_BUILD_VERSION\n.*\n\s*platform 1\n\s*minos (\S+)", run("otool", "-l", binary))
    minos = found[1] if found else None
    if minos is None or version(minos) > version(OLDEST_MACOS):
        problems.append(f"needs macOS {minos}, newer than {OLDEST_MACOS}")
    signature = subprocess.run(["codesign", "-dv", binary], text=True, capture_output=True).stderr
    if "Signature=adhoc" not in signature:
        problems.append(f"not ad hoc signed: {signature.strip()}")
    beyond_m1 = set()
    lines = disassembly(binary)
    data = literals(lines)
    for line in lines:
        at, _, rest = line.partition("\t")
        mnemonic, _, operands = rest.partition("\t")
        name = mnemonic.split(".")[0]
        if (name in NOT_ON_M1 or SVE_REGISTER.search(operands)) and int(at, 16) not in data:
            beyond_m1.add(name)
    if beyond_m1:
        problems.append(f"uses instructions an M1 lacks: {sorted(beyond_m1)}")
    return problems


def disassembly(binary: Path) -> list[str]:
    # otool reads an instruction only if the chip it disassembles for has it, and Xcode 16's default chip lacks SVE,
    # which it then prints as data. The M4's SME brings SVE, i8mm and bf16 with it.
    return run("otool", "-tv", "-mcpu=apple-m4", binary).splitlines()


def literals(lines: list[str]) -> set[int]:
    """The words a load from a literal pool reads: data in the code, which otool shows as instructions."""
    data: set[int] = set()
    for line in lines:
        if found := LITERAL_LOAD.search(line):
            at = int(found[2], 16)
            data.update(range(at, at + LITERAL_BYTES[found[1]], 4))
    return data


def version(said: str) -> tuple[int, ...]:
    return tuple(int(part) for part in said.split("."))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("tools", nargs="*", choices=list(BUILDS), help="the tools to build, all by default")
    args = parser.parse_args()
    out = args.folder.resolve()
    out.mkdir(parents=True, exist_ok=True)
    # The release reads stdout as the list of built files and their hashes: a download's progress goes to stderr.
    with contextlib.redirect_stdout(sys.stderr):
        built = [BUILDS[tool](out) for tool in args.tools or BUILDS]
    binaries = [binary for programs, _ in built for binary in programs]
    failed = {binary.name: problems for binary in binaries if (problems := not_portable(binary))}
    if failed:
        raise SystemExit(f"build-tools: not portable: {failed}")
    for file in [*binaries, *(notice for _, notices in built for notice in notices)]:
        print(f"{file_sha256(file)}  {file.stat().st_size:>11_}  {file}")


if __name__ == "__main__":
    main()
