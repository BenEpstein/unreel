"""A pytest plugin: a test still running after `hung_after_s` dumps every thread's stack and ends its process, so a hang
names itself and fails instead of holding the Mac."""

import faulthandler
import os

import pytest

STDERR = pytest.StashKey[int]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini("hung_after_s", "seconds a test may run before it counts as hung")


def pytest_configure(config: pytest.Config) -> None:
    # pytest captures fd 2 while a test runs, and a process that ends there loses what it wrote.
    config.stash[STDERR] = os.dup(2)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> object:
    after_s = float(item.config.getini("hung_after_s"))
    faulthandler.dump_traceback_later(after_s, exit=True, file=item.config.stash[STDERR])
    try:
        return (yield)
    finally:
        faulthandler.cancel_dump_traceback_later()
