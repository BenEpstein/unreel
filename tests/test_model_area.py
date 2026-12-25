import ast
import re
from dataclasses import asdict
from pathlib import Path

import pytest
from model_warning import MODEL_WORDS

from unreel.model import limits, words
from unreel.settings import FIXED, Settings
from unreel.sites import SITES, TIKTOK

SRC = Path(__file__).resolve().parents[1] / "src" / "unreel"
AREA = SRC / "model"
LIMITS = {name.lower(): value for name, value in vars(limits).items() if name.isupper()}
MODEL_FILES = ("whisper_cli", "llama_server", "ocr_tool", r"pins\.(DEFAULTS?|VAD|SURYA|EVERY_DEFAULT)")
PROGRAMS = ("whisper-cli", "llama-server", "unreel-ocr", r"unreel\.model\.surya_child")
GUARD_WORDS = ("rusage", "footprint", "killpg")
YT_DLP_FORMATS = (r'"-f"', r'"-S"', "--format")
NAMES_OUTSIDE = {
    "settings.py": (*LIMITS, *MODEL_FILES, "whisper-cli", "llama-server", "unreel-ocr"),
    "setup.py": MODEL_FILES,
}


def test_the_model_area_is_the_code_that_shapes_what_a_model_hears_and_sees_and_its_limits_and_guards():
    assert sorted(path.name for path in AREA.iterdir() if path.name != "__pycache__") == [
        "__init__.py",
        "guard.py",
        "limits.py",
        "models.py",
        "ocr.swift",
        "pdf.py",
        "pins.py",
        "screen.py",
        "surya_child.py",
        "suspect.py",
        "words.py",
    ]


def outside_the_area_naming(names: tuple[str, ...]) -> dict[str, list[str]]:
    found = {}
    for file in sorted(SRC.rglob("*")):
        if AREA in file.parents or file.suffix not in (".py", ".swift"):
            continue
        named = sorted({name for name in names if re.search(name, file.read_text(), re.IGNORECASE)})
        if named:
            found[file.name] = named
    return found


def test_only_settings_and_setup_name_a_model_or_a_limit_outside_the_area_and_nothing_outside_guards_memory():
    assert outside_the_area_naming((*LIMITS, *MODEL_FILES, *PROGRAMS, *GUARD_WORDS, *YT_DLP_FORMATS)) == {
        name: sorted(names) for name, names in NAMES_OUTSIDE.items()
    }


def imports(file: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (f"{node.module}." if node.module else "")
            found += [module + alias.name for alias in node.names]
    return found


def test_only_a_child_file_loads_a_model_library_and_no_file_imports_a_child_file():
    wrong = []
    for file in sorted(SRC.rglob("*.py")):
        for name in imports(file):
            parts = name.split(".")
            if any(part.endswith("_child") for part in parts):
                wrong.append(f"{file.name} imports {name}: run it as its own process with guard.Job.run")
            if MODEL_WORDS.search(parts[0]) and not file.stem.endswith("_child"):
                wrong.append(f"{file.name} imports {name}: load it in a *_child.py file, run with guard.Job.run")
    assert wrong == [], "a model runs in its own process, so its memory limit can stop it"


def test_each_limit_s_default_is_the_model_areas():
    defaults = {**asdict(Settings()), **{name: value for name, (value, _) in FIXED.items()}}
    assert {name: defaults[name] for name in LIMITS} == LIMITS


@pytest.mark.parametrize("site", SITES, ids=lambda site: site.hosts[0])
def test_the_words_are_heard_from_the_sound_alone_except_on_tiktok(site):
    heard = "b[vcodec!=?none]" if site is TIKTOK else "bestaudio/best"
    assert words.download_format(site) == ["-f", heard]
