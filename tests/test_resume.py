import hashlib
import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fake_home import GENERAL, HEBREW, MADE, WAIT_S
from program import program

from unreel import machine
from unreel.job import _cap_scratch, _captions_or_media, _pipeline
from unreel.model import models, pins
from unreel.model.guard import GB, MB, Job, Result
from unreel.model.screen import _sample
from unreel.model.words import Probe, _cut, load_chunks, plan, probe, transcribe, whisper_chunk
from unreel.settings import Settings
from unreel.source import Source
from unreel.store import REASONS, Failure, Record, read_jsonl


@pytest.mark.parametrize(
    "duration, chunks",
    [
        (50.0, [(0.0, 50.0)]),
        (600.0, [(0.0, 600.0)]),
        (1500.0, [(0.0, 600.0), (600.0, 1200.0), (1200.0, 1500.0)]),
        (1210.0, [(0.0, 600.0), (600.0, 1210.0)]),
    ],
)
def test_plan(duration, chunks):
    assert plan(duration, 600) == chunks


EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MEDIA = Path("unused.opus")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("unreel.model.limits.CHUNK_SECONDS", 100)
    settings = Settings(library=tmp_path, with_hebrew=True)
    record = Record(settings, "abc")
    record.chunks.mkdir(parents=True)
    record.scratch.mkdir(parents=True)
    record.update(state="running")
    return settings, record, Job(record, time.monotonic() + 60, -1)


def heard(segments):
    return {
        "source": "whisper",
        "model": "m",
        "lang": "he",
        "lang_from": "given",
        "lines": segments,
        "garbled_chars": 0,
        "peak_footprint_mb": 1,
        "speech_s": 0.0,
        "language_p": None,
        "confidence": 0.9,
    }


def fake_chunk(monkeypatch, calls, die_at=None):
    def run(job, media, work, start, end, lang, language_known):
        if start == die_at:
            raise Failure("whisper_error", "died")
        calls.append(start)
        return heard([{"start": start, "end": end, "text": f"at {start}"}])

    monkeypatch.setattr("unreel.model.words.whisper_chunk", run)


def test_rerun_continues_from_the_last_finished_chunk(setup, monkeypatch):
    _, record, job = setup
    first: list[float] = []
    fake_chunk(monkeypatch, first, die_at=200.0)
    with pytest.raises(Failure):
        transcribe(job, MEDIA, 350.0, "he")
    assert first == [0.0, 100.0]

    second: list[float] = []
    fake_chunk(monkeypatch, second)
    transcribe(job, MEDIA, 350.0, "he")
    assert second == [200.0, 300.0]
    events = [json.loads(line) for line in record.events.record_file.read_text().splitlines()]
    assert [(e["index"], e["of"]) for e in events if e["event"] == "chunk_skipped"] == [(0, 4), (1, 4)]
    assert [seg["text"] for chunk in load_chunks(record) for seg in chunk["lines"]] == [
        "at 0.0",
        "at 100.0",
        "at 200.0",
        "at 300.0",
    ]


def test_chunks_from_another_layout_fail_loudly(setup, monkeypatch):
    _, _, job = setup
    fake_chunk(monkeypatch, [])
    transcribe(job, MEDIA, 250.0, "he")
    monkeypatch.setattr("unreel.model.limits.CHUNK_SECONDS", 50)
    with pytest.raises(Failure) as caught:
        transcribe(job, MEDIA, 250.0, "he")
    assert caught.value.reason == "chunk_layout"


def test_rerun_keeps_the_saved_captions_and_downloads_nothing(setup, monkeypatch):
    _, record, job = setup
    (record.chunks / "captions.json").write_text("{}")
    monkeypatch.setattr("unreel.job.fetch.media", lambda *_: pytest.fail("downloaded the audio"))
    assert _captions_or_media(job, {}, None) is None


def test_a_file_ffprobe_cannot_read_fails_as_unreadable_media(setup, monkeypatch):
    _, record, job = setup
    said = "clip.mp4: Invalid data found when processing input\n"
    monkeypatch.setattr(Job, "run", lambda *_: Result(1, "", said, 0))
    with pytest.raises(Failure) as caught:
        probe(job, Path("clip.mp4"), record.scratch)
    assert caught.value.reason == "unreadable_media"


