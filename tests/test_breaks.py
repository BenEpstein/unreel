import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import breaks

RULE = """\
def owes(path):
    if path == "uv.lock":
        return ("short", "links")
    return ()


def never_called(ready):
    return not ready
"""
REAL = """\
from rule import owes


def test_a_lock_owes_the_short_and_link_journeys_and_a_cli_file_nothing():
    assert owes("uv.lock") == ("short", "links")
    assert owes("cli.py") == ()
"""
CANNOT_FAIL = """\
from rule import owes


def test_a_lock_owes_something():
    owes("uv.lock")
    owes("cli.py")
"""
EVERY_LINE = [
    (2, "condition always False"),
    (2, "condition always True"),
    (2, "Eq -> NotEq"),
    (3, "'short' left out"),
    (3, "'links' left out"),
]
EVERY_WEAKENING = [what for _, what in EVERY_LINE]


def git(repo, *args):
    settings = ("user.name=t", "user.email=t@t", "commit.gpgsign=false", "core.hooksPath=/dev/null")
    flags = [arg for setting in settings for arg in ("-c", setting)]
    return subprocess.run(["git", "-C", repo, *flags, *args], check=True, capture_output=True, text=True)


def a_pr(tmp_path, monkeypatch, files):
    """A repo whose PR commit writes `files` over a base, with the tests' conftest watching as unreel's does."""
    repo = tmp_path / "repo"
    hooks = Path(breaks.__file__).parent
    base_files = {
        "pyproject.toml": f'[tool.pytest.ini_options]\npythonpath = ["{hooks}"]\n',
        "tests/conftest.py": "import breaks\n\n\ndef pytest_configure(config):\n    breaks.watch(config)\n",
        "src/gone.py": "GONE = 1\n",
    }
    for files_now, message in ((base_files, "base"), (files, "the PR")):
        for name, text in files_now.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                (repo / name).unlink()
            else:
                (repo / name).write_text(text)
        if message == "base":
            git(repo, "init", "-q", "-b", "main")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", message)
    monkeypatch.chdir(repo)
    # As the editable install's .pth puts the checkout's own src on the path, never a copy's.
    monkeypatch.setenv("PYTHONPATH", str(repo / "src"))
    # Each pytest a break starts would load every installed plugin, more CPU than its own start, and it uses one.
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTEST_PLUGINS", "xdist.plugin")
    return repo, git(repo, "rev-parse", "HEAD~1").stdout.strip()


def breaks_of_the_pr(tmp_path, monkeypatch, test):
    a_pr(tmp_path, monkeypatch, {"src/rule.py": RULE, "tests/test_rule.py": test, "src/gone.py": None})
    done = subprocess.run(
        [sys.executable, breaks.__file__, "HEAD~1", "--workers", "2"], capture_output=True, text=True, check=False
    )
    return done.returncode, [line for line in done.stdout.splitlines() if line.startswith("src/")]


def test_a_test_that_checks_the_rule_catches_every_weakening_of_it(tmp_path, monkeypatch):
    assert breaks_of_the_pr(tmp_path, monkeypatch, REAL) == (0, [])


def test_a_test_that_cannot_fail_misses_every_weakening_of_the_rule_and_each_is_named(tmp_path, monkeypatch):
    named = [f"src/rule.py:{line} {what}: 1 tests ran it and none failed" for line, what in EVERY_LINE]
    code, said = breaks_of_the_pr(tmp_path, monkeypatch, CANNOT_FAIL)
    assert (code, sorted(said)) == (1, sorted(named))


def test_tests_that_fail_with_nothing_broken_stop_the_breaks(tmp_path, monkeypatch):
    failing = "from rule import owes\n\n\ndef test_wrong():\n    assert owes('uv.lock') == ()\n"
    a_pr(tmp_path, monkeypatch, {"src/rule.py": RULE, "tests/test_rule.py": failing})
    todo = [breaks.Break("src/rule.py", 2, "Eq -> NotEq", RULE, ("tests/test_rule.py::test_wrong",), 30)]
    with pytest.raises(SystemExit, match="fail in a copy of the commit with nothing broken"):
        breaks.run_all(todo, workers=1)


