from types import SimpleNamespace

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test

from unreel import fetch, machine
from unreel.model import guard
from unreel.model.guard import Job
from unreel.settings import INSTAGRAM_GAP_TESTED_S, Settings
from unreel.store import Failure, Record

# The tested gap, and a library that set a longer one: the stamp is one per Mac, shared by both.
GAPS = (INSTAGRAM_GAP_TESTED_S, 40)
# Quarter seconds add up exactly in binary, so a read the code paced right is never a rounding error short.
SECONDS = st.integers(0, 4 * 90).map(lambda quarters: quarters / 4)
ORDERS = settings(derandomize=True, max_examples=300, database=None, deadline=None)


def test_two_instagram_reads_are_never_closer_than_the_gap_in_any_order_of_jobs(tmp_path, monkeypatch):
    """The turn makes the reads one at a time. This checks the stamp in every order of them."""
    clock = SimpleNamespace(now=1_800_000_000.0)

    def wait(seconds):
        clock.now += seconds

    monkeypatch.setattr(fetch, "time", SimpleNamespace(time=lambda: clock.now))
    monkeypatch.setattr(guard, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=wait))
    records = [Record(Settings(library=tmp_path / str(gap), instagram_gap_s=gap), "abc") for gap in GAPS]
    for record in records:
        record.folder.mkdir(parents=True)

    class Reads(RuleBasedStateMachine):
        def __init__(self):
            super().__init__()
            machine.instagram_stamp().unlink(missing_ok=True)
            self.reads: list[tuple[float, int]] = []

        @rule(library=st.sampled_from(range(len(GAPS))), takes=SECONDS)
        def a_job_reads_an_instagram_link(self, library, takes):
            fetch._pace_instagram(Job(records[library], clock.now + 10**6, -1))
            self.reads.append((clock.now, GAPS[library]))
            wait(takes)

        @rule(library=st.sampled_from(range(len(GAPS))), limit=SECONDS)
        def a_job_ends_before_its_read(self, library, limit):
            try:
                fetch._pace_instagram(Job(records[library], clock.now + limit, -1))
            except Failure as stopped:
                assert stopped.reason == "timeout"

        @rule(seconds=SECONDS)
        def time_passes(self, seconds):
            wait(seconds)

        @rule()
        def the_stamp_is_lost(self):
            machine.instagram_stamp().unlink(missing_ok=True)

        @invariant()
        def each_read_is_its_librarys_gap_after_the_last(self):
            for (before, _), (after, gap) in zip(self.reads, self.reads[1:], strict=False):
                assert after - before >= gap

    run_state_machine_as_test(Reads, settings=ORDERS)
