"""Checks the TLA+ specs in this folder with TLC. `fetch` once per Mac; `translate` after a PlusCal edit."""

import argparse
import ast
import hashlib
import importlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jdk4py import JAVA, JAVA_VERSION

HERE = Path(__file__).parent
VERSION = "1.7.4"
JAR = Path.home() / ".cache" / "unreel" / "tla" / f"tla2tools-{VERSION}.jar"
JAR_URL = f"https://github.com/tlaplus/tlaplus/releases/download/v{VERSION}/tla2tools.jar"
JAR_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
KEPT = JAR.parent / "outcomes"
FETCH = "uv run --locked python tests/formal/tlc.py fetch"
TRANSLATE = "uv run --locked python tests/formal/tlc.py translate"
# The code each spec describes, and its digest when the spec was last checked against it.
COVERED = {
    "Guard": {
        "unreel.model.guard:Job.run": "544705bd8bc8",
        "unreel.model.guard:_kill_group": "8a0edd31e10a",
        "unreel.model.guard:_kill_orphan": "58eba6d78d0e",
        "unreel.model.guard:_members": "053fe5b5127e",
        "unreel.model.guard:_start_time": "84d09b799e6c",
        "unreel.model.guard:_started": "0eb75d8be1c6",
        "unreel.model.guard:_still_alive": "1fca1a54bd89",
        "unreel.model.guard:kill_orphans": "9a0c4ca54d0f",
        "unreel.job:stop": "f75d457900cb",
        "unreel.job:wait_for_turn": "7269d28f4107",
        "unreel.machine:take_turn": "e4d3f1714acf",
        "unreel.store:write_atomic": "129ae9be2e12",
        "unreel.store:write_json": "7ae9387f6174",
    },
    "Beside": {
        "unreel.model.guard:Job.run": "544705bd8bc8",
        "unreel.model.guard:Job.beside": "9542c9ac612b",
        "unreel.model.guard:Job.check": "82aa0a5a482c",
        "unreel.model.guard:_Peaks.running": "49c99a3ab0c2",
        "unreel.model.guard:_Peaks.together": "91272ba0c985",
        "unreel.model.screen:Beside.language_known": "3814a46dde09",
        "unreel.model.screen:Beside.take": "042c8a582313",
        "unreel.model.screen:Beside.call_off": "0c5db3084a1e",
        "unreel.model.screen:_read_source": "aa6dad5b35f2",
        "unreel.model.screen:_vision": "c5a08e1d9cac",
        "unreel.model.screen:_ocr": "4632831c74ce",
        "unreel.model.screen:stage": "5a182cacdbd6",
        "unreel.model.words:transcribe": "74e0dc7e6298",
        "unreel.model.words:_hear": "c905d7ada492",
        "unreel.model.words:whisper_chunk": "211324ea40b4",
        "unreel.job:_pipeline": "a17789331166",
    },
    "Turn": {
        "unreel.cli:request": "bd76b193a09b",
        "unreel.cli:_refused": "297a73242588",
        "unreel.cli:_refuse_past_caps": "ef4b6d82cd4e",
        "unreel.cli:_start_worker": "6b6eac3f8f59",
        "unreel.store:admit": "5ed656f16910",
        "unreel.store:forget_unread": "9fca90ff5d87",
        "unreel.store:Record.forget": "12b6beb67789",
        "unreel.store:Record.fail_if_worker_died": "076e5e609544",
        "unreel.store:Record.crash": "08441128ae4b",
        "unreel.store:try_lock": "006dfea5599c",
        "unreel.store:is_locked": "1ebb29eccc32",
        "unreel.job:work": "92d119d859d4",
        "unreel.job:wait_for_turn": "7269d28f4107",
        "unreel.machine:admitting": "8f700ec286e3",
        "unreel.store:held": "cfee804ef077",
        "unreel.machine:announce": "ae71786e08ac",
        "unreel.machine:alive_runs": "6fcca541e820",
        "unreel.machine:take_turn": "e4d3f1714acf",
        "unreel.model.guard:Job.run": "544705bd8bc8",
        "unreel.job:stop": "f75d457900cb",
        "unreel.model.guard:kill_orphans": "9a0c4ca54d0f",
    },
}
# TLC's own advice for model checking; a small heap, so a check beside the tests leaves the Mac its memory.
JVM = ("-XX:+UseParallelGC", "-Xmx1g")
VIOLATED = re.compile(r"^Error: Invariant (\w+) is violated", re.MULTILINE)
TEMPORAL = "Error: Temporal properties were violated."
SECTION = re.compile(r"(?m)^(INVARIANTS|PROPERTIES)\n((?:    .*\n?)*)")
DEADLOCK = "Error: Deadlock reached."
PASSED = "Model checking completed. No error has been found."
STATE = re.compile(r"^State (\d+): <(\w+)[^>]*>\n((?:(?:/\\ |  ).*\n?)+)", re.MULTILINE)
LOOP = re.compile(r"^Back to state (\d+): <(\w+)", re.MULTILINE)
STUTTER = re.compile(r"^State (\d+): Stuttering", re.MULTILINE)
PC = re.compile(r'(\w+) (?::>|\|->) "(\w+)"')


