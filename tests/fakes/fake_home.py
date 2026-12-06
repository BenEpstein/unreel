"""A home of its own for the real `unreel` command in a fast test: fake tools and models, its settings, its library, its
turn, and yt-dlp's answers replayed from a recording."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import tool
import ytdlp
from program import program
from tool import Made

from unreel.model import pins
from unreel.settings import Settings

FAKES = Path(__file__).parent
WAIT_S = 60
# A request of a process that keeps the environment's proxy goes to port 9, where nothing answers. yt-dlp's process
# drops the proxy, and its fake makes no request.
PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
NO_PROXY = "http://127.0.0.1:9"
GENERAL = pins.DEFAULTS["speech"].path
HEBREW = pins.DEFAULTS["hebrew_speech"].path
MADE: Made = {
    "duration": 6.0,
    "video": True,
    "audio": True,
    "lang": "en",
    "said": [(0.5, 2.5, "the orange kettle sings"), (3.0, 5.0, "and the blue elephants dance")],
    "screen": [(0.0, 100.0, "QUARTERLY REPORT 4729")],
}


class Home:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        tools = folder / ".local" / "share" / "unreel"
        self.settings = settings = Settings(tools=tools, library=tools / "library")
        for wrapper, name in [
            (settings.ffprobe, "ffprobe"),
            (settings.ffmpeg, "ffmpeg"),
            (settings.whisper_cli, "whisper-cli"),
            (settings.ocr_tool, "unreel-ocr"),
        ]:
            wrapper.parent.mkdir(parents=True, exist_ok=True)
            program(wrapper, f"import sys, tool\ntool.run({name!r}, sys.argv[1:])\n")
        for pin in (pins.DEFAULTS["speech"], pins.VAD):
            pin.at(settings.models).file.parent.mkdir(parents=True)
            pin.at(settings.models).file.touch()
        (folder / ".config" / "unreel").mkdir(parents=True)
        (folder / ".config" / "unreel" / "settings.toml").write_text("min_free_disk_gb = 0\ninstagram_gap_s = 0\n")
        self.make(MADE)
        self.replay([])

    def set(self, **values: int | bool | str) -> None:
        with (self.folder / ".config" / "unreel" / "settings.toml").open("a") as file:
            file.writelines(f"{key} = {json.dumps(value)}\n" for key, value in values.items())

    def replay(self, answers: list[dict[str, Any]]) -> None:
        (self.folder / ytdlp.ANSWERS).write_text(json.dumps(answers))

    def unread(self) -> list[dict[str, Any]]:
        left: list[dict[str, Any]] = json.loads((self.folder / ytdlp.ANSWERS).read_text())
        return left

    def env(self) -> dict[str, str]:
        env = {name: value for name, value in os.environ.items() if name != "UNREEL_SETTINGS"}
        return env | {"HOME": str(self.folder), "PYTHONPATH": str(FAKES)} | dict.fromkeys(PROXIES, NO_PROXY)

    def _run(self, args: tuple[str, ...], code: int) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [sys.executable, "-m", "unreel", *args], env=self.env(), capture_output=True, text=True, timeout=WAIT_S + 30
        )
        assert done.returncode == code, done.stdout + done.stderr
        return done

    def unreel(self, *args: str, code: int = 0) -> dict[str, Any]:
        shown: dict[str, Any] = json.loads(self._run(args, code).stdout)
        return shown

    def refused(self, *args: str) -> str:
        done = self._run(args, 1)
        assert done.stdout == ""
        return done.stderr.strip()

    def log(self, id: str, event: str) -> list[dict[str, Any]]:
        rows = [json.loads(line) for line in self._run(("log", id), 0).stdout.splitlines()]
        return [row for row in rows if row["event"] == event]

    def make(self, media: Made) -> None:
        (self.folder / ytdlp.MEDIA).write_text(json.dumps(media))

    def talk(self, said: list[tuple[float, float, str]], lang: str = "en") -> str:
        talk = self.folder.parent / "talk.m4a"
        talk.write_text(json.dumps({**MADE, "duration": said[-1][1] + 1, "video": False, "lang": lang, "said": said}))
        return str(talk)

    def read(self, target: str, *options: str, gaps: list[str] | None = None) -> dict[str, Any]:
        got = self.unreel(target, *options, "--wait", str(WAIT_S))
        assert (got["state"], got["error"], got["gaps"]) == ("done", None, gaps or []), got
        return self.unreel("show", got["id"])

    def odd(self, odd: dict[str, tool.Odd]) -> None:
        (self.folder / tool.ODD).write_text(json.dumps(odd))

    def release(self) -> None:
        (self.folder / tool.RELEASE).touch()

    def downloads(self) -> list[str]:
        """What each download was for, in order: `media` for the words, `video` for the screen, `captions`, `images`."""
        log = self.folder / ytdlp.DOWNLOADS
        return log.read_text().splitlines() if log.exists() else []

    def models_asked(self) -> list[dict[str, str]]:
        asked = self.folder / tool.ASKED
        return [json.loads(line) for line in asked.read_text().splitlines()] if asked.exists() else []


SAID = ["the orange kettle sings", "and the blue elephants dance"]
SHOWN = "QUARTERLY REPORT 4729"