def test_a_stream_of_no_kind_beside_the_audio_counts_as_neither_audio_nor_video(setup, monkeypatch):
    _, record, job = setup
    streams = [{"codec_type": "audio", "disposition": {"attached_pic": 0}}, {"disposition": {"attached_pic": 0}}]
    said = json.dumps({"format": {"format_name": "ogg", "duration": "60.0"}, "streams": streams})
    monkeypatch.setattr(Job, "run", lambda *_: Result(0, said, "", 0))
    assert probe(job, Path("recording.ogg"), record.scratch) == Probe(60.0, has_audio=True, has_video=False)


def run_pipeline(job, tmp_path, monkeypatch, duration, has_audio):
    media = tmp_path / "talk.opus"
    media.write_bytes(b"audio")
    job.record.update(attempts=1, lang="he", gaps=[], error=None, source={"kind": "file", "ref": str(media)})
    monkeypatch.setattr("unreel.model.words.probe", lambda *_: Probe(duration, has_audio=has_audio, has_video=False))
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    _pipeline(job, Source("abc", "file", str(media)))


@pytest.mark.parametrize("has_audio, gap", [(True, "no speech found"), (False, "no audio track")])
def test_a_source_without_words_is_done_and_says_why(setup, tmp_path, monkeypatch, has_audio, gap):
    _, record, job = setup
    monkeypatch.setattr("unreel.model.words.whisper_chunk", lambda *_: heard([]))
    run_pipeline(job, tmp_path, monkeypatch, 50.0, has_audio)
    assert (record.status()["state"], record.status()["gaps"]) == ("done", [gap])


def test_only_a_full_scratch_folder_drops_other_records_and_it_keeps_this_one(setup):
    settings, record, _ = setup
    other = settings.scratch / "other"
    other.mkdir()
    (record.scratch / "mine.m4a").write_bytes(b"audio")
    (other / "media.m4a").write_bytes(b"audio")
    _cap_scratch(record)
    assert other.exists()
    with (other / "media.m4a").open("wb") as sparse:
        sparse.truncate(settings.scratch_cap_gb * GB + 1)
    _cap_scratch(record)
    assert not other.exists()
    assert (record.scratch / "mine.m4a").exists()


@pytest.fixture(autouse=True)
def empty_models(monkeypatch):
    for role, pin in pins.DEFAULTS.items():
        monkeypatch.setitem(pins.DEFAULTS, role, pin._replace(sha256=EMPTY_SHA256))
    monkeypatch.setattr(pins, "VAD", pins.VAD._replace(sha256=EMPTY_SHA256))


def model_file(settings, role):
    return pins.DEFAULTS[role].at(settings.models).file


def whisper_tools(tmp_path, with_hebrew):
    settings = Settings(library=tmp_path / "library", tools=tmp_path / "tools", with_hebrew=with_hebrew)
    needed = (settings.whisper_cli, model_file(settings, "speech"), pins.VAD.at(settings.models).file)
    for file in (*needed, model_file(settings, "hebrew_speech")) if with_hebrew else needed:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    record = Record(settings, "abc")
    record.folder.mkdir(parents=True)
    record.scratch.mkdir(parents=True)
    return settings, record


