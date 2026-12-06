import re
from pathlib import Path

import program

TESTS = Path(__file__).parent


def test_every_fake_program_a_test_writes_is_made_by_program():
    written = [path.name for path in TESTS.rglob("*.py") if re.search(r"[\"']#!", path.read_text())]
    assert written == ["program.py"], f"make each fake program with program.program(path, python): {program.__doc__}"