@dataclass
class Outcome:
    broken: str | None
    output: str


def fingerprint(source: str) -> str:
    """Of what the code does: a comment or a layout change leaves it as it was."""
    return hashlib.sha256(ast.dump(ast.parse(textwrap.dedent(source))).encode()).hexdigest()[:12]


def digest(code: str) -> str:
    module, name = code.split(":")
    found: Any = importlib.import_module(module)
    for part in name.split("."):
        found = getattr(found, part)
    return fingerprint(inspect.getsource(found))


def path(output: str) -> list[str]:
    """TLC's trace as one numbered line per step: the label taken, the process that took it, and what it changed."""
    steps: list[str] = []
    before: dict[str, str] = {}
    for number, label, block in STATE.findall(output):
        lines = re.sub(r"\n\s+", " ", block.strip()).removeprefix("/\\ ").split("\n/\\ ")
        now = dict(line.split(" = ", 1) for line in lines)
        was = dict(PC.findall(before.get("pc", "")))
        moved = [process for process, at in PC.findall(now.get("pc", "")) if before and was.get(process) != at]
        changed = [f"{k} = {v}" for k, v in now.items() if before.get(k) != v and k != "pc"]
        who = f" ({', '.join(moved)})" if moved else ""
        steps.append(f"{number}. {label}{who}: {', '.join(changed) or 'no change'}")
        before = now
    if loop := LOOP.search(output):
        steps.append(f"{loop[2]}: back to step {loop[1]}, and round again for ever")
    if stutter := STUTTER.search(output):
        steps.append(f"{stutter[1]}. nothing changes, for ever")
    return steps


def jar() -> Path:
    if not JAR.exists():
        raise SystemExit(f"TLC is not on this Mac yet: run `{FETCH}` once")
    return JAR


def fetch() -> None:
    with urllib.request.urlopen(JAR_URL, timeout=60) as answer:
        body = answer.read()
    if (got := hashlib.sha256(body).hexdigest()) != JAR_SHA256:
        raise SystemExit(f"{JAR_URL} has sha256 {got}, expected {JAR_SHA256}")
    JAR.parent.mkdir(parents=True, exist_ok=True)
    part = JAR.with_suffix(".part")
    part.write_bytes(body)
    part.replace(JAR)


def _java(*args: str | Path, cwd: Path) -> str:
    # TLC unpacks its standard modules (Naturals.tla, ...) into java.io.tmpdir and deletes them when it ends, so
    # TLC runs side by side (pytest -n 4) must not share one.
    temp = f"-Djava.io.tmpdir={cwd}"
    done = subprocess.run(
        [JAVA, *JVM, temp, "-cp", jar(), *args], cwd=cwd, capture_output=True, text=True, check=False, timeout=900
    )
    return done.stdout + done.stderr


