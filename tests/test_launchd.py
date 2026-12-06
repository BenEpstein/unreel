import plistlib

import pytest

from unreel import launchd

LABEL = "unreel.test"


def agent(program: str) -> bytes:
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": [program]})


def test_put_waits_until_launchd_lets_go_of_the_old_job_before_it_loads_the_new(fakes, monkeypatch):
    waited: list[float] = []
    monkeypatch.setattr(launchd, "sleep", waited.append)
    launchd.put(LABEL, agent("/bin/old"))
    fakes.stays_after_bootout({f"{fakes.domain()}/{LABEL}": 3})
    launchd.put(LABEL, agent("/bin/new"))
    assert waited == [0.1, 0.1, 0.1]
    assert fakes.loaded() == {f"{fakes.domain()}/{LABEL}": str(launchd.file(LABEL))}
    assert plistlib.loads(launchd.file(LABEL).read_bytes())["ProgramArguments"] == ["/bin/new"]


def test_a_job_launchd_keeps_past_the_limit_fails_with_how_to_see_it_and_loads_nothing(fakes, monkeypatch):
    waited: list[float] = []
    monkeypatch.setattr(launchd, "sleep", waited.append)
    monkeypatch.setattr(launchd, "GONE_LIMIT_S", 1)
    launchd.put(LABEL, agent("/bin/old"))
    fakes.stays_after_bootout({f"{fakes.domain()}/{LABEL}": 1000})
    said = rf"launchd still has {LABEL} after 1 s of waiting since its bootout: `launchctl print gui/"
    with pytest.raises(SystemExit, match=said):
        launchd.put(LABEL, agent("/bin/new"))
    assert len(waited) == 10
    assert [call[1] for call in fakes.writes()] == ["bootstrap", "bootout"]
