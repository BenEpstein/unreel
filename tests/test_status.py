import re

import pytest

from unreel import cli
from unreel.settings import Settings


def test_status_help_explains_every_field_status_prints(tmp_path, run_cli, capsys):
    settings = Settings(library=tmp_path / "library")
    printed = cli.status(settings)
    with pytest.raises(SystemExit):
        run_cli(settings, "status", "--help")
    explained = re.findall(r"^  (\w+) ", capsys.readouterr().out.split("Fields:")[1], re.MULTILINE)
    assert sorted(explained) == sorted(printed)
