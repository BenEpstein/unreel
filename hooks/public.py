"""The public benchmark files: each fetched from a link anyone can reach, pinned by the hash of what it served.

`uv run --locked python hooks/public.py` adds to the benchmark set every file of `hooks/public.json` it lacks.
"""

import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Literal, TypedDict

import accuracy
import benchmark
from unreel import settings as settings_module
from unreel.model.models import file_sha256
from unreel.settings import Settings
from unreel.store import read_json

SOURCES = Path(__file__).with_name("public.json")
AGENT = "unreel-benchmark/1"
STREAMS = {"both": ["-map", "0:v:0", "-map", "0:a:0"], "video": ["-map", "0:v:0"], "audio": ["-map", "0:a:0"]}


class Public(TypedDict):
    page: str
    licence: str
    link: str
    sha256: str
    cut: tuple[float, float] | None
    streams: Literal["both", "video", "audio"]
    lang: str | None
    kit: accuracy.Cut | None
    reference: str | None
    captions: str | None
    members: list[str] | None


def sources() -> dict[str, Public]:
    found: dict[str, Public] = read_json(SOURCES)
    return found


def download(link: str, out: Path) -> str:
    request = urllib.request.Request(link, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(request, timeout=60) as response, out.open("wb") as file:
        shutil.copyfileobj(response, file)
    return file_sha256(out)


def _copy_streams(args: list[str | Path], out: Path, doing: str) -> Path:
    ffmpeg = shutil.which("ffmpeg") or sys.exit(accuracy.FULL_FFMPEG_MISSING)
    bare = ["-c", "copy", "-map_metadata", "-1", "-fflags", "+bitexact"]
    done = subprocess.run([ffmpeg, "-v", "error", *args, *bare, out], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"ffmpeg cannot {doing}: {done.stderr.strip()[-300:]}")
    return out


def _cut(got: Path, source: Public, out: Path) -> Path:
    span = ["-ss", str(source["cut"][0]), "-t", str(source["cut"][1])] if source["cut"] else []
    return _copy_streams([*span, "-i", got, *STREAMS[source["streams"]]], out, f"cut {got.name}")


def _join(archive: Path, members: list[str], out: Path) -> Path:
    with tarfile.open(archive) as tar:
        tar.extractall(out.parent, members=[tar.getmember(member) for member in members], filter="data")
    listed = out.with_suffix(".txt")
    listed.write_text("".join(f"file '{out.parent / member}'\n" for member in members))
    return _copy_streams(["-f", "concat", "-safe", "0", "-i", listed], out, f"join the members of {archive.name}")


def _get(link: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(link, headers={"User-Agent": AGENT}), timeout=60) as got:
        text: str = got.read().decode()
        return text


def add(settings: Settings, name: str, source: Public) -> benchmark.BenchmarkFile:
    captions = None if source["captions"] is None else _get(source["captions"])
    settings.benchmark.mkdir(parents=True, exist_ok=True)
    suffix = Path(urllib.parse.urlparse(source["link"]).path).suffix
    with tempfile.TemporaryDirectory(dir=settings.benchmark) as scratch:
        got = Path(scratch) / f"served{suffix}"
        served = download(source["link"], got)
        if served != source["sha256"]:
            raise SystemExit(
                f"{name}: {source['link']} served sha256 {served}, not the {source['sha256']} pinned in "
                "`hooks/public.json`. Nothing was added: measure the new file, and the maintainer passes it"
            )
        if source["members"] is not None:
            got = _join(got, source["members"], Path(scratch) / "joined.wav")
        whole = source["cut"] is None and source["streams"] == "both"
        file = got if whole else _cut(got, source, Path(scratch) / f"{name}{suffix}")
        added = benchmark.add(settings, name, str(file), source["lang"], 3, source["kit"], source["link"])
    start_s = source["cut"][0] if source["cut"] else 0.0
    if captions is not None:
        text = accuracy.captions(captions, start_s, start_s + added["audio_s"])
    elif source["reference"] is not None:
        text = (SOURCES.parent / source["reference"]).read_text().strip()
    else:
        return added
    accuracy.add_whole(settings, name, added["id"], added["audio_s"], text)
    return added


def add_missing(settings: Settings) -> list[benchmark.BenchmarkFile]:
    manifest = benchmark.manifest_file(settings)
    held = {found["name"] for found in benchmark.benchmark_files(settings)} if manifest.exists() else set()
    return [add(settings, name, source) for name, source in sources().items() if name not in held]


def main() -> int:
    for added in add_missing(settings_module.load()):
        print(f"added {added['name']}: {added['file']}, id {added['id']}, {added['audio_s']} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