def gone(pid):
    """Whether a killed process is gone, once launchd has reaped it."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_a_break_past_its_limit_counts_as_caught_and_leaves_nothing_running(tmp_path, monkeypatch):
    repo, _ = a_pr(tmp_path, monkeypatch, {"src/rule.py": RULE, "tests/test_rule.py": REAL})
    pid = tmp_path / "pid"
    hangs = (
        "import subprocess, time\n"
        f"open({str(pid)!r}, 'w').write(str(subprocess.Popen(['sleep', '60']).pid))\n"
        "time.sleep(60)\n"
    )
    test = "tests/test_rule.py::test_a_lock_owes_the_short_and_link_journeys_and_a_cli_file_nothing"
    began = time.monotonic()
    assert breaks.caught(repo, breaks.Break("src/rule.py", 1, "left out", hangs, (test,), 3))
    assert time.monotonic() - began < 20
    assert gone(int(pid.read_text()))


def test_a_break_s_tests_run_under_a_cpu_limit_of_their_time(tmp_path):
    (tmp_path / "test_limit.py").write_text(
        "import resource\n\n\ndef test_limit():\n    assert resource.getrlimit(resource.RLIMIT_CPU) == (8, 8)\n"
    )
    assert breaks.run_tests(tmp_path, ("test_limit.py",), 7.5) == 0


def test_a_breaks_run_told_to_stop_takes_its_running_breaks_with_it(tmp_path):
    pid = tmp_path / "pid"
    (tmp_path / "test_hang.py").write_text(
        "import subprocess, time\n\n\ndef test_hang():\n"
        f"    open({str(pid)!r}, 'w').write(str(subprocess.Popen(['sleep', '60']).pid))\n"
        "    time.sleep(60)\n"
    )
    hooks = str(Path(breaks.__file__).parent)
    script = (
        f"import sys; sys.path.insert(0, {hooks!r}); import breaks; from pathlib import Path\n"
        f"breaks.stop_on_signals(); breaks.run_tests(Path({str(tmp_path)!r}), ('test_hang.py',), 60)"
    )
    run = subprocess.Popen([sys.executable, "-c", script])
    deadline = time.monotonic() + 20
    while not (pid.exists() and pid.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    run.send_signal(signal.SIGTERM)
    assert run.wait(10) == 128 + signal.SIGTERM
    assert gone(int(pid.read_text()))


def test_a_change_of_one_line_is_that_line_and_a_base_that_is_not_there_stops_the_breaks(tmp_path, monkeypatch):
    _, base = a_pr(tmp_path, monkeypatch, {"src/gone.py": "GONE = 2\n", "README.md": "words"})
    assert breaks.changed_lines(base) == {"src/gone.py": {1}}
    with pytest.raises(subprocess.CalledProcessError):
        breaks.changed_lines("0" * 40)


def test_a_break_that_stops_the_import_is_caught_and_the_file_put_back(tmp_path, monkeypatch):
    repo, _ = a_pr(tmp_path, monkeypatch, {"src/rule.py": RULE, "tests/test_rule.py": REAL})
    test = "tests/test_rule.py::test_a_lock_owes_the_short_and_link_journeys_and_a_cli_file_nothing"
    assert breaks.caught(repo, breaks.Break("src/rule.py", 1, "left out", "def owes(:\n", (test,), 30))
    assert (repo / "src/rule.py").read_text() == RULE


def test_a_break_that_drops_a_test_s_parameter_is_judged_by_the_rest_of_that_test(tmp_path, monkeypatch):
    each = (
        "import pytest\nfrom rule import NAMES\n\n\n@pytest.mark.parametrize('name', NAMES)\n"
        "def test_each(name):\n    assert name\n\n\ndef test_all():\n    assert NAMES == ('short', 'links')\n"
    )
    repo, _ = a_pr(tmp_path, monkeypatch, {"src/rule.py": 'NAMES = ("short", "links")\n', "tests/test_rule.py": each})

    def caught(*tests):
        return breaks.caught(
            repo, breaks.Break("src/rule.py", 1, "'links' left out", 'NAMES = ("short",)\n', tests, 30)
        )

    assert not caught("tests/test_rule.py::test_each[links]")
    assert caught("tests/test_rule.py::test_each[links]", "tests/test_rule.py::test_all")


def test_the_breaks_read_the_commit_not_the_files_on_disk(tmp_path, monkeypatch):
    repo, base = a_pr(tmp_path, monkeypatch, {"src/rule.py": RULE, "tests/test_rule.py": REAL})
    (repo / "src/rule.py").write_text("x = 1\n" * 9)
    ran = breaks.Ran({f"src/rule.py:{line}": {"t"} for line in range(1, 9)}, {"t": 1.0})
    todo = breaks.plan(breaks.changed_lines(base), ran)
    assert sorted((b.line, b.what) for b in todo) == sorted([*EVERY_LINE, (8, "not dropped")])


def whats(source):
    return [what for _, _, what, _ in breaks.breaks_of(source, set(range(1, source.count("\n") + 2)))]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x = a == 1", ["Eq -> NotEq"]),
        ("x = a and b", ["And -> Or", "part 1 of 2 dropped", "part 2 of 2 dropped"]),
        ("x = not a", ["not dropped"]),
        ("x = True", ["True -> False"]),
        ("x = y if a else b", ["condition always False", "condition always True"]),
        ("if a:\n    f()", ["condition always False", "condition always True", "left out"]),
        ("while a:\n    f()", ["condition always False", "condition always True", "left out"]),
        ("raise E", ["left out"]),
        ("x += 1", ["left out"]),
        ('x = ["short", "a b", "", 3]', ["'short' left out"]),
        ('x = {"a", "b"}', ["'a' left out", "'b' left out"]),
        ("wait_s = 3", []),
        ("f(a, True)", ["left out", "True -> False"]),
        ("f(exist_ok=True)", ["left out"]),
        ('print("a", a == 1)', []),
        ('x = f"{a == 1}"', []),
        ("def f(a=True):\n    return a", []),
        ('def f(a: Literal["a", "b"]) -> Literal["a", "b"]:\n    return a', []),
        ('x: Literal["a", "b"] = "a"', []),
        ('"""A docstring."""', []),
        ("x = a or b", ["Or -> And", "part 1 of 2 dropped", "part 2 of 2 dropped"]),
        ("x = -a", []),
        ('x = ("a",)', []),
        ('x = [a, "b"]', ["'b' left out"]),
        ('SIZES = {"a": 1}', []),
        ('Kind = Literal["a", "b"]', []),
        ("x = d[1]", []),
        ('if __name__ == "__main__":\n    sys.exit(main(1))', []),
    ],
)
def test_a_break_weakens_a_rule_and_leaves_types_defaults_messages_flags_and_numbers(source, expected):
    assert whats(source) == expected


@pytest.mark.parametrize(
    ("source", "broken"),
    [
        ("x = a and b and c", ["x = a or b or c", "x = b and c", "x = a and c", "x = a and b"]),
        ("x = True", ["x = False"]),
        ("x = a < b < c", ["x = a <= b < c", "x = a < b <= c"]),
        ('x = ("a", None, ...)', ["x = (None, ...)"]),
        ('x = {"a", "b"}', ["x = {'b'}", "x = {'a'}"]),
        ('x = ("a", "b")', ["x = ('b',)", "x = ('a',)"]),
    ],
)
def test_each_break_is_the_edit_it_names(source, broken):
    assert [text.strip() for _, _, _, text in breaks.breaks_of(source, {1})] == broken


def test_a_rule_on_a_continuation_line_is_broken_where_it_changed():
    source = 'x = (\n    "short",\n    "links",\n)\nif (a\n        and b):\n    f()\n'
    assert [(line, what) for line, _, what, _ in breaks.breaks_of(source, {3, 6})] == [
        (5, "condition always False"),
        (5, "condition always True"),
        (3, "'links' left out"),
        (5, "And -> Or"),
        (6, "part 2 of 2 dropped"),
    ]


def test_a_break_in_a_function_runs_only_the_tests_that_ran_its_lines_given_thrice_their_time():
    text = "def owes(path):\n    if (path\n            == 'uv.lock'):\n        return not path\n    return 2\n"
    seen = breaks.Ran({"src/rule.py:3": {"tests/a.py::lock"}, "src/rule.py:5": {"b"}}, {"tests/a.py::lock": 2.0})
    todo = breaks.plan_file("src/rule.py", text, {2, 3, 4}, seen)
    assert [(b.what, b.tests, b.limit_s) for b in todo] == [
        ("condition always False", ("tests/a.py::lock",), 30 + 3 * 2.0),
        ("condition always True", ("tests/a.py::lock",), 30 + 3 * 2.0),
        ("Eq -> NotEq", ("tests/a.py::lock",), 30 + 3 * 2.0),
    ]


def test_a_rule_at_the_top_of_a_module_is_held_by_every_test_that_ran_its_file():
    lines = {"src/rule.py:2": {"tests/a.py::one"}, "src/rule.py:5": {"tests/b.py::two"}, "src/other.py:1": {"c"}}
    seen = breaks.Ran(lines, {"tests/a.py::one": 1.0, "tests/b.py::two": 2.0, "c": 4.0})
    text = 'def owes():\n    return OWES\nOWES = ("short", "links")\n'
    found = [(b.what, b.tests, b.limit_s) for b in breaks.plan_file("src/rule.py", text, {3}, seen)]
    both = ("tests/a.py::one", "tests/b.py::two")
    assert found == [("'short' left out", both, 30 + 3 * 3.0), ("'links' left out", both, 30 + 3 * 3.0)]