def test_a_first_run_that_ended_before_its_language_line_was_seen_is_heard_again_on_the_hebrew_model(
    tmp_path, monkeypatch
):
    settings, record = whisper_tools(tmp_path, with_hebrew=True)
    models = []

    def run(self, cmd, log, **_):
        if log.name == "ffmpeg":
            return Result(0, "", "", 0)
        model = Path(cmd[cmd.index("-m") + 1])
        models.append(model.name)
        hebrew = model == model_file(settings, "hebrew_speech")
        text, p = ("שלום", 0.8) if hebrew else ("shalom", 0.2)
        heard = {"offsets": {"from": 1000, "to": 2000}, "text": f" {text}", "tokens": [{"text": text, "p": p}]}
        (record.scratch / "chunk.json").write_text(json.dumps({"result": {"language": "he"}, "transcription": [heard]}))
        said = "total duration of speech segments: 1.5 seconds\n"
        said += "" if hebrew else "auto-detected language: he (p = 0.91)\n"
        return Result(0, "", said, (2000 if hebrew else 1000) * MB)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    chunk = whisper_chunk(Job(record, time.monotonic() + 60, -1), MEDIA, record.scratch, 10.0, 20.0, None)
    assert models == [GENERAL, HEBREW]
    assert chunk["lines"] == [{"start": 11.0, "end": 12.0, "text": "שלום"}]
    assert (chunk["lang"], chunk["lang_from"], chunk["model"]) == (
        "he",
        "detected",
        "ivrit-ai/whisper-large-v3-turbo-ggml/ggml-model.bin@2130c78",
    )
    assert (chunk["speech_s"], chunk["language_p"], chunk["confidence"]) == (1.5, 0.91, 0.8)
    assert chunk["peak_footprint_mb"] == 2000


FAKE_WHISPER = """
import json, os, sys, time
model, out = sys.argv[sys.argv.index("-m") + 1], sys.argv[sys.argv.index("-of") + 1]
hebrew_model, language = "ivrit" in model, os.environ["FAKE_HEARD"]
with open(os.environ["FAKE_RAN"], "a") as ran:
    ran.write(os.path.basename(model) + "\\n")
if not hebrew_model:
    sys.stderr.write("total duration of speech segments: 1.5 seconds\\n")
    sys.stderr.write("whisper_full_with_state: auto-detected language: " + language + " (p = 0.910000)\\n")
    sys.stderr.flush()
    time.sleep(float(os.environ["FAKE_DECODES_S"]))
text = "שלום" if hebrew_model else "hello"
heard = {"offsets": {"from": 1000, "to": 2000}, "text": " " + text, "tokens": [{"text": text, "p": 0.8}]}
with open(out + ".json", "w") as file:
    json.dump({"result": {"language": language}, "transcription": [heard]}, file)
"""


@pytest.mark.parametrize(
    "heard, decodes_s, models, text",
    [
        ("he", 30, [GENERAL, HEBREW], "שלום"),
        ("en", 0.5, [GENERAL], "hello"),
    ],
)
def test_a_first_run_hands_on_the_language_its_log_names_and_ends_there_only_on_hebrew(
    tmp_path, monkeypatch, heard, decodes_s, models, text
):
    settings, record = whisper_tools(tmp_path, with_hebrew=True)
    settings.whisper_cli.unlink()
    program(settings.whisper_cli, FAKE_WHISPER)
    program(settings.ffmpeg, "")
    ran = tmp_path / "ran"
    monkeypatch.setenv("FAKE_RAN", str(ran))
    monkeypatch.setenv("FAKE_HEARD", heard)
    monkeypatch.setenv("FAKE_DECODES_S", str(decodes_s))
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    turn = os.open(tmp_path / "turn", os.O_CREAT | os.O_WRONLY)
    named = []

    def language_known(lang):
        named.append((lang, (record.scratch / "chunk.json").exists()))

    began = time.monotonic()
    try:
        job = Job(record, time.monotonic() + 60, turn)
        chunk = whisper_chunk(job, MEDIA, record.scratch, 10.0, 20.0, None, language_known)
    finally:
        os.close(turn)
    assert time.monotonic() - began < 10
    assert ran.read_text().split() == models
    assert named[0] == (heard, False)
    assert chunk["lines"] == [{"start": 11.0, "end": 12.0, "text": text}]
    assert (chunk["lang"], chunk["lang_from"], chunk["language_p"]) == (heard, "detected", 0.91)


def test_a_lecture_of_four_hours_is_not_too_large(setup, monkeypatch):
    _, record, job = setup
    fake_chunk(monkeypatch, [])
    transcribe(job, MEDIA, 4 * 3600.0, "he")
    assert load_chunks(record)[-1]["end"] == 4 * 3600.0


