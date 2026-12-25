import contextlib
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from unreel import machine
from unreel.fetch import (
    captions,
    classify,
    info,
    media,
    parse_json3,
    parse_vtt,
    video,
    without_cookies,
)
from unreel.model.guard import Job, Result, _start_time
from unreel.model.words import caption_track
from unreel.settings import Settings
from unreel.store import Failure, Record


@pytest.mark.parametrize(
    "stderr, reason",
    [
        (
            "ERROR: [Instagram] x: This content isn't available to everyone: It can't be seen by certain audiences.",
            "restricted",
        ),
        (
            "ERROR: [Instagram] x: This content is only available for registered users who follow this account",
            "restricted",
        ),
        ("ERROR: [twitter] 1: No video formats found!; please report this issue", "no_video"),
        (
            "WARNING: [generic] Falling back on generic information extractor\n"
            "ERROR: Unsupported URL: https://www.threads.com/@nba/post/Df8tcI8G3a8",
            "unsupported",
        ),
        ("ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader", "dead"),
        ("ERROR: [youtube] aaaaaaaaaaa: This video is unavailable", "dead"),
        (
            "ERROR: [youtube] x: Private video. If the owner of this video has granted you access, please sign in",
            "dead",
        ),
        ("ERROR: unable to download: connection reset", "fetch_error"),
        (
            "WARNING: [youtube] x: Video unavailable in one client\nERROR: HTTP Error 503: Unavailable",
            "fetch_error",
        ),
        ("[download] File is larger than max-filesize (5 bytes > 1 bytes). Aborting.", "too_large"),
        (
            "ERROR: [generic] Sign in to confirm you're not a bot: Unable to download webpage: HTTP Error 404",
            "fetch_error",
        ),
        ("ERROR: [youtube:tab] exceeded the rate-limit: Unable to download webpage", "fetch_error"),
    ],
)
def test_classify_real_ytdlp_messages(stderr, reason):
    failure = classify(stderr)
    assert failure.reason == reason


@pytest.mark.parametrize(
    "found, track",
    [
        pytest.param(
            {"language": "iw", "automatic_captions": {"en": [], "iw": [], "iw-orig": []}},
            ("iw-orig", True),
            id="hebrew_uses_youtubes_original_track_not_a_translation",
        ),
        pytest.param(
            {"language": "he-IL", "subtitles": {"iw": []}},
            ("iw", False),
            id="hebrew_with_a_region_finds_the_old_code",
        ),
        pytest.param(
            {"language": "en", "subtitles": {"en-US": []}, "automatic_captions": {"en-orig": []}},
            ("en-US", False),
            id="manual_track_wins",
        ),
        pytest.param(
            {"language": "he", "automatic_captions": {"en": [], "en-orig": [], "he": []}},
            None,
            id="translated_track_alone_is_not_used",
        ),
        pytest.param({"automatic_captions": {"en": []}}, None, id="unknown_language_goes_to_whisper"),
    ],
)
def test_the_caption_track_is_the_original_or_none(found, track):
    assert caption_track(found, None) == track


def test_parse_json3_trims_rolling_overlap_and_blank_events():
    data = {
        "events": [
            {"tStartMs": 1000, "dDurationMs": 4000, "segs": [{"utf8": "hello "}, {"utf8": "there"}]},
            {"tStartMs": 3000, "dDurationMs": 10, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 3500, "dDurationMs": 1000, "segs": [{"utf8": "world"}]},
            {"tStartMs": 3500, "dDurationMs": 800, "segs": [{"utf8": "at the same time"}]},
            {"tStartMs": 9000},
        ]
    }
    assert parse_json3(data) == [
        {"start": 1.0, "end": 3.5, "text": "hello there"},
        {"start": 3.5, "end": 4.5, "text": "world"},
        {"start": 3.5, "end": 4.3, "text": "at the same time"},
    ]


VTT = b"""WEBVTT

NOTE made up for the test

1
00:00:01.000 --> 00:00:04.500 align:start
<c>Hello</c> &amp;
there

00:01:02.250 --> 01:00:03.000

00:01:05.000 --> 00:01:06.000
world
"""


@pytest.mark.parametrize(
    "data",
    [
        b"00:00:01.000 --> 00:00:02.000\nno header\n",
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\ncaf\u00e9\n".encode("cp1252"),
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhello\n".encode("utf-16"),
        b"WEBVTT\n\n00:00:05.000 --> 00:00:02.000\nends before it starts\n",
        b"WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nlater\n\n00:00:05.000 --> 00:00:06.000\nearlier\n",
    ],
)
def test_vtt_captions_that_do_not_parse_fail_as_captions_so_whisper_runs(data):
    with pytest.raises(Failure) as caught:
        parse_vtt(data)
    assert caught.value.reason == "captions_failed"


