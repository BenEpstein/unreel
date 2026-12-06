import ast
import importlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE_NAME = re.compile(r"`([a-z]\w*(?:\.\w+)+)(?:\(\))?`")
TEST_NAME = re.compile(r"`(test_\w+)`")
REPO_PATH = re.compile(r"`((?:src|hooks|tests)/[\w./-]+)`")
FILE_SUFFIXES = {"py", "md", "json", "toml", "lock", "log", "sock", "tla", "cfg"}
NOT_OURS = {"os"}


def agent_docs() -> list[str]:
    skills = subprocess.run(["git", "ls-files", ".claude/skills"], cwd=ROOT, capture_output=True, text=True, check=True)
    return ["AGENTS.md", *(path for path in skills.stdout.split() if path.endswith("SKILL.md"))]


def modules() -> dict[str, str]:
    ours = {
        ".".join(path.relative_to(ROOT / "src").with_suffix("").parts).removesuffix(".__init__")
        for path in (ROOT / "src" / "unreel").rglob("*.py")
    }
    found = {name.rpartition(".")[2]: name for name in ours}
    return found | {
        path.stem: path.stem for folder in ("hooks", "tests/fakes") for path in (ROOT / folder).glob("*.py")
    }


def resolves(module: str, attributes: list[str]) -> bool:
    found: object = importlib.import_module(module)
    for attribute in attributes:
        if not hasattr(found, attribute):
            return False
        found = getattr(found, attribute)
    return True


def test_every_code_name_the_agent_docs_point_to_is_in_the_code():
    tests = {
        node.name
        for path in (ROOT / "tests").rglob("test_*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.FunctionDef)
    }
    ours = modules()
    missing = []
    for name in agent_docs():
        text = (ROOT / name).read_text()
        for dotted in CODE_NAME.findall(text):
            module, *attributes = dotted.split(".")
            if attributes[-1] in FILE_SUFFIXES or module in NOT_OURS:
                continue
            if module not in ours or not resolves(ours[module], attributes):
                missing.append(f"{name}: `{dotted}`")
        missing += [f"{name}: `{test}`" for test in TEST_NAME.findall(text) if test not in tests]
        missing += [f"{name}: `{path}`" for path in REPO_PATH.findall(text) if not (ROOT / path).exists()]
    assert missing == [], "name what holds the rule today"
