"""unreel's LaunchAgents: the door, and the Funnel node while it is on."""

import os
import plistlib
import re
import subprocess
import time
from pathlib import Path

LAUNCH_AGENTS = Path.home() / "Library" / "LaunchAgents"
# launchd sends SIGKILL 20 s after SIGTERM, its default ExitTimeOut.
GONE_LIMIT_S = 30
GONE_POLL_S = 0.1
sleep = time.sleep


def domain() -> str:
    return f"gui/{os.getuid()}"


def file(label: str) -> Path:
    return LAUNCH_AGENTS / f"{label}.plist"


def launchctl(*args: str) -> None:
    done = subprocess.run(["launchctl", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"launchctl {args[0]} failed: {done.stderr.strip() or done.returncode}")


def _print(label: str) -> str | None:
    done = subprocess.run(["launchctl", "print", f"{domain()}/{label}"], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


def loaded_from(label: str) -> Path | None:
    """The plist launchd loaded `label` from, which may be gone or another file than the one unreel writes."""
    printed = _print(label)
    if printed is None:
        return None
    path = re.search(r"^\tpath = (.+)$", printed, re.MULTILINE)
    if path is None:
        raise SystemExit(f"launchctl print {domain()}/{label} named no plist path: {printed[:300]!r}")
    return Path(path[1])


def running(label: str) -> bool:
    printed = _print(label)
    return printed is not None and re.search(r"^\tstate = running$", printed, re.MULTILINE) is not None


def _clear_sockets(plist: bytes) -> None:
    """While it has a plist loaded, launchd listens on each of its socket paths: they are cleared only once it is
    unloaded, or just before it loads."""
    for socket in plistlib.loads(plist).get("Sockets", {}).values():
        if "SockPathName" in socket:
            Path(socket["SockPathName"]).unlink(missing_ok=True)


def put(label: str, wanted: bytes) -> None:
    """Loads `wanted` unless launchd has it loaded already."""
    loaded, kept = loaded_from(label), file(label)
    if loaded == kept and kept.exists() and kept.read_bytes() == wanted:
        return
    remove(label)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(wanted)
    _clear_sockets(wanted)
    launchctl("bootstrap", domain(), str(kept))


def start(label: str) -> None:
    """Starts `label` also when launchd has it loaded and stopped."""
    launchctl("kickstart", f"{domain()}/{label}")


def remove(label: str) -> None:
    """`bootout` returns while the job may still be stopping, and launchd refuses to load a label it still has."""
    if loaded_from(label) is not None:
        launchctl("bootout", f"{domain()}/{label}")
        for _ in range(round(GONE_LIMIT_S / GONE_POLL_S)):
            if _print(label) is None:
                break
            sleep(GONE_POLL_S)
        else:
            raise SystemExit(
                f"launchd still has {label} after {GONE_LIMIT_S} s of waiting since its bootout: "
                f"`launchctl print {domain()}/{label}` "
                "names its state. Run this again once it is gone"
            )
    if (kept := file(label)).exists():
        _clear_sockets(kept.read_bytes())
        kept.unlink()


def state(label: str, mend: str) -> str | None:
    """None when neither launchd nor the plist knows `label`."""
    loaded, kept = loaded_from(label), file(label)
    if loaded is None:
        return "not loaded" if kept.exists() else None
    if loaded == kept and kept.exists():
        return "loaded"
    gone = "" if loaded.exists() else ", which is gone"
    return f"loaded from {loaded}{gone}: {mend} mends it"