def translated(spec: str) -> str:
    """The spec's file with its PlusCal translated, as pcal.trans writes it."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / f"{spec}.tla"
        shutil.copy(HERE / f"{spec}.tla", copy)
        output = _java("pcal.trans", "-nocfg", copy.name, cwd=copy.parent)
        if "Translation completed" not in output:
            raise SystemExit(f"pcal.trans refused {spec}.tla:\n{output}")
        return copy.read_text()


def config(spec: str, constants: dict[str, bool | str], rule: str | None) -> str:
    text = (HERE / f"{spec}.cfg").read_text()
    for name, value in constants.items():
        tla = value if isinstance(value, str) else "TRUE" if value else "FALSE"
        set_to = f"    {name} = {tla}".replace("\\", r"\\")
        text, found = re.subn(rf"(?m)^    {name} = .+$", set_to, text)
        if not found:
            raise SystemExit(f"{spec}.cfg has no constant {name}")
    if rule is not None:
        section = next((kind for kind, names in rules(text).items() if rule in names), None)
        if section is None:
            raise SystemExit(f"{spec}.cfg lists no rule {rule}")
        text = SECTION.sub("", text) + f"{section}\n    {rule}\n"
    return text


def rules(cfg: str) -> dict[str, list[str]]:
    return {kind: re.findall(r"(?m)^    (\w+)$", names) for kind, names in SECTION.findall(cfg)}


def check(spec: str, constants: dict[str, bool | str] | None = None, rule: str | None = None) -> Outcome:
    """Checks the spec as committed under its .cfg, with these constants, and only this rule if one is named.

    TLC's answer depends only on the spec, the config and how TLC runs, so a finished check is kept by them and
    an unchanged one runs once per Mac."""
    cfg = config(spec, constants or {}, rule)
    tla = (HERE / f"{spec}.tla").read_text()
    runs_as = [
        JAR_SHA256,
        JAVA_VERSION,
        JVM,
        fingerprint(inspect.getsource(_java)),
        fingerprint(inspect.getsource(_tlc)),
    ]
    kept = KEPT / hashlib.sha256(json.dumps([spec, tla, cfg, runs_as]).encode()).hexdigest()
    if kept.exists():
        return outcome(spec, cfg, kept.read_text())
    output = _tlc(spec, tla, cfg)
    found = outcome(spec, cfg, output)
    KEPT.mkdir(exist_ok=True)
    part = kept.with_name(f"{kept.name}.{os.getpid()}")
    part.write_text(output)
    part.replace(kept)
    return found


def _tlc(spec: str, tla: str, cfg: str) -> str:
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        (work / f"{spec}.tla").write_text(tla)
        (work / f"{spec}.cfg").write_text(cfg)
        return _java("tlc2.TLC", "-workers", "1", "-metadir", work / "states", "-config", f"{spec}.cfg", spec, cwd=work)


def outcome(spec: str, cfg: str, output: str) -> Outcome:
    if violated := VIOLATED.search(output):
        return Outcome(violated[1], output)
    if TEMPORAL in output:
        # TLC does not name the property a behavior breaks.
        properties = rules(cfg).get("PROPERTIES", [])
        if len(properties) != 1:
            raise SystemExit(f"{spec}.cfg breaks one of {properties}: list one property, so a break names it")
        return Outcome(properties[0], output)
    if DEADLOCK in output:
        return Outcome("Deadlock", output)
    if PASSED not in output:
        raise SystemExit(f"TLC did not finish {spec}:\n{output}")
    return Outcome(None, output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("fetch", "translate"))
    if parser.parse_args().command == "fetch":
        fetch()
    else:
        for spec in COVERED:
            (HERE / f"{spec}.tla").write_text(translated(spec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