@pytest.mark.parametrize(
    "vtt, lines",
    [
        (
            VTT,
            [{"start": 1.0, "end": 4.5, "text": "Hello & there"}, {"start": 65.0, "end": 66.0, "text": "world"}],
        ),
        (
            b"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n- one speaker\n\n"
            b"00:00:01.000 --> 00:00:03.000\n- the other\n\n00:00:05.000 --> 00:00:06.000\nlater\n",
            [
                {"start": 1.0, "end": 3.0, "text": "- one speaker"},
                {"start": 1.0, "end": 3.0, "text": "- the other"},
                {"start": 5.0, "end": 6.0, "text": "later"},
            ],
        ),
        (
            b"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nroll a\n\n00:00:02.000 --> 00:00:04.000\nroll b\n",
            [{"start": 1.0, "end": 2.0, "text": "roll a"}, {"start": 2.0, "end": 4.0, "text": "roll b"}],
        ),
        (
            b"WEBVTT\n\n00:00:00.000 --> 00:00:00.001\n \n00:00:01.000 --> 00:00:02.000\nfirst\n\n"
            b"00:00:03.000 --> 00:00:04.000\nseam\n00:00:03.000 --> 00:00:04.000\nseam\n",
            [
                {"start": 1.0, "end": 2.0, "text": "first"},
                {"start": 3.0, "end": 4.0, "text": "seam"},
            ],
        ),
    ],
    ids=[
        "times_plain_text_and_no_empty_cues",
        "two_speakers_keep_their_own_end",
        "rolling_ends_at_the_next_start",
        "fragments_joined_without_a_blank_line",
    ],
)
def test_parse_vtt(vtt, lines):
    assert parse_vtt(vtt) == lines


def test_captions_ask_for_json3_and_read_vtt_when_the_site_serves_only_that(job, monkeypatch):
    asked = []

    def run(self, cmd, log, **_):
        asked.append(cmd[cmd.index("--sub-format") + 1])
        (job.record.scratch / "captions.en.vtt").write_bytes(VTT)
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", run)
    lines = captions(job, job.record.scratch, ("en", False))
    assert (asked, lines[-1]) == (["json3/vtt"], {"start": 65.0, "end": 66.0, "text": "world"})


FAILED_DOWNLOAD = "ERROR: \r[download] Got error: HTTP Error 500: Internal Server Error. Giving up after 10 retries\n"


def test_cookies_are_stripped_at_every_depth():
    found = {
        "title": "keep",
        "cookies": "sessionid=secret",
        "formats": [{"url": "u", "cookies": "a=b", "http_headers": {"Cookie": "c=d", "Accept": "*/*"}}],
    }
    assert without_cookies(found) == {"title": "keep", "formats": [{"url": "u", "http_headers": {"Accept": "*/*"}}]}


@pytest.mark.parametrize(
    "link, found",
    [
        *(
            pytest.param(
                "https://example.com/list",
                {"_type": kind, "entries": [{}, {}, {}]},
                id=f"a_link_to_several_videos_is_refused-{kind}",
            )
            for kind in ["playlist", "multi_video"]
        ),
        pytest.param(
            "https://example.com/live",
            {"is_live": True, "formats": [{"vcodec": "h264"}]},
            id="a_live_stream_is_refused_before_any_download",
        ),
    ],
)
def test_a_link_to_several_videos_or_a_live_stream_is_refused_before_any_download(job, monkeypatch, link, found):
    monkeypatch.setattr("unreel.fetch._extract", lambda *_: found)
    with pytest.raises(Failure) as caught:
        info(job, link, job.record.scratch)
    assert caught.value.reason == "unsupported"
    assert not (job.record.scratch / "info.json").exists()


def test_a_rerun_reuses_the_saved_info_and_asks_the_site_nothing(job, monkeypatch):
    monkeypatch.setattr("unreel.fetch._extract", lambda *_: pytest.fail("asked the site again"))
    (job.record.scratch / "info.json").write_text('{"id": "x", "title": "saved"}')
    assert info(job, "https://example.com/v", job.record.scratch) == {"id": "x", "title": "saved"}


def test_a_rerun_reuses_the_downloaded_media(job, monkeypatch):
    monkeypatch.setattr(Job, "run", lambda *_: pytest.fail("downloaded again"))
    saved = job.record.scratch / "media.m4a"
    saved.write_bytes(b"audio")
    assert media(job, job.record.scratch, []) == saved


def test_a_half_downloaded_file_is_not_taken_for_the_media(job, monkeypatch):
    scratch = job.record.scratch
    (scratch / "media.m4a.part").write_bytes(b"half")

    def download(*_, **__):
        (scratch / "media.m4a").write_bytes(b"audio")
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", download)
    assert media(job, scratch, []) == scratch / "media.m4a"


