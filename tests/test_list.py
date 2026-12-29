import json

from unreel import cli
from unreel.settings import Settings
from unreel.store import Record


def test_list_last_gives_the_records_that_changed_last_newest_first(tmp_path):
    settings = Settings(library=tmp_path)
    changed = {
        "old": "2026-12-01T10:00:00+0200",
        "morning": "2026-12-03T09:00:00+0200",
        "utc": "2026-12-03T08:30:00+0000",
    }
    for id, updated in changed.items():
        record = Record(settings, id)
        record.folder.mkdir()
        record.update(state="done", stage="record", error=None, source={"ref": id}, gaps=[])
        record.status_file.write_text(json.dumps(json.loads(record.status_file.read_text()) | {"updated": updated}))
    assert [row["id"] for row in cli.listing(settings, None, False, 2)] == ["utc", "morning"]
    assert [row["id"] for row in cli.listing(settings, None, False)] == ["morning", "old", "utc"]


def test_list_says_a_running_record_whose_worker_died_crashed(tmp_path):
    record = Record(Settings(library=tmp_path), "abc")
    record.folder.mkdir()
    record.update(state="running", stage="words", progress=None, error=None, attempts=1, source={"ref": "x"}, gaps=[])
    [row] = cli.listing(record.settings, None, False)
    assert (row["state"], row["error"]["reason"]) == ("failed", "crashed")
