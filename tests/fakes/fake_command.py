import json
from pathlib import Path
from typing import Any

STUB = """import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
with (here / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
with (here / "callers.jsonl").open("a") as callers:
    callers.write(json.dumps(os.environ.get("UNREEL_CALLER")) + "\\n")
answer = json.loads((here / "answer.json").read_text())
sys.stdout.write(answer["out"])
sys.stderr.write(answer["err"])
sys.exit(answer["code"])
"""


class Command:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "stub.py").write_text(STUB)
        self.answer()

    def answer(self, out: str = "", err: str = "", code: int = 0) -> None:
        (self.folder / "answer.json").write_text(json.dumps({"out": out, "err": err, "code": code}))

    def record(self, record: dict[str, Any]) -> None:
        self.answer(json.dumps(record))

    def calls(self) -> list[list[str]]:
        file = self.folder / "calls.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def callers(self) -> list[dict[str, Any] | None]:
        file = self.folder / "callers.jsonl"
        said = [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []
        return [json.loads(caller) if caller else None for caller in said]
