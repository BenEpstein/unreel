import re
import subprocess
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOT_IN_A_PATH = r"(?<![-/A-Za-z0-9]){}(?![-/A-Za-z0-9])"
BENCHMARK_FOLDER = '"bench"'
ROW_RETIRED_IN = (
    "hooks/",
    ".claude/skills/verify/",
    "CONTRIBUTING.md",
    "AGENTS.md",
    "tests/test_check.py",
    "tests/test_benchmark.py",
    "tests/test_public.py",
)
SKIPPED = ("tests/recordings/", "docs/images/")
WORDS_SKIPPED = ("GLOSSARY.md", "tests/test_words.py")


GLOSSARY_TERM = re.compile(r"(?P<term>[^,(]+?)\s*(?P<means_another_thing>\([^)]*\))?\s*(?:,|$)")


def avoided_everywhere(term: str, means_another_thing: str) -> bool:
    return " " in term and not means_another_thing and not term.endswith(" alone")


def avoided_terms() -> list[str]:
    return [
        found["term"].strip()
        for line in (ROOT / "GLOSSARY.md").read_text().splitlines()
        if line.startswith("_Avoid_:")
        for found in GLOSSARY_TERM.finditer(line.removeprefix("_Avoid_:"))
        if avoided_everywhere(found["term"].strip(), found["means_another_thing"] or "")
    ]


WORDS = re.compile(
    "|".join(
        [
            r"\b(?:quick|full) (?:check|set)s?\b",
            NOT_IN_A_PATH.format("bench"),
            *(rf"\b{re.escape(term)}\b" for term in avoided_terms()),
        ]
    ),
    re.IGNORECASE,
)
RULES: list[tuple[re.Pattern[str], Callable[[str], bool], str]] = [
    (WORDS, lambda name: not name.startswith(WORDS_SKIPPED), "use the glossary's words"),
    (
        re.compile(NOT_IN_A_PATH.format("rows?"), re.IGNORECASE),
        lambda name: name.startswith(ROW_RETIRED_IN),
        "use the glossary's words",
    ),
    (re.compile("[\u2013\u2014]"), lambda name: True, "an em or en dash, write a comma, colon or period"),
]


def test_tracked_text_uses_the_glossarys_words_and_no_dash():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    found = []
    for name in tracked.splitlines():
        path = ROOT / name
        if name.startswith(SKIPPED) or name.endswith(".png") or path.is_symlink():
            continue
        for n, line in enumerate(path.read_text().replace(BENCHMARK_FOLDER, "").splitlines(), 1):
            found += [
                f"{name}:{n}: {fix}: {line.strip()[:120]}"
                for kind, applies, fix in RULES
                if applies(name) and kind.search(line)
            ]
    assert found == []
