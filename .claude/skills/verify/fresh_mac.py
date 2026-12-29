"""Installs unreel as on a fresh Mac, in scratch folders on the Mac, then reads an English and a Hebrew video.

.venv/bin/python .claude/skills/verify/fresh_mac.py --setup-ref <ref> --installer-ref <ref> --ffmpeg /opt/homebrew/bin

Run it only when asked, with nothing else on the Mac: it holds the turn for 15 to 30 minutes, builds the tools and
downloads 4.6 GB of models. --setup-ref holds main and a setup that downloads every tool, such as the own ffmpeg branch,
and --installer-ref an install.sh that needs no ffmpeg. The release is faked on disk, file:// only: a wheel of
--setup-ref with setup's tool links pointed at it, every tool and notice of that ref's scripts/build_tools.py,
llama.cpp's pinned archive, and install.sh from --installer-ref. Every step after that runs with a scratch HOME, PATH
/usr/bin:/bin:/usr/sbin:/sbin and the Xcode tools turned off. --ffmpeg is a full ffmpeg, with libx264, that only makes
the test media. The proof stays in ~/.cache/unreel/fresh-mac/, and the scratch folder in it is deleted at the end.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import tarfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from verify import CARD, CHECKOUT, MEDIA

from unreel import machine
from unreel import settings as unreel_settings
from unreel.machine import lower_priority_to
from unreel.model.models import file_sha256
from unreel.store import fold

PROOF_HOME = Path("~/.cache/unreel/fresh-mac").expanduser()
BARE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
NEEDED_FREE_GB = 30
TESTED_PYTHON = (CHECKOUT / ".python-version").read_text().strip()
# The words each video says and shows, from the verify feature maps get-file and hebrew-screen.
EN_WORDS = (["kettle", "apples"], ["elephants", "4729"])
HE_WORDS = (["בוקר"], ["שלום עולם", "quarterly report"])


class Done(NamedTuple):
    code: int
    out: str
    err: str
    seconds: float


class Stopped(Exception):
    pass


class Run:
    def __init__(self, proof: Path, scratch: Path) -> None:
        self.proof, self.scratch = proof, scratch
        self.table: list[str] = []
        self.home = scratch / "home"
        self.unreel = self.home / ".local" / "bin" / "unreel"
        self.installer = (scratch / "release" / "install.sh").as_uri()

    def env(self, path: str) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "PATH": path,
            "TMPDIR": str(self.scratch / "tmp"),
            "USER": os.environ["USER"],
            "LOGNAME": os.environ["USER"],
            "SHELL": "/bin/zsh",
            "LANG": "en_US.UTF-8",
            # The Xcode tools' shims in /usr/bin (git, python3, swiftc, c++) fail on a missing DEVELOPER_DIR, as on
            # a Mac without the tools, where they offer to install them instead.
            "DEVELOPER_DIR": str(self.scratch / "no-xcode-tools"),
            "UNREEL_RELEASES": (self.scratch / "release" / "releases.json").as_uri(),
        }

    def step(self, name: str, argv: list[str], path: str, limit_s: int) -> Done:
        began = time.monotonic()
        with subprocess.Popen(
            argv,
            cwd=self.home,
            env=self.env(path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as proc:
            try:
                out, err = proc.communicate(timeout=limit_s)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                out, err = proc.communicate()
                err += f"\nfresh-mac: killed after {limit_s} s"
        done = Done(proc.returncode, out, err, time.monotonic() - began)
        for kind, text in (("out", out), ("err", err)):
            (self.proof / f"{len(self.table) + 1:02d}-{name}.{kind}").write_text(text)
        return done

    def report(self, name: str, command: str, done: Done | None, ok: bool, said: str, hard: bool = True) -> None:
        exit_code, seconds = ("", "") if done is None else (str(done.code), f"{done.seconds:.1f} s")
        said = said.replace(str(self.scratch), "<scratch>").replace(str(Path.home()), "~").replace("|", "/")
        self.table.append(f"| {name} | `{command}` | {exit_code} | {seconds} | {'pass' if ok else 'FAIL'} | {said} |")
        print(self.table[-1], flush=True)
        if hard and not ok:
            raise Stopped(name)

    def install(self, name: str, flags: str, path: str) -> Done:
        return self.step(name, ["/bin/bash", "-c", f"curl -fsSL {self.installer} | bash -s -- {flags}"], path, 3600)

    def get(self, name: str, media: str, flags: list[str], words: tuple[list[str], list[str]]) -> None:
        done = self.step(name, [str(self.unreel), media, *flags], BARE_PATH, 900)
        state = parsed(done.out)
        command = f"~/.local/bin/unreel '<{Path(media).name}>' {' '.join(flags)}"
        if done.code or state.get("state") != "done":
            why = f"{state['state']}, {state['error']}" if "state" in state else " ".join(done.err.split())[-300:]
            self.report(name, command, done, False, why)
        shown = self.step(f"{name}-show", [str(self.unreel), "show", state["id"]], BARE_PATH, 60)
        record = parsed(shown.out)
        said = fold(" ".join(line["text"] for line in record.get("transcript") or []))
        seen = fold(" ".join(line["text"] for line in record.get("screen_text") or []))
        missing = [w for w in words[0] if fold(w) not in said] + [w for w in words[1] if fold(w) not in seen]
        found = f"done; transcript has {', '.join(words[0])}; screen has {', '.join(words[1])}"
        self.report(name, command, done, not missing, f"missing {missing}" if missing else found)

    def status(self, name: str, hebrew: bool) -> None:
        done = self.step(name, [str(self.unreel), "status"], BARE_PATH, 60)
        said = parsed(done.out)
        # With no unreel on the bare PATH, status names the install itself, which the link points at.
        command = said.get("paths", {}).get("command")
        ok = said.get("missing") == [] and command is not None and Path(command).resolve() == self.unreel.resolve()
        ok = ok and (said.get("hebrew") == "on") == hebrew
        summary = f"missing {said.get('missing')}, hebrew {said.get('hebrew')!r}, version {said.get('version')}"
        self.report(name, "~/.local/bin/unreel status", done, done.code == 0 and ok, summary)


def parsed(printed: str) -> dict[str, Any]:
    try:
        return dict(json.loads(printed))
    except ValueError:
        return {"printed": printed.strip()[-300:]}


def git(*args: str) -> str:
    return subprocess.run(
        ["/usr/bin/git", "-C", str(CHECKOUT), *args], check=True, text=True, stdout=subprocess.PIPE
    ).stdout.strip()


def constant(setup_py: str, name: str) -> str:
    found = re.findall(rf'^{name} = "([^"]*)"$', setup_py, re.MULTILINE)
    if len(found) != 1:
        raise SystemExit(
            f'setup.py has {len(found)} lines {name} = "...", not 1: --setup-ref must hold a setup that downloads tools'
        )
    return str(found[0])


def pin_release(setup_py: str, pins: dict[str, str]) -> str:
    """Points setup's tools at the fake release and pins the tools built for it."""
    for name, value in pins.items():
        setup_py = setup_py.replace(f'\n{name} = "{constant(setup_py, name)}"\n', f'\n{name} = "{value}"\n')
    return setup_py