LISTED = "mov,matroska,ogg,mp3,wav,aiff,flac,aac,mpegts"


@pytest.mark.parametrize("kind", ["file", "url"])
def test_a_playlist_that_names_a_file_on_the_mac_fails_as_unsupported_before_any_words(
    setup, tmp_path, monkeypatch, kind
):
    _, record, job = setup
    playlist = tmp_path / "media.m3u8"
    playlist.write_text("#EXTM3U\n")
    ref = str(playlist) if kind == "file" else "https://127.0.0.1/page"
    record.update(attempts=1, lang=None, gaps=[], error=None, source={"kind": kind, "ref": ref})
    monkeypatch.setattr("unreel.job.fetch.info", lambda *_: {})
    monkeypatch.setattr("unreel.job.fetch.media", lambda *_: playlist)
    refused = f"[hls @ 0x72f040000] Format not on whitelist '{LISTED}'\nmedia.m3u8: Invalid argument\n"
    monkeypatch.setattr(Job, "run", lambda *_: Result(1, "", refused, 0))
    monkeypatch.setattr(
        "unreel.model.words.transcribe", lambda *_: pytest.fail("transcribed the file the playlist names")
    )
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    with pytest.raises(Failure) as caught:
        _pipeline(job, Source("abc", kind, ref))
    assert (caught.value.reason, REASONS[caught.value.reason].fault == "source") == ("unsupported", True)
    assert caught.value.detail == f"media.m3u8 is hls, and unreel reads only {LISTED}"


def test_every_ffmpeg_and_ffprobe_command_that_reads_a_strangers_file_reads_only_the_listed_kinds(setup, monkeypatch):
    _, record, job = setup
    commands = []

    def run(self, cmd, log, **_):
        commands.append([str(part) for part in cmd])
        return Result(1, "", "x", 0)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    for step in (
        lambda: probe(job, MEDIA, record.scratch),
        lambda: _cut(job, MEDIA, record.scratch, 0.0, 10.0),
        lambda: _sample(job, MEDIA, record.scratch / "frames", 2),
    ):
        with pytest.raises(Failure):
            step()
    assert len(commands) == 3
    for command in commands:
        listed = command.index("-format_whitelist")
        assert command[listed + 1] == LISTED
        assert listed < command.index(str(MEDIA))


def no_tool_runs(self, cmd, log, **_):
    pytest.fail(f"{log.name} ran")


def test_a_job_with_no_headroom_runs_no_tool(setup, tmp_path, monkeypatch):
    _, record, job = setup
    media = tmp_path / "talk.opus"
    media.write_bytes(b"audio")
    record.update(attempts=1, lang="en", gaps=[], error=None, source={"kind": "file", "ref": str(media)})
    monkeypatch.setattr(Job, "run", no_tool_runs)

    def no_headroom(self):
        raise Failure("no_headroom", "memory pressure level 2 (1 is normal)")

    monkeypatch.setattr(Job, "wait_for_headroom", no_headroom)
    with pytest.raises(Failure, match="no_headroom"):
        _pipeline(job, Source("abc", "file", str(media)))


def test_each_chunk_waits_for_headroom_before_its_audio_is_cut(tmp_path, monkeypatch):
    _, record = whisper_tools(tmp_path, with_hebrew=False)
    record.chunks.mkdir()
    record.update(state="running", attempts=1, lang="en", gaps=[], source={"kind": "file", "ref": str(MEDIA)})
    order = []

    def run(self, cmd, log, **_):
        order.append(log.name)
        if log.name == "whisper":
            (record.scratch / "chunk.json").write_text(json.dumps({"result": {"language": "en"}, "transcription": []}))
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: order.append("headroom"))
    transcribe(Job(record, time.monotonic() + 60, -1), MEDIA, 1210.0, "en")
    assert order == ["headroom", "ffmpeg", "whisper", "headroom", "ffmpeg", "whisper"]


