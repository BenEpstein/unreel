import hashlib
import ipaddress
import json
import os
import re
import textwrap
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Final, Literal, NamedTuple

from .model import limits, pins
from .source import is_url

DEFAULT_FILE = Path("~/.config/unreel/settings.toml")
OCR_SOURCE = Path(__file__).with_name("model") / "ocr.swift"
OCR_BUILD = hashlib.sha256(OCR_SOURCE.read_bytes()).hexdigest()
HEARTBEAT_S = 30
NICENESS = 10
INSTAGRAM_GAP_TESTED_S = 15
MOST_TOKENS = 20_000
MOST_PICTURES = 20
MOST_CALLS_RUNNING = 5
FOREVER: Final = "forever"
ALSO_TAKES = {"keep_days": FOREVER}
FIXED = {
    "chunk_seconds": (limits.CHUNK_SECONDS, "a half done record resumes only on the chunks it started with"),
    "heartbeat_s": (HEARTBEAT_S, "status and the skills read a heartbeat's age against it"),
    "niceness": (NICENESS, "a job runs at low priority so the Mac stays usable"),
    "mcp_answer_tokens": (
        MOST_TOKENS,
        "an MCP answer over about this many tokens is refused, naming a part to ask for: it fits an agent's context",
    ),
    "mcp_answer_pictures": (
        MOST_PICTURES,
        "an MCP call asking for more pictures is refused, so it fits an agent's context",
    ),
    "pdf_max_pages": (
        limits.PDF_MAX_PAGES,
        "a longer PDF fails as too_large, so one read cannot hold the Mac for hours",
    ),
    "pdf_max_characters": (
        limits.PDF_MAX_CHARACTERS,
        "a PDF with more text fails as too_large, so one read cannot hold the Mac for hours",
    ),
    "mcp_calls_per_device": (
        MOST_CALLS_RUNNING,
        "MCP calls of one device or cloud client running at once over the door: a stolen token cannot crowd memory",
    ),
}


class Bound(NamedTuple):
    text: str
    ok: Callable[[Any], bool]


def at_least(lowest: int) -> Bound:
    return Bound(f"{lowest} or more", lambda v: v >= lowest)


def _size(v: str) -> bool:
    from yt_dlp.utils import parse_bytes

    return bool(parse_bytes(v))


# The Funnel node reads these with Go's netip.ParsePrefix: no bare address, mask, leading zero or IPv6 zone.
PREFIX = re.compile(r"[^/%]+/(0|[1-9][0-9]*)")


def _networks(v: str) -> bool:
    try:
        return all(PREFIX.fullmatch(net) and ipaddress.ip_network(net) for net in v.split())
    except ValueError:
        return False


FOLDER = Bound("a folder, a full path or one that starts with ~", lambda v: v.startswith(("/", "~")))
SWITCH = Bound("true or false", lambda v: True)
MODEL = Bound("a Hugging Face address owner/repo/file, @revision optional, or a full path", pins.is_model)
SCREEN_MODEL = Bound(f"{pins.VISION}, {MODEL.text}", lambda v: v == pins.VISION or pins.is_model(v))
HEBREW_SCREEN_MODEL = Bound(f"{MODEL.text}: {pins.VISION} has no Hebrew", pins.is_model)
SET_BY_SETUP = {pins.setting(role): pins.flag(role) for role in pins.ROLES}
MAC_MEMORY = Bound("1 to this Mac's memory", lambda v: 1 <= v <= mac_memory_mb())


class Rule(NamedTuple):
    bound: Bound
    meaning: str


