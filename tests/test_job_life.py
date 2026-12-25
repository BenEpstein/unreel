"""A job's life through the real `unreel` command: each way it fails, a failure read again, stop, the turn and the
waiting cap, a screen read again, and Hebrew found with no `--lang`."""

import json
import os
import signal
import time
from typing import Any

import pytest
import ytdlp
from fake_home import GENERAL, HEBREW, MADE, SAID, WAIT_S, Home

from unreel import machine
from unreel.model import pins
from unreel.store import Record, is_locked

YOUTUBE = ytdlp.recording("youtube-video")
X_VIDEO = ytdlp.recording("x-video")
CONTROL = ytdlp.recording("instagram-reel")
VIDEO_POST = ytdlp.recording("instagram-video-post")


@pytest.fixture
def talk(tmp_path):
    talk = tmp_path / "talk.mp4"
    talk.write_text(json.dumps(MADE))
    return str(talk)


def ytdlp_error(recording: dict[str, Any], reader: str, said: str) -> dict[str, Any]:
    """The answer yt-dlp gives in place of the recording's first."""
    read = recording["answers"][0]
    return {"link": read["link"], "out": "", "err": f"ERROR: [{reader}] {read['out']['id']}: {said}\n", "code": 1}


def failed(home: Home, target: str, *options: str) -> str:
    got = home.unreel(target, *options, "--wait", str(WAIT_S), code=1)
    assert got["state"] == "failed"
    reason: str = got["error"]["reason"]
    return reason


EMPTY = "Instagram sent an empty media response. Check if this post is accessible in your browser"


def test_a_reel_instagram_answers_empty_is_dead_while_the_control_reel_loads_and_read_again_when_sent_again(home):
    home.replay([ytdlp_error(VIDEO_POST, "Instagram", EMPTY), *CONTROL["answers"]])
    assert failed(home, VIDEO_POST["link"]) == "dead"
    assert home.unread() == []
    home.replay(VIDEO_POST["answers"])
    shown = home.read(VIDEO_POST["link"])
    assert [line["text"] for line in shown["transcript"]] == SAID


def test_a_reel_instagram_answers_empty_is_blocked_when_the_control_reel_fails_too(home):
    home.replay([ytdlp_error(VIDEO_POST, "Instagram", EMPTY), ytdlp_error(CONTROL, "Instagram", EMPTY)])
    assert failed(home, VIDEO_POST["link"]) == "blocked"
    assert home.unread() == []


# One answer judged by its site's words and one by the words of every site: test_fetch.py holds the whole table.
@pytest.mark.parametrize(
    "said, reason",
    [
        ("Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies", "blocked"),
        ("Video unavailable. This video has been removed by the uploader", "dead"),
    ],
)
def test_a_link_fails_for_the_reason_its_answer_names(home, said, reason):
    home.replay([ytdlp_error(YOUTUBE, "youtube", said)])
    assert failed(home, YOUTUBE["link"]) == reason


@pytest.mark.parametrize(
    "odd, settings, reason",
    [
        ({"ffprobe": "fails"}, {}, "unreadable_media"),
        ({"whisper-cli": "fails"}, {}, "whisper_error"),
        ({"unreel-ocr": "fails"}, {}, "ocr_error"),
        ({}, {"max_duration_s": 1}, "too_large"),
        ({"whisper-cli": "eats memory"}, {"memory_limit_mb": 300}, "memory"),
        ({"whisper-cli": "holds"}, {"job_time_limit_s": 1}, "timeout"),
    ],
)
def test_a_file_fails_for_the_reason_its_tools_or_settings_give(home, talk, odd, settings, reason):
    home.odd(odd)
    home.set(**settings)
    assert failed(home, talk, "--lang", "en") == reason


def test_stop_ends_the_job_and_it_says_stopped(home, talk):
    home.odd({"whisper-cli": "holds"})
    started = home.unreel(talk, "--lang", "en", "--wait", "1")
    assert started["state"] == "running"
    assert [(run["kind"], run["id"]) for run in home.unreel("stop")["ended"]] == [("job", started["id"])]
    shown = home.unreel("show", started["id"])
    assert (shown["state"], shown["error"]["reason"]) == ("failed", "stopped")