def test_a_job_caps_a_full_scratch_folder_before_its_work(setup, tmp_path, monkeypatch):
    settings, record, job = setup
    other = settings.scratch / "other"
    other.mkdir()
    with (other / "media.m4a").open("wb") as sparse:
        sparse.truncate(settings.scratch_cap_gb * GB + 1)
    fake_chunk(monkeypatch, [])
    run_pipeline(job, tmp_path, monkeypatch, 50.0, has_audio=True)
    assert record.status()["state"] == "done"
    assert not other.exists()


def on_the_mac(tmp_path, record, role="speech"):
    mine = tmp_path / "mine.bin"
    mine.touch()
    models.save_pins(record.settings, str(mine), pins.local(mine, EMPTY_SHA256, 0))
    record.settings = replace(record.settings, **{pins.setting(role): str(mine)})
    return mine


@pytest.mark.parametrize(
    "role, bytes_now, mine, fix",
    [
        ("speech", None, False, "setup"),
        ("speech", b"changed", False, "setup"),
        ("speech", b"changed", True, "setup --speech-model {mine}"),
        ("hebrew_speech", None, True, "setup --hebrew-speech-model default"),
    ],
)
def test_a_chunk_with_a_model_not_set_up_or_changed_since_fails_before_any_tool_runs(
    tmp_path, monkeypatch, role, bytes_now, mine, fix
):
    settings, record = whisper_tools(tmp_path, with_hebrew=role == "hebrew_speech")
    model = on_the_mac(tmp_path, record, role) if mine else model_file(settings, role)
    fix = f"{machine.command()} {fix.format(mine=model)}"
    if bytes_now is None:
        model.unlink()
        said = f"{model} is missing, run `{fix}`"
    else:
        model.write_bytes(bytes_now)
        said = f"{model.name} changed since setup pinned it, run `{fix}`"
    monkeypatch.setattr(Job, "run", no_tool_runs)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    with pytest.raises(Failure) as caught:
        whisper_chunk(Job(record, time.monotonic() + 60, -1), MEDIA, record.scratch, 0.0, 10.0, "en")
    assert (caught.value.reason, caught.value.detail) == ("not_set_up", said)


@pytest.mark.parametrize("mine", [False, True])
def test_a_switched_model_that_fails_a_read_is_named_with_the_way_back_to_the_default(tmp_path, monkeypatch, mine):
    _, record = whisper_tools(tmp_path, with_hebrew=False)
    if mine:
        on_the_mac(tmp_path, record)

    def run(self, cmd, log, **_):
        if log.name == "whisper":
            raise Failure("memory", "whisper-cli reached 3400 MB, limit 3000 MB")
        return Result(0, "", "", 0)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    with pytest.raises(Failure) as caught:
        whisper_chunk(Job(record, time.monotonic() + 60, -1), MEDIA, record.scratch, 0.0, 10.0, "en")
    said = "whisper-cli reached 3400 MB, limit 3000 MB"
    if mine:
        back = f"`{machine.command()} setup --speech-model default` goes back to the default"
        said = f"speech_model mine.bin@{EMPTY_SHA256[:8]}, {back}: {said}"
    assert caught.value.detail == said


def test_a_lower_max_duration_refuses_a_link_that_says_it_lasts_longer(setup, monkeypatch):
    _, record, job = setup
    record.settings = replace(record.settings, max_duration_s=3600)
    link = "https://example.com/long"
    record.update(attempts=1, lang=None, gaps=[], error=None, source={"kind": "url", "ref": link})
    monkeypatch.setattr("unreel.fetch._extract", lambda *_: {"title": "long", "duration": 3601.0})
    monkeypatch.setattr("unreel.job.fetch.media", lambda *_: pytest.fail("downloaded the media"))
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    with pytest.raises(Failure) as caught:
        _pipeline(job, Source("abc", "url", link))
    assert (caught.value.reason, caught.value.detail) == ("too_large", "the link says it lasts 3601 s, over 3600 s")