RULES = {
    "library": Rule(FOLDER, "where the records are: another disk, or a test library"),
    "tools": Rule(
        FOLDER, "where setup puts the tools and models. The turn stays in ~/.local/share/unreel, one job a Mac"
    ),
    "max_duration_s": Rule(at_least(1), "a source that says it lasts longer fails as too_large"),
    "memory_limit_mb": Rule(
        MAC_MEMORY,
        "the most memory one tool may use, or an English video's words and screen together. A tripwire that "
        "reserves nothing. Keep it well over Whisper's peak, about 2,200 MB",
    ),
    "min_free_disk_gb": Rule(
        at_least(0), "a job waits while free disk is under it. Keep it over max_download plus scratch_cap_gb"
    ),
    "disk_wait_s": Rule(
        at_least(0),
        "the longest one wait of a job for free disk over min_free_disk_gb, then it fails as no_headroom. It waits "
        "holding the turn, and free disk seldom comes back by itself",
    ),
    "job_time_limit_s": Rule(at_least(1), "the longest a job may run once it has its turn, waiting for headroom too"),
    "max_waiting": Rule(
        at_least(1), "while this many jobs wait their turn, a request that would start one more is refused"
    ),
    "max_waiting_per_device": Rule(
        Bound("1 to 20", lambda v: 1 <= v <= 20),
        "while this many jobs of one device or cloud client wait, a read from it over the door that would start one "
        "more is refused. All Grok Bots of an account are one device",
    ),
    "site_block_s": Rule(
        at_least(1), "how long a site that blocked the Mac is left alone. The one real block lasted 42 to 69 minutes"
    ),
    "scratch_cap_gb": Rule(at_least(1), "the most the scratch folder may hold"),
    "max_download": Rule(
        Bound("a size above zero, like 2G", _size),
        "a bigger download fails as too_large, and a bigger video is not read for screen text",
    ),
    "download_window_s": Rule(
        at_least(1), "a download must bring download_min_kb_s in every window this long, or stop as fetch_error"
    ),
    "download_min_kb_s": Rule(at_least(1), "the slowest download that goes on: lower it on a slow connection"),
    "instagram_gap_s": Rule(
        Bound(f"{INSTAGRAM_GAP_TESTED_S} or more, 0 or more written in the file by hand", lambda v: v >= 0),
        "the least time between two Instagram requests on this Mac. Lower risks a block of the whole home connection",
    ),
    "control_reel": Rule(Bound("an http link", is_url), "a reel known to work, to tell a block from a dead reel"),
    "whisper_threads": Rule(at_least(1), "Whisper's CPU threads. 4 is the fast cores of a base M chip"),
    "screen_every_s": Rule(at_least(1), "a frame every this many seconds"),
    "screen_long_every_s": Rule(at_least(1), "a frame every this many seconds in a long video"),
    "screen_long_from_s": Rule(at_least(0), "a video this long or longer is long"),
    "screen_max_side": Rule(
        at_least(2), "the longest side in pixels of the video downloaded and of each frame: smaller reads worse"
    ),
    "with_hebrew": Rule(
        SWITCH,
        "Hebrew speech and Surya on. setup --with-hebrew saves it and fetches them. Off, Hebrew speech fails as "
        "not_set_up",
    ),
    "speech_model": Rule(
        MODEL,
        "the Whisper model that hears speech and detects its language, which routes Hebrew. A Hugging Face file, "
        "pinned at the repo's newest commit when no @revision is named, or the full path of a model file on this "
        "Mac. Only `setup --speech-model` changes it, and `default` goes back. The default is the known good one, "
        "measured by the benchmark and the check: any other is your choice, unmeasured",
    ),
    "hebrew_speech_model": Rule(
        MODEL,
        "the Whisper model that hears Hebrew speech, with Hebrew on. Only `setup --hebrew-speech-model` changes it, "
        "and `default` goes back. The default is the known good one, measured by the benchmark and the check: any "
        "other is your choice, unmeasured",
    ),
    "screen_model": Rule(
        SCREEN_MODEL,
        f"what reads the text on an English screen: {pins.VISION}, or a Surya model that reads after the words while "
        "Vision still reads every frame first. Only `setup --screen-model` changes it, and `default` goes back. The "
        "default is the known good one, measured by the benchmark and the check: any other is your choice, unmeasured",
    ),
    "hebrew_screen_model": Rule(
        HEBREW_SCREEN_MODEL,
        "the Surya model that reads Hebrew on screen, with Hebrew on. Only `setup --hebrew-screen-model` changes it, "
        "and `default` goes back. The default is the known good one, measured by the benchmark and the check: any "
        "other is your choice, unmeasured",
    ),
    "keep_pictures": Rule(SWITCH, "keep the slides as pictures on the record"),
    "pictures_cap": Rule(at_least(1), "the most pictures a record keeps, thinned evenly"),
    "keep_days": Rule(
        Bound(f"1 or more, or {FOREVER}", lambda v: v == FOREVER or v >= 1),
        "the library is a cache: a record not read for this many days loses its text, pictures, metadata and flags "
        "at the start of the next job, and keeps its history. A record from before keep_days counts from the first "
        f"job that sees it. {FOREVER} keeps every record",
    ),
    "screen_model_memory_limit_mb": Rule(
        MAC_MEMORY,
        "a screen model's own memory limit, Surya's by default. Keep it over its peak, about 2,500 MB for the default "
        "at 2 frames at once",
    ),
    "screen_model_frame_limit_s": Rule(at_least(1), "the most time a screen model may take on one frame"),
    "screen_model_startup_limit_s": Rule(at_least(1), "the most time a screen model's server may take to start"),
    "screen_model_frames_at_once": Rule(
        Bound("1 to 4", lambda v: 1 <= v <= 4),
        "frames a screen model reads at once. Each one more costs the default about 270 MB, at 3 some lines read "
        "differently, and the speed of 3 and 4 is not measured",
    ),
    "funnel_from": Rule(
        Bound("networks split by spaces, like 160.79.104.0/21, or none", _networks),
        "the addresses the Funnel node lets in: claude.ai's. A token is the lock. Empty lets no one in, "
        "0.0.0.0/0 ::/0 everyone. Run setup after a change",
    ),
}