def fake_release(scratch: Path, setup_ref: str, installer_ref: str) -> str:
    code, release = scratch / "code", scratch / "release"
    code.mkdir()
    release.mkdir()
    archive = scratch / "code.tar"
    git("archive", "-o", str(archive), setup_ref)
    with tarfile.open(archive) as tar:
        tar.extractall(code, filter="data")
    archive.unlink()
    subprocess.run(["uv", "run", "--locked", "python", "scripts/build_tools.py", str(release)], cwd=code, check=True)
    setup_py = code / "src" / "unreel" / "setup.py"
    text = setup_py.read_text()
    llama_url = constant(text, "LLAMA_RELEASE")
    llama = release / llama_url.rpartition("/")[2]
    with urllib.request.urlopen(llama_url, timeout=60) as response, llama.open("wb") as out:
        shutil.copyfileobj(response, out)
    if (got := file_sha256(llama)) != constant(text, "LLAMA_RELEASE_SHA256"):
        raise SystemExit(f"{llama_url}: sha256 is {got}, not the one setup pins")
    built = {
        "WHISPER_CLI_SHA256": "whisper-cli",
        "WHISPER_LICENCE_SHA256": "whisper-cli.LICENSE",
        "OCR_TOOL_SHA256": "unreel-ocr",
        "NODE_SHA256": "unreel-funnel",
        "NODE_LICENCE_SHA256": "unreel-funnel.LICENSE",
        "FFMPEG_SHA256": "ffmpeg",
        "FFPROBE_SHA256": "ffprobe",
    }
    tools = [release / name for name in built.values()]
    pins = {"TOOLS_RELEASE": release.as_uri(), "LLAMA_RELEASE": llama.as_uri()}
    pins |= {pin: file_sha256(release / name) for pin, name in built.items()}
    setup_py.write_text(pin_release(text, pins))
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(release)], cwd=code, check=True)
    [wheel] = release.glob("unreel-*-py3-none-any.whl")
    constraints = release / wheel.name.replace("-py3-none-any.whl", "-constraints.txt")
    export = ["uv", "export", "--quiet", "--locked", "--no-dev", "--no-hashes", "--no-header", "--no-emit-project"]
    subprocess.run([*export, "--prune", "yt-dlp", "-o", str(constraints)], cwd=code, check=True)
    (release / "install.sh").write_text(git("show", f"{installer_ref}:install.sh") + "\n")

    def assets(*files: Path) -> list[dict[str, str]]:
        return [{"name": file.name, "browser_download_url": file.as_uri()} for file in files]

    version = wheel.name.split("-")[1]
    listing = [
        {"tag_name": "tools-1", "assets": assets(*tools)},
        {"tag_name": f"v{version}", "assets": assets(wheel, constraints)},
    ]
    (release / "releases.json").write_text(json.dumps(listing, indent=1))
    return ", ".join([wheel.name, *(f"{tool.name} {file_sha256(tool)[:12]}" for tool in tools)])