def test_whisper_runs_on_as_many_threads_as_the_setting_says(tmp_path, monkeypatch):
    settings, record = whisper_tools(tmp_path, with_hebrew=False)
    record.settings = replace(settings, whisper_threads=6)
    threads = []

    def run(self, cmd, log, **_):
        if log.name == "whisper":
            threads.append(cmd[cmd.index("-t") + 1])
            heard = {"offsets": {"from": 1000, "to": 2000}, "text": " hello", "tokens": [{"text": "hello", "p": 0.9}]}
            written = {"result": {"language": "en"}, "transcription": [heard]}
            (record.scratch / "chunk.json").write_text(json.dumps(written))
        return Result(0, "", "total duration of speech segments: 1.0 seconds\n", 0)

    monkeypatch.setattr(Job, "run", run)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    whisper_chunk(Job(record, time.monotonic() + 60, -1), MEDIA, record.scratch, 0.0, 10.0, "en")
    assert threads == ["6"]


@pytest.mark.parametrize("stream", ["audio", "video"])
def test_a_file_that_says_it_lasts_13_h_fails_as_too_large(home, tmp_path, stream):
    crafted = tmp_path / "crafted.mp4"
    crafted.write_text(
        json.dumps({**MADE, "duration": 46800.0, "audio": stream == "audio", "video": stream == "video"})
    )
    got = home.unreel(str(crafted), "--wait", str(WAIT_S), code=1)
    assert (got["error"]["reason"], got["error"]["detail"]) == (
        "too_large",
        "crafted.mp4 says it lasts 46800 s, over 43200 s",
    )
    assert home.models_asked() == []


@pytest.mark.parametrize("given, asked", [(None, [{"model": GENERAL, "lang": "auto"}]), ("he", [])])
def test_with_hebrew_off_hebrew_speech_fails_and_keeps_nothing_the_english_model_heard(home, given, asked):
    got = home.unreel(
        home.talk(MADE["said"], lang="he"), *(["--lang", given] if given else []), "--wait", str(WAIT_S), code=1
    )
    assert (got["error"]["reason"], got["error"]["detail"]) == (
        "not_set_up",
        f"the speech is Hebrew and Hebrew is off: run `{machine.command()} setup --with-hebrew`, then read it again",
    )
    assert home.models_asked() == asked
    assert list(Record(home.settings, got["id"]).chunks.glob("*.json")) == []


@pytest.mark.parametrize(
    "given, spoken, asked",
    [
        (None, "en", [{"model": GENERAL, "lang": "auto"}]),
        ("he", "he", [{"model": HEBREW, "lang": "he"}]),
    ],
)
def test_with_hebrew_on_only_speech_heard_as_hebrew_is_heard_again_on_the_hebrew_model(home, given, spoken, asked):
    model_file(home.settings, "hebrew_speech").parent.mkdir(parents=True)
    model_file(home.settings, "hebrew_speech").touch()
    home.set(with_hebrew=True)
    shown = home.read(home.talk(MADE["said"], lang=spoken), *(["--lang", given] if given else []))
    assert home.models_asked() == asked
    assert shown["metadata"]["transcript"]["langs"] == [spoken]


@pytest.mark.parametrize("video", [False, True])
@pytest.mark.parametrize("of_an_article", [False, True])
def test_a_post_of_an_x_article_says_the_rest_of_the_article_needs_a_login(setup, monkeypatch, video, of_an_article):
    _, record, job = setup
    link = "https://x.com/i/status/1"
    record.update(attempts=1, lang=None, gaps=[], error=None, source={"kind": "url", "ref": link})
    found: dict[str, object] = {"extractor": "twitter", "webpage_url": link, "title": "Write - a post"}
    if video:
        found |= {"formats": [{"url": "https://video.twimg.com/v.mp4"}], "duration": 12.0}
    if of_an_article:
        found["unreel_x_article"] = True
    monkeypatch.setattr("unreel.job.fetch.info", lambda *_: found)
    monkeypatch.setattr("unreel.job._captions_or_media", lambda *_: None)
    monkeypatch.setattr("unreel.job.screen.stage", lambda *_, **__: pytest.fail("the words are written"))
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    with pytest.raises(pytest.fail.Exception, match="the words are written"):
        _pipeline(job, Source("abc", "url", link))
    cut = "an X Article is read only to its title, opening and cover: the rest needs a login"
    assert (cut in record.status()["gaps"]) == of_an_article


