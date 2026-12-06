"""macOS checks a file the first time it runs as a program, for seconds under load, and remembers the file, not its
text: a link to a checked file runs at once, and a new file with the same text is checked again."""

import contextlib
import hashlib
import os
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

LAUNCH = f"""#!{sys.executable}
import os, sys
with open(os.path.realpath(sys.argv[0]) + ".py", "rb") as script:
    exec(compile(script.read(), sys.argv[0], "exec"), {{"__name__": "__main__", "__file__": sys.argv[0]}})
"""
SHARED = Path(tempfile.gettempdir()) / "unreel-fake-programs"


def program(path: Path, python: str) -> None:
    """`path` runs `python` as if it were that file: its `__file__` and `sys.argv[0]` are `path`."""
    path.symlink_to(_entry(python, _checked_launcher()))


def _entry(python: str, launcher: Path) -> Path:
    entry = SHARED / hashlib.sha256(f"{launcher}\n{python}".encode()).hexdigest()
    _write_never_replacing(Path(f"{entry}.py"), python, 0o644)
    with contextlib.suppress(FileExistsError):
        os.link(launcher, entry)
    return entry


@cache
def _checked_launcher() -> Path:
    launcher = SHARED / f"launcher-{hashlib.sha256(LAUNCH.encode()).hexdigest()}"
    _write_never_replacing(launcher, LAUNCH, 0o755)
    subprocess.run([_entry("", launcher)], check=True)
    return launcher


def _write_never_replacing(file: Path, text: str, mode: int) -> None:
    if file.exists():
        return
    SHARED.mkdir(exist_ok=True)
    mine = file.with_name(f"{file.name}.{os.getpid()}")
    mine.write_text(text)
    mine.chmod(mode)
    with contextlib.suppress(FileExistsError):
        os.link(mine, file)
    mine.unlink()
