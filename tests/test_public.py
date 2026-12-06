import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

import accuracy
import benchmark
import check
import public
from unreel.settings import Settings

SERVED = b"a talk"
CAPTIONS = """WEBVTT

00:00:05.000 --> 00:00:08.000
before the cut

00:00:21.000 --> 00:00:24.000
Hello (Laughter) and welcome

00:01:01.000 --> 00:01:04.000
after the cut
"""


def a_source(**changed):
    source = {
        "page": "https://example.org/talk",
        "licence": "CC BY 4.0",
        "link": "https://example.org/files/talk.mp4",
        "sha256": hashlib.sha256(SERVED).hexdigest(),
        "cut": None,
        "streams": "both",
        "lang": None,
        "kit": "whole",
        "reference": None,
        "captions": None,
        "members": None,
    }
    return source | changed


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("UNREEL_SETTINGS", "restored after the test")

    class Probed:
        returncode, stdout, stderr = 0, "40.0\n", ""

    def download(link, out):
        out.write_bytes(SERVED)
        return hashlib.sha256(SERVED).hexdigest()

    monkeypatch.setattr("benchmark.subprocess.run", lambda *args, **kwargs: Probed())
    monkeypatch.setattr(public, "download", download)
    monkeypatch.setattr(public, "_get", lambda link: CAPTIONS)
    monkeypatch.setattr(public, "_cut", lambda got, source, out: shutil.copyfile(got, out))
    return Settings(library=tmp_path / "library", tools=tmp_path / "tools")


def sources(tmp_path, monkeypatch, found):
    file = tmp_path / "hooks" / "public.json"
    file.parent.mkdir()
    file.write_text(json.dumps(found))
    monkeypatch.setattr(public, "SOURCES", file)
    return file.parent


def test_a_link_that_serves_other_bytes_adds_nothing_and_names_both_hashes(settings):
    with pytest.raises(SystemExit, match=f"served sha256 {hashlib.sha256(SERVED).hexdigest()}, not the 00ff"):
        public.add(settings, "talk", a_source(sha256="00ff"))
    assert not benchmark.manifest_file(settings).exists()
    assert not list(settings.benchmark.iterdir())


def test_each_public_file_the_set_lacks_joins_it_once_with_the_reference_in_git(settings, tmp_path, monkeypatch):
    hooks = sources(tmp_path, monkeypatch, {"reel": a_source(reference="references/reel.txt")})
    (hooks / "references").mkdir()
    (hooks / "references" / "reel.txt").write_text("Yep. Copy that.\n")

    [added] = public.add_missing(settings)
    assert (added["name"], added["origin"], added["audio_s"]) == ("reel", a_source()["link"], 40.0)
    assert (settings.benchmark / "media" / "reel.mp4").read_bytes() == SERVED
    [reference] = accuracy.references(settings)
    assert (reference.id, reference.whole, reference.text) == (added["id"], True, "Yep. Copy that.\n")
    assert public.add_missing(settings) == []


def test_captions_fetched_from_the_owner_are_the_reference_of_the_cut_span_alone(settings):
    added = public.add(settings, "talk", a_source(cut=[20, 40], captions="https://example.org/talk.vtt"))
    [reference] = accuracy.references(settings)
    assert (reference.id, reference.end) == (added["id"], 40.0)
    assert reference.text is not None and reference.text.split() == ["Hello", "and", "welcome"]


def test_every_public_source_is_in_the_baseline_and_its_reference_in_git_exists():
    baseline = json.loads((public.SOURCES.parent / "baseline.json").read_text())
    for name, source in public.sources().items():
        assert name in baseline, name
        assert source["reference"] is None or (public.SOURCES.parent / source["reference"]).is_file(), name
    assert check.REEL_AFTER_A_MERGE in baseline


@pytest.fixture
def archive(settings, monkeypatch, tmp_path):
    file = tmp_path / "test.tar.gz"
    with tarfile.open(file, "w:gz") as tar:
        for name, data in {"test/a.wav": b"first ", "test/b.wav": b"second ", "test/c.wav": b"third "}.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    served = file.read_bytes()

    def download(link, out):
        out.write_bytes(served)
        return hashlib.sha256(served).hexdigest()

    monkeypatch.setattr(public, "download", download)
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/full/ffmpeg" if name == "ffmpeg" else which(name))
    link = "https://example.org/test.tar.gz"
    return a_source(link=link, sha256=hashlib.sha256(served).hexdigest(), members=["test/c.wav", "test/a.wav"])


def a_join(returncode):
    def run(command, **kwargs):
        if "concat" not in command:
            return subprocess.CompletedProcess(command, 0, "40.0\n", "")
        assert command[:8] == ["/opt/full/ffmpeg", "-v", "error", "-f", "concat", "-safe", "0", "-i"]
        assert command[9:-1] == ["-c", "copy", "-map_metadata", "-1", "-fflags", "+bitexact"]
        listed = Path(command[8]).read_text().splitlines()
        joined = b"".join(Path(line.removeprefix("file '").removesuffix("'")).read_bytes() for line in listed)
        Path(command[-1]).write_bytes(joined)
        return subprocess.CompletedProcess(command, returncode, "", "a broken stream")

    return run


def test_named_members_are_taken_from_the_archive_and_copied_together_in_the_order_named(
    settings, archive, monkeypatch
):
    monkeypatch.setattr("subprocess.run", a_join(0))
    added = public.add(settings, "reel", archive)
    assert (settings.benchmark / "media" / added["file"]).read_bytes() == b"third first "


def test_a_join_without_a_full_ffmpeg_on_path_says_so_and_adds_nothing(settings, archive, monkeypatch):
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "ffmpeg" else which(name))
    monkeypatch.setattr("subprocess.run", a_join(0))
    with pytest.raises(SystemExit, match="no ffmpeg on PATH"):
        public.add(settings, "reel", archive)
    assert not benchmark.manifest_file(settings).exists()


def test_a_join_ffmpeg_refuses_adds_nothing(settings, archive, monkeypatch):
    monkeypatch.setattr("subprocess.run", a_join(1))
    with pytest.raises(SystemExit, match=r"ffmpeg cannot join the members of served\.gz: a broken stream"):
        public.add(settings, "reel", archive)
    assert not benchmark.manifest_file(settings).exists()


@pytest.mark.parametrize(
    ("changed", "kept"),
    [({}, SERVED), ({"cut": [20, 40]}, b"cut"), ({"streams": "audio"}, b"cut")],
    ids=["whole", "a span", "one stream"],
)
def test_a_source_is_cut_only_when_it_names_a_span_or_one_stream(settings, monkeypatch, changed, kept):
    monkeypatch.setattr(public, "_cut", lambda got, source, out: (out.write_bytes(b"cut"), out)[1])
    public.add(settings, "talk", a_source(**changed))
    assert (settings.benchmark / "media" / "talk.mp4").read_bytes() == kept