def test_a_job_and_a_waiting_job_killed_outright_say_crashed_to_show_and_status(home, talk, monkeypatch):
    monkeypatch.setattr("unreel.machine.FOLDER", home.settings.tools)
    home.odd({"whisper-cli": "holds"})
    runs = home.unreel(talk, "--lang", "en", "--wait", "0")
    deadline = time.monotonic() + WAIT_S
    while not (ahead := machine.alive_runs("job")):
        assert time.monotonic() < deadline, "the job never took the turn"
        time.sleep(0.05)
    waits = home.unreel(YOUTUBE["link"], "--wait", "0")
    behind = machine.alive_runs("waiting")
    assert [run["id"] for run in (*ahead, *behind)] == [runs["id"], waits["id"]]
    for run in (*behind, *ahead):
        os.kill(run["pid"], signal.SIGKILL)
    shown = home.unreel("show", runs["id"], "--wait", str(WAIT_S))
    assert (shown["state"], shown["error"]["reason"]) == ("failed", "crashed")
    # macOS can free a killed worker's locks after its death.
    deadline = time.monotonic() + WAIT_S
    while is_locked(Record(home.settings, waits["id"]).lock_file):
        assert time.monotonic() < deadline, "the killed waiting job still holds its record"
        time.sleep(0.05)
    status = home.unreel("status")
    assert (status["records"], status["failures"]) == ({"failed": 2}, {"crashed": 2})


def test_a_device_with_its_cap_of_jobs_waiting_is_refused_and_another_device_is_not(home, talk):
    home.set(max_waiting_per_device=1)
    home.odd({"whisper-cli": "holds"})
    assert home.unreel(talk, "--lang", "en", "--wait", "0")["state"] == "running"
    first, second = YOUTUBE["answers"][0]["link"], X_VIDEO["answers"][0]["link"]
    waits = home.unreel(first, "--device=laptop", "--wait", "0")
    said = home.refused(second, "--device=laptop", "--wait", "0")
    assert said.endswith("1 jobs from laptop wait their turn and max_waiting_per_device is 1. Send it again later")
    other = home.unreel(second, "--device=phone", "--wait", "0")
    assert [run["id"] for run in home.unreel("status")["waiting"]] == [waits["id"], other["id"]]


def test_a_second_job_waits_its_turn_a_third_past_the_cap_is_refused_and_the_first_two_finish(home, tmp_path):
    home.set(max_waiting=1)
    home.odd({"whisper-cli": "holds"})
    talks = []
    for n in range(3):
        talks.append(tmp_path / f"talk-{n}.mp4")
        talks[-1].write_text(json.dumps({**MADE, "screen": [(0.0, 100.0, f"SLIDE {n}")]}))
    first, second = (home.unreel(str(talk), "--lang", "en", "--wait", "1") for talk in talks[:2])
    assert (first["state"], second["state"]) == ("running", "running")
    assert [run["id"] for run in home.unreel("status")["waiting"]] == [second["id"]]
    assert "max_waiting is 1" in home.refused(str(talks[2]), "--lang", "en")
    home.release()
    for n, talk in enumerate(talks[:2]):
        shown = home.read(str(talk), "--lang", "en")
        assert {line["text"] for line in shown["screen_text"]} == {f"SLIDE {n}"}


def test_a_screen_read_again_downloads_only_the_video_and_keeps_the_words(home):
    home.replay(X_VIDEO["answers"])
    home.read(X_VIDEO["link"])
    home.make({**MADE, "said": [(0.5, 2.5, "words a second hearing would give")], "screen": [(0.0, 100.0, "NEW")]})
    home.replay(X_VIDEO["answers"])
    shown = home.read(X_VIDEO["link"], "--reread-screen")
    assert home.downloads() == ["media", "video", "video"]
    assert [line["text"] for line in shown["transcript"]] == SAID
    assert {line["text"] for line in shown["screen_text"]} == {"NEW"}


def test_hebrew_heard_with_no_lang_is_heard_again_by_the_hebrew_model(home, tmp_path):
    home.set(with_hebrew=True)
    hebrew = pins.DEFAULTS["hebrew_speech"].at(home.settings.models).file
    hebrew.parent.mkdir(parents=True)
    hebrew.touch()
    lecture = tmp_path / "lecture.m4a"
    lecture.write_text(json.dumps({**MADE, "video": False, "lang": "he"}))
    shown = home.read(str(lecture))
    assert [line["text"] for line in shown["transcript"]] == SAID
    assert home.models_asked() == [{"model": GENERAL, "lang": "auto"}, {"model": HEBREW, "lang": "he"}]