@dataclass(frozen=True)
class Settings:
    library: Path = Path("~/.local/share/unreel/library")
    tools: Path = Path("~/.local/share/unreel")
    max_duration_s: int = 12 * 3600
    memory_limit_mb: int = limits.MEMORY_LIMIT_MB
    min_free_disk_gb: int = 20
    disk_wait_s: int = 600
    job_time_limit_s: int = 3600
    max_waiting: int = 20
    max_waiting_per_device: int = 15
    site_block_s: int = 3600
    scratch_cap_gb: int = 5
    max_download: str = "2G"
    download_window_s: int = 120
    download_min_kb_s: int = 50
    instagram_gap_s: int = 15
    control_reel: str = "https://www.instagram.com/reel/DRIwnlcko1Y/"
    whisper_threads: int = limits.WHISPER_THREADS
    screen_every_s: int = limits.SCREEN_EVERY_S
    screen_long_every_s: int = limits.SCREEN_LONG_EVERY_S
    screen_long_from_s: int = limits.SCREEN_LONG_FROM_S
    screen_max_side: int = limits.SCREEN_MAX_SIDE
    with_hebrew: bool = False
    speech_model: str = pins.default("speech")
    hebrew_speech_model: str = pins.default("hebrew_speech")
    screen_model: str = pins.default("screen")
    hebrew_screen_model: str = pins.default("hebrew_screen")
    keep_pictures: bool = True
    pictures_cap: int = 200
    keep_days: int | Literal["forever"] = 30
    screen_model_memory_limit_mb: int = limits.SCREEN_MODEL_MEMORY_LIMIT_MB
    screen_model_frame_limit_s: int = limits.SCREEN_MODEL_FRAME_LIMIT_S
    screen_model_startup_limit_s: int = limits.SCREEN_MODEL_STARTUP_LIMIT_S
    screen_model_frames_at_once: int = limits.SCREEN_MODEL_FRAMES_AT_ONCE
    # Anthropic's published outbound ranges: https://platform.claude.com/docs/en/api/ip-addresses
    funnel_from: str = "160.79.104.0/21 153.61.208.0/20"

    def __post_init__(self) -> None:
        for name in ("library", "tools"):
            object.__setattr__(self, name, Path(getattr(self, name)).expanduser())

    @property
    def scratch(self) -> Path:
        return self.library / ".scratch"

    @property
    def library_log(self) -> Path:
        return self.library / "library.jsonl"

    @property
    def flags_file(self) -> Path:
        return self.library / "flags.jsonl"

    @property
    def flags_lock(self) -> Path:
        return self.library / ".flags.lock"

    @property
    def benchmark(self) -> Path:
        return self.tools / "bench"

    @property
    def benchmark_library(self) -> Path:
        return self.benchmark / "library"

    @property
    def ffmpeg_dir(self) -> Path:
        return self.tools / "bin"

    @property
    def ffmpeg(self) -> Path:
        return self.ffmpeg_dir / "ffmpeg"

    @property
    def ffprobe(self) -> Path:
        return self.ffmpeg_dir / "ffprobe"

    @property
    def whisper_cli(self) -> Path:
        return self.ffmpeg_dir / "whisper-cli"

    @property
    def llama_server(self) -> Path:
        return self.tools / "llama-server" / "llama-server"

    @property
    def ocr_builds(self) -> Path:
        return self.tools / "ocr"

    @property
    def ocr_tool(self) -> Path:
        return self.ocr_builds / OCR_BUILD / "unreel-ocr"

    @property
    def models(self) -> Path:
        return self.tools / "models"


