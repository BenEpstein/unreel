import re
from dataclasses import asdict
from pathlib import Path

import pytest

from unreel.model import limits, words
from unreel.settings import FIXED, Settings
from unreel.sites import SITES, TIKTOK

SRC = Path(__file__).resolve().parents[1] / "src" / "unreel"
AREA = SRC / "model"
LIMITS = {name.lower(): value for name, value in vars(limits).items() if name.isupper()}
MODEL_FILES = ("whisper_cli", "llama_server", "ocr_tool", r"pins\.(DEFAULTS?|VAD|SURYA|EVERY_DEFAULT)")
PROGRAMS = ("whisper-cli", "llama-server", "unreel-ocr", r"unreel\.model\.surya")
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
        "surya.py",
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


def test_each_limit_s_default_is_the_model_areas():
    defaults = {**asdict(Settings()), **{name: value for name, (value, _) in FIXED.items()}}
    assert {name: defaults[name] for name in LIMITS} == LIMITS


@pytest.mark.parametrize("site", SITES, ids=lambda site: site.hosts[0])
def test_the_words_are_heard_from_the_sound_alone_except_on_tiktok(site):
    heard = "b[vcodec!=?none]" if site is TIKTOK else "bestaudio/best"
    assert words.download_format(site) == ["-f", heard]