def outside() -> dict[str, str]:
    """What a fresh install must leave alone on this Mac: the shell profiles, the installed command and settings."""
    home = Path.home()
    names = [".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile", ".profile", ".config/fish/config.fish"]
    files = [home / name for name in names] + [unreel_settings.DEFAULT_FILE.expanduser()]
    seen = {str(file): file_sha256(file) if file.exists() else "absent" for file in files}
    local_bin = home / ".local" / "bin"
    seen[str(local_bin)] = json.dumps(sorted((p.name, p.lstat().st_mtime_ns) for p in local_bin.iterdir()))
    log = unreel_settings.live().library_log
    seen[str(log)] = str(log.stat().st_size) if log.exists() else "absent"
    return seen


def make_media(kind: str, folder: Path, ffmpeg: Path) -> str:
    """verify.py's media, made here as that helper keeps it in a run of its own."""
    spec = MEDIA[kind]
    speech, card, out = folder / f"{kind}.aiff", folder / f"{kind}.png", folder / spec.name
    subprocess.run(["/usr/bin/say", "-v", spec.voice, "-o", str(speech), spec.speech], check=True)
    subprocess.run(["/usr/bin/swift", str(CARD), str(card), *spec.card], check=True)
    picture = ["-loop", "1", "-framerate", "2", "-i", str(card), "-i", str(speech)]
    encode = ["-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-shortest", "-c:a", "aac"]
    subprocess.run([str(ffmpeg), "-v", "error", "-y", *picture, *encode, str(out)], check=True)
    return str(out)


def last_line(done: Done) -> str:
    return (done.out.strip() or done.err.strip()).rpartition("\n")[2]


def leftovers(scratch: Path) -> list[str]:
    for _ in range(30):
        found = subprocess.run(["/usr/bin/pgrep", "-fl", str(scratch)], text=True, stdout=subprocess.PIPE).stdout
        if not found:
            return []
        time.sleep(1)
    return found.splitlines()