def as_toml(values: dict[str, Any]) -> str:
    return "".join(f"{name} = {json.dumps(value)}\n" for name, value in values.items())


def file() -> Path:
    named = os.environ.get("UNREEL_SETTINGS")
    if named and not Path(named).exists():
        raise SystemExit(f"UNREEL_SETTINGS points to a missing file: {named}")
    return Path(named) if named else DEFAULT_FILE.expanduser()


def load() -> Settings:
    return _read(file())


def live() -> Settings:
    return _read(DEFAULT_FILE.expanduser())


def mac_memory_mb() -> int:
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)


def types() -> dict[str, type[Any]]:
    return {f.name: type(f.default) for f in fields(Settings)}


def bounds(name: str) -> str:
    return RULES[name].bound.text


def as_json(value: Any) -> Any:
    return str(value) if isinstance(value, Path) else value


def changed(settings: Settings) -> dict[str, Any]:
    defaults = Settings()
    return {
        f.name: as_json(getattr(settings, f.name))
        for f in fields(Settings)
        if getattr(settings, f.name) != getattr(defaults, f.name)
    }


def described() -> str:
    every = [
        f"  {f.name} = {json.dumps(as_json(f.default))}  ({bounds(f.name)})\n"
        + textwrap.fill(
            RULES[f.name].meaning, 100, initial_indent=" " * 6, subsequent_indent=" " * 6, break_on_hyphens=False
        )
        for f in fields(Settings)
    ]
    fixed = [
        f"  {name} = {value}\n" + textwrap.fill(why, 100, initial_indent=" " * 6, subsequent_indent=" " * 6)
        for name, (value, why) in FIXED.items()
    ]
    return "\n".join(
        [
            f"unreel reads {DEFAULT_FILE}, or the file UNREEL_SETTINGS names. A job reads it when it starts.",
            "The defaults are measured on a 16 GB Mac mini shared with a VM. On a bigger Mac nothing needs raising:",
            "a tool's peak depends on its model, not the Mac.",
            "",
            "Every setting, its default, bounds and meaning:",
            *every,
            "",
            "Fixed on purpose. A PR changes them, and a settings file that names one is refused:",
            *fixed,
            "",
            "The languages he and en, Whisper's decoding and headroom are fixed in the code too, and measured on the",
            "default models only.",
        ]
    )


def show() -> dict[str, Any]:
    path = file()
    text = path.read_text() if path.exists() else ""
    named, settings, defaults = tomllib.loads(text), _parse(text, path), Settings()
    return {
        "file": str(path),
        "mac_memory_mb": mac_memory_mb(),
        "settings": {
            f.name: {
                "value": as_json(getattr(settings, f.name)),
                "default": as_json(getattr(defaults, f.name)),
                "bounds": bounds(f.name),
                "meaning": RULES[f.name].meaning,
                "source": "file" if f.name in named else "default",
            }
            for f in fields(Settings)
        },
        "fixed": {name: {"value": value, "why": why} for name, (value, why) in FIXED.items()},
    }