POST = "https://www.instagram.com/p/AAAAAAAAAAA/"
STILL: dict[str, object] = {}
PLAYED = {"formats": [{"vcodec": "h264"}]}
UNPLAYED = {"duration": 6.0}


def read_post(setup, monkeypatch, entries, has_audio):
    _, record, job = setup
    record.update(attempts=1, lang=None, gaps=[], error=None, source={"kind": "url", "ref": POST})
    found = {"_type": "playlist", "webpage_url": POST, "entries": entries}
    monkeypatch.setattr("unreel.job.fetch.info", lambda *_: found)
    downloaded = []

    def media(job, scratch, choice, item):
        downloaded.append(item)
        file = scratch / f"media-{item}.mp4"
        file.write_bytes(b"video")
        return file

    monkeypatch.setattr("unreel.job.fetch.media", media)
    monkeypatch.setattr("unreel.model.words.probe", lambda *_: Probe(150.0, has_audio=has_audio, has_video=True))
    monkeypatch.setattr(
        "unreel.model.words.whisper_chunk",
        lambda job, media, work, start, end, *_: heard([{"start": start, "end": end, "text": media.stem}]),
    )

    def stage(*_, **__):
        record.screen_file.write_text("")
        return {}

    monkeypatch.setattr("unreel.job.screen.stage", stage)
    monkeypatch.setattr(Job, "wait_for_headroom", lambda self: None)
    _pipeline(job, Source("abc", "url", POST))
    status = record.status()
    gaps = [gap for gap in status["gaps"] if not gap.startswith("suspect")]
    return downloaded, gaps, read_jsonl(record.transcript_file), status["state"]


def test_each_video_of_a_carousel_is_heard_each_line_and_chunk_at_its_item(setup, monkeypatch):
    downloaded, gaps, said, state = read_post(setup, monkeypatch, [STILL, PLAYED, PLAYED, UNPLAYED], has_audio=True)
    assert (state, downloaded) == ("done", [2, 3])
    assert gaps == ["no audio track: the videos of a carousel are not heard, only their covers read: item 4"]
    assert [(line["item"], line["start"], line["text"]) for line in said] == [
        (2, 0.0, "media-2"),
        (2, 100.0, "media-2"),
        (3, 0.0, "media-3"),
        (3, 100.0, "media-3"),
    ]
    logged = [json.loads(line) for line in setup[1].events.record_file.read_text().splitlines()]
    assert [e["file"] for e in logged if e["event"] == "media_saved"] == ["media-2.mp4", "media-3.mp4"]
    assert [(e["item"], e["index"]) for e in logged if e["event"] == "chunk"] == [(2, 0), (2, 1), (3, 0), (3, 1)]


@pytest.mark.parametrize(
    "entries, has_audio, gaps",
    [
        ([STILL, STILL], True, ["no audio track: a post with no video"]),
        ([STILL, PLAYED], False, ["no audio track: the video of item 2"]),
    ],
)
def test_a_post_with_nothing_to_hear_is_done_and_says_why(setup, monkeypatch, entries, has_audio, gaps):
    _, said_gaps, said, state = read_post(setup, monkeypatch, entries, has_audio)
    assert (state, said_gaps, said) == ("done", gaps, [])


def test_a_videos_lines_name_no_item(setup, monkeypatch):
    _, record, job = setup
    fake_chunk(monkeypatch, [])
    transcribe(job, MEDIA, 150.0, "he")
    assert [sorted(line) for chunk in load_chunks(record) for line in chunk["lines"]] == [["end", "start", "text"]] * 2


def test_a_later_chunk_hands_on_the_language_the_first_chunk_heard(setup, monkeypatch):
    _, _, job = setup
    known: list[str] = []
    handed = []

    def run(job, media, work, start, end, lang, language_known):
        handed.append(language_known is not None)
        return heard([])

    monkeypatch.setattr("unreel.model.words.whisper_chunk", run)
    transcribe(job, MEDIA, 250.0, None, known.append)
    assert (known, handed) == (["he", "he"], [True, False, False])