def fresh_mac(run: Run, setup_ref: str, installer_ref: str, ffmpeg: Path) -> None:
    """`ffmpeg` makes the media only: the install has none on its PATH."""
    began = time.monotonic()
    made = fake_release(run.scratch, setup_ref, installer_ref)
    run.report("release", "fake release, file://", None, True, f"{made}, in {time.monotonic() - began:.0f} s")
    (run.scratch / "media").mkdir()
    media = {kind: make_media(kind, run.scratch / "media", ffmpeg / "ffmpeg") for kind in ("en-video", "he-video")}
    run.home.mkdir()
    (run.scratch / "tmp").mkdir()

    done = run.install("install", "", BARE_PATH)
    run.report("install", "curl ... | bash", done, done.code == 0, last_line(done))
    uv = run.step("uv", [str(run.home / ".local" / "bin" / "uv"), "--version"], BARE_PATH, 60)
    run.report("uv", "~/.local/bin/uv --version", uv, uv.code == 0, uv.out.strip(), hard=False)
    venv = run.home / ".local" / "share" / "uv" / "tools" / "unreel" / "pyvenv.cfg"
    python = re.search(r"^version_info = (\S+)$", venv.read_text(), re.MULTILINE) if venv.exists() else None
    found = python[1] if python else f"no {venv.name}"
    run.report("python", "the tool's pyvenv.cfg", None, found.startswith(f"{TESTED_PYTHON}."), found, hard=False)
    run.status("status", hebrew=False)
    run.get("english", media["en-video"], ["--wait", "300"], EN_WORDS)

    done = run.install("install-hebrew", "--with-hebrew", BARE_PATH)
    run.report("install-hebrew", "curl ... | bash -s -- --with-hebrew", done, done.code == 0, last_line(done))
    run.status("status-hebrew", hebrew=True)
    run.get("hebrew", media["he-video"], ["--lang", "he", "--wait", "600"], HE_WORDS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ffmpeg", type=Path, required=True, help="the folder of a full ffmpeg, for the media")
    parser.add_argument("--setup-ref", required=True, help="the wheel's code: main, with every tool downloaded")
    parser.add_argument("--installer-ref", required=True, help="the install.sh to run, one that needs no ffmpeg")
    args = parser.parse_args()
    if not (args.ffmpeg / "ffmpeg").exists():
        raise SystemExit(f"--ffmpeg {args.ffmpeg} holds no ffmpeg")
    git("fetch", "--quiet", "origin")
    setup_ref, installer_ref = (
        git("rev-parse", "--verify", f"{ref}^{{commit}}") for ref in (args.setup_ref, args.installer_ref)
    )
    holds_main = ["/usr/bin/git", "-C", str(CHECKOUT), "merge-base", "--is-ancestor", "origin/main", setup_ref]
    if subprocess.run(holds_main).returncode:
        raise SystemExit(f"--setup-ref {args.setup_ref} does not hold origin/main: merge main into it first")
    if (free := machine.free_disk(PROOF_HOME)) < NEEDED_FREE_GB * 10**9:
        raise SystemExit(f"{free // 10**9} GB free, and a run needs {NEEDED_FREE_GB} GB: the models, and a job's floor")
    # A Mac that never ran unreel has no folder for the turn: `unreel` makes it at start, this script by hand.
    machine.FOLDER.mkdir(parents=True, exist_ok=True)
    turn = machine.take_turn("fresh_mac refused", "Wait first: verify.py wait --minutes <n>")
    lower_priority_to(unreel_settings.NICENESS)
    proof = PROOF_HOME / datetime.now().strftime("%Y-%m-%d-%H%M%S")
    scratch = proof / "scratch"
    scratch.mkdir(parents=True)
    run = Run(proof, scratch)
    before = outside()
    library = run.home / ".local" / "share" / "unreel" / "library"
    print(f"fresh-mac: setup {setup_ref[:7]}, installer {installer_ref[:7]}, proof {proof}", flush=True)
    try:
        with machine.announce("job", library, id="fresh-mac", command="fresh_mac.py"):
            fresh_mac(run, setup_ref, installer_ref, args.ffmpeg)
    except Stopped:
        pass
    finally:
        left = leftovers(scratch)
        run.report("nothing left", "pgrep -f <scratch>", None, not left, "; ".join(left) or "none", hard=False)
        for line in left:
            os.kill(int(line.split()[0]), signal.SIGKILL)
        changed = sorted(name for name, seen in outside().items() if before[name] != seen)
        said = ", ".join(changed) or "unchanged"
        run.report("contained", "outside scratch, before and after", None, not changed, said, hard=False)
        os.close(turn)
        shutil.rmtree(scratch)
    head = [
        f"Setup `{setup_ref[:7]}` ({args.setup_ref}), installer `{installer_ref[:7]}` ({args.installer_ref}).",
        "",
        "| Step | Command | Exit | Time | Result | Said |",
        "|---|---|---|---|---|---|",
    ]
    shown = "\n".join([*head, *run.table])
    (proof / "table.md").write_text(shown + "\n")
    print(f"\n{shown}\n\nproof: {proof}")
    return 0 if all("| pass |" in result for result in run.table) else 1


if __name__ == "__main__":
    raise SystemExit(main())