def set_value(name: str, text: str) -> dict[str, Any]:
    _refuse_unknown([name], "unreel settings set")
    if name in SET_BY_SETUP:
        raise SystemExit(
            f"{name} is changed only by `unreel setup {SET_BY_SETUP[name]} <model>`, which fetches the model and "
            "checks it first"
        )
    kind = types()[name]
    value: Any = text
    if kind is int and text != ALSO_TAKES.get(name):
        try:
            value = int(text)
        except ValueError:
            word = f" or {ALSO_TAKES[name]}" if name in ALSO_TAKES else ""
            raise SystemExit(f"{name} must be a whole number{word}, got {text!r}") from None
    elif kind is bool:
        if text not in ("true", "false"):
            raise SystemExit(f"{name} must be true or false, got {text!r}")
        value = text == "true"
    if name == "instagram_gap_s" and 0 <= value < INSTAGRAM_GAP_TESTED_S:
        raise SystemExit(
            f"instagram_gap_s {value} is under the tested {INSTAGRAM_GAP_TESTED_S} s: Instagram blocks a fast logged "
            "out reader, and the block falls on the whole home connection for hours. Set 15 or more"
        )
    [said] = save({name: value})
    return said


def save(values: dict[str, Any]) -> list[dict[str, Any]]:
    path = file()
    before = path.read_text() if path.exists() else ""
    old, after = tomllib.loads(before), before
    for name, value in values.items():
        if value is None:
            after = re.sub(rf"(?m)^{name}\s*=.*\n?", "", after)
            if name in tomllib.loads(after):
                raise SystemExit(f"{path}: could not remove {name}, remove it there by hand")
            continue
        line = f"{name} = {json.dumps(value, ensure_ascii=False)}"
        if name in tomllib.loads(after):
            after = re.sub(rf"(?m)^{name}\s*=.*$", line.replace("\\", "\\\\"), after)
        else:
            after = after + ("\n" if after and not after.endswith("\n") else "") + line + "\n"
        try:
            saved = tomllib.loads(after).get(name)
        except tomllib.TOMLDecodeError:
            saved = None
        if saved != value:
            raise SystemExit(f"{path}: could not save {line}, write it there by hand")
    new = _parse(after, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    written = path.with_name(path.name + ".tmp")
    written.write_text(after)
    written.replace(path)
    return [
        {
            "set": name,
            "old": as_json(old.get(name, getattr(Settings(), name))),
            "new": as_json(getattr(new, name)),
            "file": str(path),
        }
        for name in values
    ]


def _refuse_unknown(names: list[str], where: str) -> None:
    for name in names:
        if name in FIXED:
            value, why = FIXED[name]
            raise SystemExit(f"{where}: {name} is fixed at {value}: {why}. Remove it")
    unknown = sorted(set(names) - set(types()))
    if unknown:
        raise SystemExit(f"{where}: unknown settings {unknown}. Known: {sorted(types())}")


def _read(path: Path) -> Settings:
    return _parse(path.read_text(), path) if path.exists() else Settings()


def _parse(text: str, path: Path) -> Settings:
    values = tomllib.loads(text)
    known = types()
    _refuse_unknown(list(values), str(path))
    for name, value in values.items():
        wanted = str if issubclass(known[name], Path) else known[name]
        if type(value) is not wanted and value != ALSO_TAKES.get(name):
            raise SystemExit(f"{path}: {name} must be {wanted.__name__}, got {value!r}")
        if not RULES[name].bound.ok(value):
            here = f", {mac_memory_mb()} MB here" if RULES[name].bound is MAC_MEMORY else ""
            raise SystemExit(f"{path}: {name} must be {bounds(name)}{here}, got {value!r}")
    return Settings(**values)
