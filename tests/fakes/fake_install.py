import json
from importlib import metadata
from pathlib import Path

import pytest

from unreel import machine


def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direct_url: dict[str, object] | None) -> None:
    info = tmp_path / "unreel-2.3.4.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.4\nName: unreel\nVersion: 2.3.4\n")
    if direct_url is not None:
        (info / "direct_url.json").write_text(json.dumps(direct_url))
    monkeypatch.setattr(machine, "_CHECKOUT", tmp_path / "site-packages")
    found = metadata.distribution
    monkeypatch.setattr(
        metadata, "distribution", lambda name: metadata.PathDistribution(info) if name == "unreel" else found(name)
    )