def test_a_failed_download_drops_the_saved_info_so_the_retry_asks_for_fresh_links(job, monkeypatch):
    scratch = job.record.scratch
    (scratch / "info.json").write_text("{}")
    monkeypatch.setattr(Job, "run", lambda *_, **__: Result(1, "", FAILED_DOWNLOAD, 0))
    with pytest.raises(Failure) as caught:
        media(job, scratch, [])
    assert caught.value.reason == "fetch_error"
    assert not (scratch / "info.json").exists()


FAKE_DOWNLOAD = """
import os, subprocess, sys, time
out = sys.argv[sys.argv.index("-o") + 1]
part = out.replace("%(ext)s", "mp4.part")
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open(os.path.join(os.path.dirname(out), "pids"), "w").write(f"{os.getpid()} {child.pid}")
for i in range(CHUNKS):
    with open(f"{part}-Frag0" if MODE == "one_fragment" else part, "a") as f:
        f.write("x" * CHUNK_BYTES)
    time.sleep(0.25)
time.sleep(THEN_S)
child.kill()
os.rename(part, out.replace("%(ext)s", "mp4"))
"""


@pytest.fixture
def download(tmp_path, monkeypatch):
    def download(chunks, chunk_bytes, then_s=0, mode="append", max_download="2G"):
        settings = Settings(
            library=tmp_path / "library", download_window_s=1, download_min_kb_s=1, max_download=max_download
        )
        record = Record(settings, "abc")
        record.folder.mkdir(parents=True)
        record.scratch.mkdir(parents=True)
        (record.scratch / "info.json").write_text("{}")
        script = (
            FAKE_DOWNLOAD.replace("CHUNKS", str(chunks))
            .replace("CHUNK_BYTES", str(chunk_bytes))
            .replace("THEN_S", str(then_s))
            .replace("MODE", repr(mode))
        )
        monkeypatch.setattr("unreel.fetch.YTDLP", [sys.executable, "-c", script])
        lock = os.open(tmp_path / "lock", os.O_CREAT | os.O_WRONLY)
        try:
            return video(Job(record, time.monotonic() + 60, lock), record.scratch, [])
        finally:
            os.close(lock)

    return download


