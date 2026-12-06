import re
from pathlib import Path

import pytest

from unreel.settings import Settings

ROOT = Path(__file__).parents[1]
FENCED = re.compile(r"^[ \t]*```\w*\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)
COMMAND = re.compile(r"^[ \t]*(?:\$ )?unreel ([a-z]\w*)", re.MULTILINE)
INLINE = re.compile(r"`unreel ([a-z]\w*)")


def documented_commands() -> list[str]:
    pages = [ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]
    texts = [page.read_text() for page in pages]
    fenced = {command for text in texts for block in FENCED.findall(text) for command in COMMAND.findall(block)}
    return sorted(fenced | {command for text in texts for command in INLINE.findall(text)})


@pytest.mark.parametrize("command", documented_commands())
def test_each_command_the_docs_name_runs_as_that_command_not_as_a_link(command, tmp_path, run_cli, capsys):
    with pytest.raises(SystemExit):
        run_cli(Settings(library=tmp_path / "library", tools=tmp_path / "tools"), command, "--help")
    usage = capsys.readouterr().out.split("\n\n")[0]
    assert re.search(rf"}} \.\.\. {command}\s", usage), usage
