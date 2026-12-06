"""Drive unreel the way a bot does, in a scratch library, and keep the proof. See SKILL.md.

Run it with the checkout's own Python, which holds unreel: `.venv/bin/python .claude/skills/verify/verify.py`.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple, NoReturn, get_args

import anyio
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image

from unreel import audit, cli, door, door_setup, funnel, machine
from unreel import settings as unreel_settings
from unreel.cli import COMMANDS
from unreel.machine import lower_priority_to, unwind_on_sigterm
from unreel.model import limits, models, pins
from unreel.model.guard import MB, Job, headroom_problem
from unreel.model.words import plan
from unreel.settings import Settings
from unreel.setup import installs
from unreel.source import SourceType, is_instagram, is_url, source_for
from unreel.store import Failure, Record, fold, read_json, read_jsonl

CHECKOUT = Path(__file__).resolve().parents[3]
UNREEL = CHECKOUT / ".venv" / "bin" / "unreel"
CARD = Path(__file__).resolve().parent / "card.swift"
FEATURES = Path(__file__).resolve().parent / "features"
PROOF_HOME = Path("~/.cache/unreel/verify").expanduser()
POINTER = PROOF_HOME / f"run-{hashlib.sha256(str(CHECKOUT).encode()).hexdigest()[:12]}.json"
INSTAGRAM_REQUESTS_PER_RUN = 3
SETTABLE = {"with_hebrew", "keep_pictures", "screen_model_memory_limit_mb", "keep_days"}
LOWER_ONLY = {"screen_model_memory_limit_mb"}
WAIT_EVERY_S = 30
FULL_FFMPEG_MISSING = "no ffmpeg on PATH: the media need a full one, such as Homebrew's. unreel's own only reads"
SERVER_UP_S = 10
ANOTHER_LOGIN = "someone-else@example.com"
TEST_NET_ADDRESS = "203.0.113.7"
BASE = os.environ.pop("UNREEL_SETTINGS", None)


class Media(NamedTuple):
    voice: str
    speech: str
    card: list[str]
    name: str
    chunks: int = 1


MEDIA = {
    "en-video": Media(
        "Samantha",
        "This is a test recording for the verification run. "
        "The orange kettle sits on the wooden table, next to seven green apples.",
        ["Blue elephants dance at noon", "Card number 4729"],
        "en-video.mp4",
    ),
    "he-video": Media(
        "Carmit",
        "שלום, זו הקלטת בדיקה. הספרייה העירונית נפתחת בשמונה בבוקר, והקפה במטבח כבר חם.",
        ["שלום עולם, בדיקת מסך", "Quarterly report 2026"],
        "he-video.mp4",
    ),
    "he-lecture": Media(
        "Carmit",
        " ".join(
            [
                "היום נדבר על מבני נתונים בסיסיים. מערך הוא רצף של תאים בזיכרון, וכל תא מכיל ערך אחד.",
                "כדי למצוא ערך במערך ממוין, משתמשים בחיפוש בינארי.",
                "האלגוריתם בודק את האיבר האמצעי, ומחליט אם להמשיך לחצי השמאלי או לחצי הימני.",
                "בכל שלב גודל הטווח קטן פי שניים, ולכן זמן הריצה הוא לוגריתמי.",
                "רשימה מקושרת שונה ממערך: כל צומת מצביע על הצומת הבא.",
                "הוספה בתחילת הרשימה מהירה מאוד, אבל גישה לאיבר באמצע הרשימה איטית.",
                "עץ חיפוש בינארי משלב את היתרונות של שני המבנים.",
                "בשבוע הבא נכיר טבלאות גיבוב, ונראה איך הן מאפשרות חיפוש בזמן קבוע בממוצע.",
            ]
        ),
        [],
        "he-lecture.m4a",
        chunks=3,
    ),
}


def fail(message: str) -> NoReturn:
    raise SystemExit(f"verify: {message}")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_run() -> dict[str, Any]:
    if not POINTER.exists():
        fail(f"no run is open for this checkout ({POINTER} is missing). Run `init` first")
    run: dict[str, Any] = json.loads(POINTER.read_text())
    return run


def save_run(run: dict[str, Any]) -> None:
    POINTER.write_text(json.dumps(run, indent=1))


def scratch_env(run: dict[str, Any]) -> dict[str, str]:
    return {**os.environ, "UNREEL_SETTINGS": run["settings"]}


def base_file() -> Path:
    return Path(BASE or unreel_settings.DEFAULT_FILE.expanduser())


def settings_from(file: Path) -> Settings:
    os.environ["UNREEL_SETTINGS"] = str(file)
    try:
        return unreel_settings.load()
    finally:
        del os.environ["UNREEL_SETTINGS"]


def base_settings() -> Settings:
    return settings_from(Path(BASE)) if BASE else unreel_settings.load()


def scratch_settings(run: dict[str, Any]) -> Settings:
    return settings_from(Path(run["settings"]))


def after_dashes(argv: list[str]) -> list[str]:
    return argv[1:] if argv[:1] == ["--"] else argv


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/usr/bin/git", "-C", str(CHECKOUT), *args], capture_output=True, text=True)


def code_state() -> dict[str, Any]:
    head = git("rev-parse", "HEAD")
    status = git("status", "--porcelain", "--", "src", "pyproject.toml", "uv.lock")
    if head.returncode or status.returncode:
        fail(f"git cannot name the code this step runs: {(head.stderr or status.stderr).strip()}")
    return {"commit": head.stdout.strip(), "dirty": bool(status.stdout.strip())}


def doctor_report() -> dict[str, Any]:
    live = base_settings()
    defaults = models.with_models(live, {role: pins.default(role) for role in pins.ROLES})
    missing = [str(path) for path in installs(defaults) if not path.exists()]
    changed = git("diff", "--quiet", "origin/main", "--", "src", "pyproject.toml", "uv.lock").returncode
    untracked = git("ls-files", "--others", "--exclude-standard", "--", "src").stdout.split()
    problems = [
        problem
        for problem in (
            machine.holder(),
            headroom_problem(live),
            f"not set up, missing: {missing}" if missing else None,
            f"instagram_gap_s is {live.instagram_gap_s}: a session's run keeps the tested "
            f"{unreel_settings.INSTAGRAM_GAP_TESTED_S} s"
            if live.instagram_gap_s < unreel_settings.INSTAGRAM_GAP_TESTED_S
            else None,
            "cannot compare with origin/main: run `git fetch origin`" if changed not in (0, 1) else None,
        )
        if problem
    ]
    return {
        "ok": not problems,
        "problems": problems,
        "at": now(),
        "command": str(UNREEL),
        "version": machine.version(),
        "code_matches_origin_main": changed == 0 and not untracked,
        "with_hebrew": live.with_hebrew,
        "tools_folder": str(live.tools),
        "live_library": str(live.library),
    }


def doctor(_: argparse.Namespace) -> int:
    report = doctor_report()
    print(json.dumps(report, indent=1))
    return 0 if report["ok"] else 1


def wait(args: argparse.Namespace) -> int:
    live = base_settings()
    end = time.monotonic() + args.minutes * 60
    while problem := machine.holder() or headroom_problem(live):
        if time.monotonic() >= end:
            fail(f"still waiting after {args.minutes} minutes: {problem}. Report it and stop")
        print(f"{now()} waiting: {problem}", flush=True)
        time.sleep(WAIT_EVERY_S)
    return doctor(args)


def guarded(args: argparse.Namespace) -> int:
    live = base_settings()
    highest_mb = max(live.memory_limit_mb, live.screen_model_memory_limit_mb)
    if args.ceiling_mb > highest_mb:
        fail(f"--ceiling-mb {args.ceiling_mb} is over unreel's highest memory limit, {highest_mb} MB")
    argv = after_dashes(args.argv)
    if not argv:
        fail("name the command: verify.py guarded --ceiling-mb <n> -- <command>")
    if problem := machine.holder() or headroom_problem(live):
        fail(f"{problem}. Wait first: verify.py wait --minutes <n>")
    lock = machine.take_turn("verify: guarded refused", "Wait first: verify.py wait --minutes <n>")
    unwind_on_sigterm()
    scratch = Path(tempfile.mkdtemp(prefix="unreel-guarded-"))
    record = Record(replace(live, library=scratch / "library"), "guarded")
    record.folder.mkdir(parents=True)
    lower_priority_to(unreel_settings.NICENESS)
    log = scratch / "command"
    try:
        with machine.announce("job", record.settings.library, id=record.id, command=shlex.join(argv)):
            done = Job(record, time.monotonic() + live.job_time_limit_s, lock).run([*argv], log, args.ceiling_mb)
    except Failure as failure:
        sys.stdout.write(log.with_suffix(".out").read_text(errors="replace"))
        sys.stderr.write(log.with_suffix(".err").read_text(errors="replace"))
        fail(f"stopped: {failure.detail}")
    finally:
        os.close(lock)
        shutil.rmtree(scratch)
    sys.stdout.write(done.out)
    sys.stderr.write(done.err)
    print(f"verify: exit {done.code}, peak {done.peak_footprint // MB} MB of {args.ceiling_mb} MB", file=sys.stderr)
    return done.code if done.code >= 0 else 128 - done.code


def init(_: argparse.Namespace) -> int:
    if POINTER.exists():
        fail(f"this checkout has a run open: {POINTER}. Finish it with `cleanup` first")
    report = doctor_report()
    if not report["ok"]:
        print(json.dumps(report, indent=1))
        fail("doctor found problems, nothing started")
    live = base_settings()
    started = datetime.now()
    proof = PROOF_HOME / started.strftime("%Y-%m-%d") / started.strftime("%H%M%S")
    proof.mkdir(parents=True)
    scratch = Path(tempfile.mkdtemp(prefix="unreel-verify-"))
    live_file = base_file()
    values = tomllib.loads(live_file.read_text()) if live_file.exists() else {}
    tools = scratch / "tools"
    link_tools(live, tools)
    values = {name: value for name, value in values.items() if name not in unreel_settings.SET_BY_SETUP}
    values |= {"library": str(scratch / "library"), "tools": str(tools)}
    settings = scratch / "settings.toml"
    settings.write_text(unreel_settings.as_toml(values))
    run = {
        "checkout": str(CHECKOUT),
        "proof": str(proof),
        "scratch": str(scratch),
        "settings": str(settings),
        "started": now(),
        "live_log_offset": live.library_log.stat().st_size if live.library_log.exists() else 0,
        "steps": 0,
        "instagram_gets": 0,
    }
    (proof / "doctor.json").write_text(json.dumps(report, indent=1))
    shutil.copy2(settings, proof / "settings.toml")
    save_run(run)
    print(json.dumps(run, indent=1))
    return 0


def link_tools(live: Settings, tools: Path) -> None:
    models = [pin.at(live.models).file for pin in pins.EVERY_DEFAULT]
    for file in [live.ffmpeg, live.ffprobe, live.ocr_tool, live.whisper_cli, live.llama_server, *models]:
        linked = tools / file.relative_to(live.tools)
        linked.parent.mkdir(parents=True, exist_ok=True)
        linked.symlink_to(file)


def setting(args: argparse.Namespace) -> int:
    run = load_run()
    if args.name not in SETTABLE:
        fail(f"a run may change only {sorted(SETTABLE)}: the rest are the machine's guards or the scratch library")
    if args.name in LOWER_ONLY:
        before = getattr(scratch_settings(run), args.name)
        try:
            raised = int(args.value) > before
        except ValueError:
            fail(f"{args.name} must be a whole number, got {args.value!r}")
        if raised:
            fail(f"{args.name} is a guard: a run may lower it from {before}, never raise it")
    done = subprocess.run(
        [str(UNREEL), "settings", "set", args.name, args.value], env=scratch_env(run), capture_output=True, text=True
    )
    if done.returncode:
        fail(f"unreel settings set refused: {done.stderr.strip()}")
    kept = Path(run["proof"]) / f"settings-{run['steps']:02d}.toml"
    shutil.copy2(run["settings"], kept)
    print(json.dumps(json.loads(done.stdout) | {"kept": str(kept)}))
    return 0


def media(args: argparse.Namespace) -> int:
    run = load_run()
    spec = MEDIA[args.kind]
    s = scratch_settings(run)
    folder = Path(run["scratch"]) / "media"
    folder.mkdir(exist_ok=True)
    speech = folder / f"{args.kind}.aiff"
    out = folder / spec.name
    subprocess.run(["/usr/bin/say", "-v", spec.voice, "-o", str(speech), spec.speech], check=True)
    picture: list[str] = []
    encode: list[str] = []
    if spec.card:
        card = folder / f"{args.kind}.png"
        subprocess.run(["/usr/bin/swift", str(CARD), str(card), *spec.card], check=True)
        picture = ["-loop", "1", "-framerate", "2", "-i", str(card)]
        encode = ["-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-shortest"]
    audio = [*spread(spec), "-c:a", "aac"]
    ffmpeg = shutil.which("ffmpeg") or fail(FULL_FFMPEG_MISSING)
    subprocess.run([ffmpeg, "-v", "error", "-y", *picture, "-i", str(speech), *encode, *audio, str(out)], check=True)
    probed = subprocess.check_output(
        [str(s.ffprobe), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)], text=True
    )
    if len(plan(float(probed), limits.CHUNK_SECONDS)) != spec.chunks:
        fail(f"{out} lasts {float(probed)} s, which is not {spec.chunks} chunks: make its speech longer")
    made = {"kind": args.kind, "path": str(out), "duration_s": float(probed), **spec._asdict()}
    (Path(run["proof"]) / f"media-{args.kind}.json").write_text(json.dumps(made, ensure_ascii=False, indent=1))
    print(json.dumps(made, ensure_ascii=False, indent=1))
    return 0


def spread(spec: Media) -> list[str]:
    """The speech starts each chunk and silence fills the rest, so a file of several chunks costs little Whisper time.
    The last chunk holds it twice, so the kill while it is read has time to land."""
    n = spec.chunks
    if n == 1:
        return []
    if spec.card:
        fail(f"{spec.name} has a picture and {n} chunks: a spread file is audio only")
    split = f"[0:a]asplit={n + 1}" + "".join(f"[s{i}]" for i in range(n + 1))
    pads = "".join(f";[s{i}]apad=whole_dur={limits.CHUNK_SECONDS}[p{i}]" for i in range(n - 1))
    joined = ";" + "".join(f"[p{i}]" for i in range(n - 1)) + f"[s{n - 1}][s{n}]concat=n={n + 1}:v=0:a=1[a]"
    return ["-filter_complex", split + pads + joined, "-map", "[a]"]


def control_reel(_: argparse.Namespace) -> int:
    print(scratch_settings(load_run()).control_reel)
    return 0


def take_instagram_budget(run: dict[str, Any], s: Settings, argv: list[str]) -> None:
    links = [arg for arg in argv if is_url(arg) and is_instagram(arg)]
    if not links or argv[0] in COMMANDS:
        return
    events = read_jsonl(s.library_log) if s.library_log.exists() else []
    blocked = [e["id"] for e in events if e["event"] == "failure" and e["reason"] == "blocked"]
    if any(is_instagram(read_json(Record(s, id).status_file)["source"]["ref"]) for id in blocked):
        fail("Instagram answered `blocked` in this run. Stop the run: no more Instagram")
    if "--reread-screen" not in argv and (Record(s, source_for(links[0]).id).status() or {}).get("state") == "done":
        return
    used = run["instagram_gets"] + sum(e["event"] == "control_reel" for e in events)
    if used + 2 > INSTAGRAM_REQUESTS_PER_RUN:
        fail(f"{used} Instagram requests made. One more link may cost 2, over the {INSTAGRAM_REQUESTS_PER_RUN} cap")
    run["instagram_gets"] += 1


def drive(args: argparse.Namespace) -> int:
    run = load_run()
    argv = after_dashes(args.argv)
    take_instagram_budget(run, scratch_settings(run), argv)
    door = vars(cli.parser().parse_args(argv)) if argv[:1] == ["setup"] else {}
    if door.get("tailscale") is not None or door.get("funnel") is not None:
        fail(
            "--tailscale, --funnel and their --no- forms act on the Mac's own launchd services whatever the settings "
            "say: a run never passes them"
        )
    command = [str(UNREEL), *argv]
    began, started = time.monotonic(), now()
    done = subprocess.run(command, capture_output=True, text=True, env=scratch_env(run))
    keep_step(run, args, command, argv, began, started, done.returncode, done.stdout, done.stderr)
    return done.returncode


def tool_call(run: dict[str, Any], argv: list[str]) -> tuple[str, dict[str, Any]]:
    if len(argv) != 2:
        fail('give an MCP tool and its arguments as one JSON object, such as: show \'{"id": "<id>"}\'')
    tool, arguments = argv[0], json.loads(argv[1])
    if tool == "read":
        take_instagram_budget(run, scratch_settings(run), [arguments["source"]])
    return tool, arguments


def answered(run: dict[str, Any], args: argparse.Namespace, result: CallToolResult) -> tuple[str, str]:
    folder = Path(run["proof"]) / args.journey
    folder.mkdir(exist_ok=True)
    said = []
    for n, block in enumerate(result.content):
        if isinstance(block, ImageContent):
            image = folder / f"{run['steps'] + 1:02d}-{args.label}-{n}.jpg"
            image.write_bytes(base64.b64decode(block.data))
            said.append(f"<image {block.mime_type} kept as {image.name}>")
        elif isinstance(block, TextContent):
            said.append(block.text)
    return ("", "\n".join(said)) if result.is_error else ("\n".join(said), "")


def drive_mcp(args: argparse.Namespace) -> int:
    run = load_run()
    argv = after_dashes(args.argv)
    tool, arguments = tool_call(run, argv)
    began, started = time.monotonic(), now()
    result = anyio.run(call_mcp, run, tool, arguments)
    stdout, stderr = answered(run, args, result)
    command = [str(UNREEL), "mcp", *argv]
    keep_step(run, args, command, command[1:], began, started, int(result.is_error), stdout, stderr)
    return int(result.is_error)


def drive_door(args: argparse.Namespace) -> int:
    run = load_run()
    argv = after_dashes(args.argv)
    tool, arguments = tool_call(run, argv)
    tailnet = door_setup.tailnet()
    address = door_setup.run_tailscale(tailnet.cli, "ip", "-4").stdout.strip()
    sent = {
        "owner": {door.LOGIN: tailnet.owner, door.ADDRESS: address},
        "another": {door.LOGIN: ANOTHER_LOGIN, door.ADDRESS: address},
        "none": {door.ADDRESS: address},
        "cloud": {door.ADDRESS: TEST_NET_ADDRESS},
    }
    through_funnel = args.login == "cloud"
    host = funnel.name(tailnet) if through_funnel else f"{tailnet.name}:{door_setup.SERVE_PORT}"
    headers = {"Host": host, **sent[args.login]}
    if args.key is not None:
        headers[door_setup.API_KEY] = args.key
    hidden = {
        **({args.key: "<token>"} if args.key else {}),
        tailnet.owner: "<owner>",
        tailnet.name: "<this Mac>.ts.net",
        funnel.name(tailnet): "<the Funnel node>.ts.net",
        tailnet.name.partition(".")[0]: "<this Mac>",
        address: "<this Mac's address>",
    }

    def hide(text: str) -> str:
        for real, shown in hidden.items():
            text = text.replace(real, shown)
        return text

    if taken(door_setup.PORT):
        fail(
            f"something already listens on 127.0.0.1:{door_setup.PORT}, maybe a real door: a step talks only to its own"
        )
    log = audit.log_file(scratch_settings(run))
    logged = len(read_jsonl(log)) if log.exists() else 0
    began, started = time.monotonic(), now()
    up = [str(UNREEL), "mcp", "--http"]
    # Only the LaunchAgent's own variables, no TERM: Tailscale's app binary answers as a CLI only with one.
    env = door_setup.agent_environment(tailnet.cli) | {"UNREEL_SETTINGS": run["settings"]}
    server = subprocess.Popen(up, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        if not listening(server):
            fail(f"unreel mcp --http did not listen on 127.0.0.1:{door_setup.PORT} within {SERVER_UP_S} s")
        funnel_socket = str(door_setup.funnel_socket(scratch_settings(run))) if through_funnel else None
        result, refused = anyio.run(call_door, headers, tool, arguments, funnel_socket)
    finally:
        server.terminate()
        said, _ = server.communicate(timeout=SERVER_UP_S)
        # uvicorn shuts down on SIGTERM, then raises it again, so a clean stop exits by the signal.
        if server.returncode != -signal.SIGTERM:
            fail(f"unreel mcp --http exited {server.returncode}: {hide(said)[-1000:]}")
    stdout, stderr = ("", refused) if result is None else answered(run, args, result)
    code = 1 if result is None else int(result.is_error)
    doors = [line for line in read_jsonl(log)[logged:] if line["via"] == "door"]
    stderr += "".join(f"\naudit log: {json.dumps(line, ensure_ascii=False)}" for line in doors)
    key = [] if args.key is None else ["key=<token>"]
    command = [str(UNREEL), "mcp", "--http", f"as={args.login}", *key, *argv]
    keep_step(run, args, command, command[1:], began, started, code, hide(stdout), hide(stderr))
    return code


def taken(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def listening(server: subprocess.Popen[str]) -> bool:
    deadline = time.monotonic() + SERVER_UP_S
    while server.poll() is None and time.monotonic() < deadline:
        if taken(door_setup.PORT):
            return True
        time.sleep(0.1)
    return False


async def call_door(
    headers: dict[str, str], tool: str, arguments: dict[str, Any], funnel_socket: str | None
) -> tuple[CallToolResult | None, str]:
    """Through the Funnel socket as the Funnel node sends it, or to 127.0.0.1 as Tailscale Serve does."""
    last: list[httpx2.Response] = []

    async def keep(response: httpx2.Response) -> None:
        if response.is_error:
            await response.aread()
        last[:] = [response]

    timeout = httpx2.Timeout(30, read=300)
    transport = httpx2.AsyncHTTPTransport(uds=funnel_socket) if funnel_socket else None
    async with httpx2.AsyncClient(
        headers=headers, timeout=timeout, event_hooks={"response": [keep]}, transport=transport
    ) as http:
        try:
            async with Client(
                streamable_http_client(f"http://127.0.0.1:{door_setup.PORT}/mcp", http_client=http)
            ) as client:
                return await client.call_tool(tool, arguments), ""
        except Exception:
            if not last or last[0].is_success:
                raise
            return None, f"HTTP {last[0].status_code}: {last[0].text}"


async def call_mcp(run: dict[str, Any], tool: str, arguments: dict[str, Any]) -> CallToolResult:
    server = StdioServerParameters(command=str(UNREEL), args=["mcp"], env=scratch_env(run))
    async with Client(server) as client:
        return await client.call_tool(tool, arguments)


def keep_step(
    run: dict[str, Any],
    args: argparse.Namespace,
    command: list[str],
    argv: list[str],
    began: float,
    started: str,
    exit_code: int,
    stdout: str,
    stderr: str,
) -> None:
    run["steps"] += 1
    save_run(run)
    folder = Path(run["proof"]) / args.journey
    folder.mkdir(exist_ok=True)
    step = {
        "step": args.label,
        "command": f"UNREEL_SETTINGS={shlex.quote(run['settings'])} {shlex.join(command)}",
        "argv": argv,
        "started": started,
        "wall_s": round(time.monotonic() - began, 1),
        "exit": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        **code_state(),
    }
    file = folder / f"{run['steps']:02d}-{args.label}.json"
    file.write_text(json.dumps(step, ensure_ascii=False, indent=1))
    print(f"exit {exit_code}, proof {file}")
    print(stdout, end="")
    print(stderr, end="", file=sys.stderr)


def check(args: argparse.Namespace) -> int:
    empty = [words for words in [*args.transcript_has, *args.description_has, *args.gap] if not fold(words)]
    empty += [wanted for wanted in args.screen_has if not fold(wanted.rpartition(":")[2])]
    empty += [wanted for wanted in args.item_says if not fold(wanted.partition(":")[2])]
    if empty:
        fail(f"{empty} fold to no words, so they would match any record: give words to look for")
    if unnamed := [wanted for wanted in args.item_says if not wanted.partition(":")[0].isdigit()]:
        fail(f"{unnamed} name no item: give --item-says <item>:<words>")
    run = load_run()
    s = scratch_settings(run)
    record = Record(s, args.id)
    status = record.status()
    if status is None:
        fail(f"no record {args.id} in the scratch library {s.library}")
    folder = Path(run["proof"]) / args.journey
    steps = [step for step in sorted(folder.glob("[0-9][0-9]-*.json")) if printed_id(read_json(step)) == args.id]
    if not steps:
        fail(f"no {args.journey} step printed {args.id}: check a record after the step that gets it")
    step = steps[-1].name.split("-")[0]
    kept: Path = folder / f"record-{step}-{args.id}"
    kept.mkdir(parents=True, exist_ok=True)
    files = [record.status_file, record.metadata_file, record.transcript_file, record.screen_file, record.worker_log]
    for file in [*files, record.events.record_file]:
        if file.exists():
            shutil.copy2(file, kept / file.name)
    events = read_jsonl(record.events.record_file)
    live = base_settings()
    results: list[tuple[str, bool, str]] = []

    def expect(what: str, ok: bool, seen: Any) -> None:
        results.append((what, ok, str(seen)[:300]))

    expect(f"state is {args.state}", status["state"] == args.state, status["state"])
    if args.state == "done":
        for file in (record.metadata_file, record.transcript_file, record.screen_file):
            expect(f"{file.name} exists", file.exists(), sorted(p.name for p in record.folder.iterdir()))
        expect("raw media is gone", not record.scratch.exists(), record.scratch)
        expect("record_written is logged", any(e["event"] == "record_written" for e in events), "log.jsonl")
    if args.reason:
        expect(f"reason is {args.reason}", (status["error"] or {}).get("reason") == args.reason, status["error"])
    if args.transcript_has:
        said = fold(" ".join(seg["text"] for seg in read_jsonl(record.transcript_file)))
        for words in args.transcript_has:
            expect(f"transcript has {words!r}", fold(words) in said, said[:200])
    for wanted in args.item_says:
        item, _, words = wanted.partition(":")
        lines = [line for line in read_jsonl(record.transcript_file) if line.get("item") == int(item)]
        said = fold(" ".join(line["text"] for line in lines))
        expect(f"item {item} says {words!r}", fold(words) in said, said[:200])
    for words in args.description_has:
        description = fold(record.metadata().get("description") or "")
        expect(f"description has {words!r}", fold(words) in description, description[:200])
    for wanted in args.screen_has:
        ocr, _, words = wanted.rpartition(":")
        lines = [line for line in read_jsonl(record.screen_file) if not ocr or line["ocr"] == ocr]
        seen = fold(" ".join(line["text"] for line in lines))
        expect(f"screen{' by ' + ocr if ocr else ''} has {words!r}", fold(words) in seen, seen[:200])
    if args.pictures is not None:
        pictures = sorted(record.pictures.glob("*.jpg"))
        sides = sorted({max(Image.open(picture).size) for picture in pictures})
        expect(f"{args.pictures} pictures kept", len(pictures) == args.pictures, [p.name for p in pictures])
        expect("pictures are at most 720 px", all(side <= 720 for side in sides), sides)
        saved = (record.metadata().get("screen") or {}).get("pictures_saved")
        expect("metadata.json counts the pictures", saved == len(pictures), saved)
    if args.source_type:
        found = record.metadata().get("source_type")
        expect(f"source type is {args.source_type}", found == args.source_type, found)
    if args.ocr:
        screen = record.metadata().get("screen") or {}
        expect(f"screen read by {args.ocr}", screen.get("ocr") == args.ocr, screen)
    named = {words: [gap for gap in status["gaps"] if fold(words) in fold(gap)] for words in args.gap}
    for words, gaps in named.items():
        expect(f"one gap has {words!r}", len(gaps) == 1, status["gaps"])
    unnamed = [gap for gap in status["gaps"] if not any(gap in gaps for gaps in named.values())]
    expect("no gap that --gap does not name", not unnamed, unnamed)
    for name in args.event:
        expect(f"log has {name}", any(e["event"] == name for e in events), sorted({e["event"] for e in events}))
    if status["source"]["kind"] == "file":
        expect("the media file itself is kept", Path(status["source"]["ref"]).exists(), status["source"]["ref"])
    leaked = False
    if live.library_log.exists():
        with live.library_log.open("rb") as log:
            log.seek(run["live_log_offset"])
            leaked = args.id.encode() in log.read()
    expect("the live library's log has no line for this id since init", not leaked, live.library_log)
    report = {
        "id": args.id,
        "ok": all(ok for _, ok, _ in results),
        "checks": [{"check": what, "ok": ok, "seen": seen} for what, ok, seen in results],
        "proof": str(kept),
    }
    (folder / f"check-{step}-{args.id}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    for what, ok, seen in results:
        print(f"{'PASS' if ok else 'FAIL'}  {what}" + ("" if ok else f"  (seen: {seen})"))
    return 0 if report["ok"] else 1


def kill(args: argparse.Namespace) -> int:
    run = load_run()
    record = Record(scratch_settings(run), args.id)
    starts = [e for e in read_jsonl(record.events.record_file) if e["event"] == "worker_start"]
    if not starts:
        fail(f"{args.id} has no worker_start in its log")
    pid = starts[-1]["pid"]
    command = subprocess.run(["/bin/ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    if f"_work {args.id}" not in command:
        fail(f"pid {pid} is not the worker of {args.id} any more: {command.strip() or 'gone'}")
    os.kill(pid, signal.SIGKILL)
    note = {"killed": pid, "id": args.id, "at": now()}
    (Path(run["proof"]) / f"kill-{args.id}.json").write_text(json.dumps(note))
    print(json.dumps(note))
    return 0


def cleanup(_: argparse.Namespace) -> int:
    run = load_run()
    scratch = Path(run["scratch"])
    if scratch.exists():
        s = scratch_settings(run)
        if s.library.exists():
            stopped = subprocess.run([str(UNREEL), "stop"], capture_output=True, text=True, env=scratch_env(run))
            if stopped.returncode != 0:
                fail(f"`unreel stop` failed on the scratch library: {stopped.stderr.strip()}")
        shutil.rmtree(scratch)
    POINTER.unlink()
    print(json.dumps({"removed": str(scratch), "proof": run["proof"]}))
    print(f"\nFor the PR, since the proof stays on this Mac:\n\n{table(Path(run['proof']), str(scratch))}")
    return 0


def printed_id(step: dict[str, Any]) -> str | None:
    printed = re.search(r'^(?: |\{)"id": "([0-9a-f]+)"', step["stdout"], re.MULTILINE)
    return printed and printed[1]


def table(proof: Path, temp: str) -> str:
    shown = ["| Journey | Step | Code | Command | Exit | Time | Checks |", "|---|---|---|---|---|---|---|"]
    steps = sorted(proof.glob("*/[0-9][0-9]-*.json"))
    for file in steps:
        step = json.loads(file.read_text())
        argv = [arg.replace(temp, "<temp>") for arg in step["argv"]]
        command = shlex.join(["unreel", *argv]).replace("|", "\\|")
        checked = file.parent / f"check-{file.name.split('-')[0]}-{printed_id(step)}.json"
        checks = ""
        if checked.exists():
            failed = [check["check"] for check in json.loads(checked.read_text())["checks"] if not check["ok"]]
            checks = f"FAIL: {'; '.join(failed)}" if failed else "all pass"
        where = f"{file.parent.name} | {step['step']}"
        code = f"`{step['commit'][:7]}`{' dirty' if step['dirty'] else ''}"
        shown.append(f"| {where} | {code} | `{command}` | {step['exit']} | {step['wall_s']} s | {checks} |")
    ran = {file.parent.name for file in steps}
    journeys = sorted(file.stem for file in FEATURES.glob("*.md") if file.stem != "README")
    shown += [f"| {journey} | | | not run | | | |" for journey in journeys if journey not in ran]
    return "\n".join(shown)


def main() -> int:
    parser = argparse.ArgumentParser(prog="verify.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="read only: is the machine fit for a run").set_defaults(go=doctor)
    p = sub.add_parser("wait", help="wait until nothing holds the machine and it has headroom, then doctor")
    p.add_argument("--minutes", type=float, required=True, help="give up after this long, naming what holds it")
    p.set_defaults(go=wait)
    p = sub.add_parser("guarded", help="run a model test like a job, on a free machine: low priority, a memory limit")
    p.add_argument("--ceiling-mb", type=int, required=True, help="stop the command past this peak footprint")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    p.set_defaults(go=guarded)
    sub.add_parser("init", help="doctor, then open a run: scratch library and proof folder").set_defaults(go=init)
    p = sub.add_parser("setting", help=f"change one of {sorted(SETTABLE)} in the scratch settings until cleanup")
    p.add_argument("name")
    p.add_argument("value")
    p.set_defaults(go=setting)
    p = sub.add_parser("media", help="make a media file with known speech and screen text")
    p.add_argument("kind", choices=sorted(MEDIA))
    p.set_defaults(go=media)
    sub.add_parser("control-reel", help="print the control reel from unreel's settings").set_defaults(go=control_reel)
    p = sub.add_parser("unreel", help="run unreel on the scratch library and keep the command, output and exit code")
    p.add_argument("journey")
    p.add_argument("label")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    p.set_defaults(go=drive)
    p = sub.add_parser("mcp", help="call one MCP tool of `unreel mcp` on the scratch library and keep what it answered")
    p.add_argument("journey")
    p.add_argument("label")
    p.add_argument("argv", nargs=argparse.REMAINDER, help="-- <MCP tool> '<arguments as one JSON object>'")
    p.set_defaults(go=drive_mcp)
    p = sub.add_parser(
        "door",
        help="start `unreel mcp --http` on the scratch library, call one MCP tool as Tailscale Serve would send it, "
        "keep what it answered and the door's lines in the library log, and stop the server",
    )
    p.add_argument("journey")
    p.add_argument("label")
    p.add_argument(
        "--as",
        dest="login",
        choices=["owner", "another", "none", "cloud"],
        required=True,
        help="the caller: the owner's login, another, none, or a cloud client on the door's Funnel socket, as the "
        "Funnel node sends it: the node's name as host, a public address, no login",
    )
    p.add_argument("--key", help="send this x-api-key, a client's token. The proof keeps it as <token>")
    p.add_argument("argv", nargs=argparse.REMAINDER, help="-- <MCP tool> '<arguments as one JSON object>'")
    p.set_defaults(go=drive_door)
    p = sub.add_parser("check", help="copy a record into the proof and check it")
    p.add_argument("journey")
    p.add_argument("id")
    p.add_argument("--state", choices=["done", "failed"], required=True)
    p.add_argument("--reason")
    p.add_argument("--transcript-has", action="append", default=[])
    p.add_argument("--item-says", action="append", default=[], metavar="ITEM:WORDS", help="a post's video's words")
    p.add_argument("--description-has", action="append", default=[], help="words metadata.description must hold")
    p.add_argument("--screen-has", action="append", default=[], metavar="[OCR:]WORDS")
    p.add_argument("--ocr", help="the OCR metadata.json must name, such as surya-2.5+apple-vision")
    p.add_argument("--pictures", type=int, help="how many pictures the record keeps in pictures/")
    p.add_argument(
        "--source-type", choices=get_args(SourceType), help="the source type metadata.json must name, such as carousel"
    )
    p.add_argument("--gap", action="append", default=[], help="words one of the record's gaps must hold")
    p.add_argument("--event", action="append", default=[], help="an event the record log must hold")
    p.set_defaults(go=check)
    p = sub.add_parser("kill", help="SIGKILL the worker of one scratch record, found by its record log")
    p.add_argument("id")
    p.set_defaults(go=kill)
    sub.add_parser(
        "cleanup", help="stop the scratch jobs, delete the run's temporary folder, keep the proof"
    ).set_defaults(go=cleanup)
    args = parser.parse_args()
    code: int = args.go(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