def test_a_download_that_stops_dead_fails_as_the_sites_fault_and_leaves_no_process_or_file(download, tmp_path):
    began = time.monotonic()
    with pytest.raises(Failure) as caught:
        download(chunks=2, chunk_bytes=4096, then_s=60)
    assert caught.value.reason == "fetch_error"
    assert time.monotonic() - began < 5
    scratch = tmp_path / "library" / ".scratch" / "abc"
    assert [p.name for p in scratch.iterdir() if p.name.startswith(("video.", "info."))] == []
    pids = [int(pid) for pid in (scratch / "pids").read_text().split()]
    deadline = time.monotonic() + 5
    while any(_start_time(pid) is not None for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [pid for pid in pids if _start_time(pid) is not None] == []


@pytest.mark.parametrize(
    "mode, kb_s, finished",
    [
        ("append", 4, True),
        ("restart", 4, True),
        ("fragments", 4, True),
        ("append", 0.75, False),
        ("fragments", 0.75, False),
    ],
)
def test_the_download_floor_counts_each_byte_once_over_many_windows(tmp_path, monkeypatch, mode, kb_s, finished):
    record = Record(Settings(library=tmp_path / "library", download_window_s=1, download_min_kb_s=1), "abc")
    scratch = record.scratch
    record.folder.mkdir(parents=True)
    scratch.mkdir(parents=True)
    (scratch / "info.json").write_text("{}")
    clock = [0.0]
    monkeypatch.setattr("unreel.fetch.time", SimpleNamespace(monotonic=lambda: clock[0]))

    def run(self, cmd, log, watch, **_):
        part = scratch / "video.mp4.part"
        part.touch()
        for tick in range(16):
            if mode == "restart" and tick == 8:
                part.write_bytes(b"")
            chunk = b"x" * int(kb_s * 1024 / 4)
            if mode == "fragments":
                fragment = scratch / f"video.mp4.part-Frag{tick}"
                fragment.write_bytes(chunk)
                watch()
                fragment.unlink()
            with part.open("ab") as file:
                file.write(chunk)
            clock[0] += 0.25
            watch()
        part.rename(scratch / "video.mp4")
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", run)
    if finished:
        assert video(Job(record, time.monotonic() + 60, -1), scratch, []) == scratch / "video.mp4"
    else:
        with pytest.raises(Failure) as caught:
            video(Job(record, time.monotonic() + 60, -1), scratch, [])
        assert caught.value.reason == "fetch_error"


@pytest.mark.parametrize("mode", ["append", "one_fragment"])
def test_a_streamed_download_past_the_cap_fails_as_too_large(download, mode):
    with pytest.raises(Failure) as caught:
        download(chunks=16, chunk_bytes=4096, mode=mode, max_download="6K")
    assert caught.value.reason == "too_large"


SITE_COOKIE = "sessionid=SITE-COOKIE-VALUE"
PRINTS_THE_JSON_AND_HANGS = f"""
import json, os, sys, time
print(json.dumps({{"title": "t", "cookies": "{SITE_COOKIE}"}}), flush=True)
with open(os.environ["PRINTED"] + ".part", "w") as file:
    file.write(str(os.getpid()))
os.rename(file.name, os.environ["PRINTED"])
time.sleep(60)
"""
WORKER = """
import os, sys, threading, time
from pathlib import Path
from unreel import fetch, machine
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.store import Record
library, machine.FOLDER, fake, ended_by = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
fetch.YTDLP = [sys.executable, fake]
machine.stop_on_sigterm()
record = Record(Settings(library=library), "abc")
record.scratch.mkdir(parents=True)
job = Job(record, time.monotonic() + 60, os.open(machine.FOLDER / "lock", os.O_CREAT))
def time_out_once_printed():
    while not os.path.exists(os.environ["PRINTED"]):
        time.sleep(0.01)
    job.deadline = time.monotonic()
if ended_by == "timeout":
    threading.Thread(target=time_out_once_printed, daemon=True).start()
fetch.info(job, "https://example.com/v", record.scratch)
"""


@pytest.mark.parametrize("ended_by", ["stop", "timeout", "kill"])
def test_the_sites_cookies_are_never_left_on_disk_when_the_step_is_ended_after_yt_dlp_printed_them(tmp_path, ended_by):
    fake, printed, library = tmp_path / "yt_dlp.py", tmp_path / "printed", tmp_path / "library"
    fake.write_text(PRINTS_THE_JSON_AND_HANGS)
    worker = subprocess.Popen(
        [sys.executable, "-P", "-c", WORKER, library, machine.FOLDER, fake, ended_by],
        env={**os.environ, "PRINTED": str(printed)},
    )
    deadline = time.monotonic() + 10
    while not printed.exists():
        assert time.monotonic() < deadline, "yt-dlp never printed"
        time.sleep(0.05)
    if ended_by in ("stop", "kill"):
        worker.send_signal(signal.SIGTERM if ended_by == "stop" else signal.SIGKILL)
    worker.wait(10)
    with contextlib.suppress(ProcessLookupError):
        os.kill(int(printed.read_text()), signal.SIGKILL)
    holding = [file for file in library.rglob("*") if file.is_file() and SITE_COOKIE.encode() in file.read_bytes()]
    assert holding == []


def test_the_downloader_answering_nothing_is_a_post_with_no_video(job, monkeypatch):
    said = (
        "WARNING: Extractor telegram:embed returned nothing; please report this issue on  "
        "https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the appropriate issue template. "
        "Confirm you are on the latest version using  yt-dlp -U\n"
    )
    monkeypatch.setattr(Job, "run", lambda *_, **__: Result(0, "null\n", said, 0))
    with pytest.raises(Failure) as caught:
        info(job, "https://t.me/channel/1", job.record.scratch)
    assert caught.value.reason == "no_video"
    assert "telegram:embed returned nothing" in caught.value.detail


X_POST = "https://x.com/i/status/1"


def test_every_downloader_command_reads_no_user_config_no_plugins_and_runs_no_fixup(job, monkeypatch):
    commands = []

    def run(self, cmd, log, **_):
        commands.append([str(part) for part in cmd])
        return Result(0, "{}", "", 0) if "--dump-single-json" in cmd else Result(1, "", "ERROR: x", 0)

    monkeypatch.setattr(Job, "run", run)
    scratch = job.record.scratch
    info(job, X_POST, scratch)
    for step in (
        lambda: captions(job, scratch, ("en", False)),
        lambda: media(job, scratch, []),
        lambda: video(job, scratch, []),
    ):
        (scratch / "info.json").write_text("{}")
        with pytest.raises(Failure):
            step()
    assert len(commands) == 4
    assert all({"--ignore-config", "--no-plugin-dirs"} <= set(command) for command in commands)
    assert all(command[command.index("--fixup") + 1] == "never" for command in commands)


def test_a_link_whose_own_text_holds_a_sites_block_words_fails_as_itself_and_stamps_nothing(downloader):
    crafted = "https://x.com/i/Sign in to confirm you're not a bot"
    downloader.answers[crafted] = Result(1, "", f"ERROR: Unsupported URL: {crafted}", 0)
    with pytest.raises(Failure) as itself:
        downloader.ask(1, crafted)
    assert itself.value.reason == "unsupported"
    assert not machine.block_stamp().exists()
    downloader.clock[0] += 59 * 60
    downloader.ask(2, X_POST)
    assert downloader.asked == [crafted, X_POST]
