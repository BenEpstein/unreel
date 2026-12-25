"""Breaks: each line of code a branch changes, broken on purpose one small edit at a time.

The tests run once with `Seen` on, which notes which test ran which changed line. Each break then runs only the tests
that ran its line, in a copy of the commit. A break no test catches is a test that cannot fail: the rule on that line
could be weakened and every test would stay green. A changed line no test runs cannot be broken.

Run from a clean checkout with `uv run --locked python hooks/breaks.py [<base>]`, against origin/main by default. It
names each break no test caught, and exits 1 when there is one. The check does not run it.
"""

import argparse
import ast
import contextlib
import json
import math
import os
import re
import resource
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from types import CodeType
from typing import NamedTuple, cast

import pytest

FILES = "BREAKS_FILES"
SEEN = "BREAKS_SEEN"
WORKERS = 4
STARTUP_S = 30
UNBROKEN_LIMIT_S = 900
GONE = re.compile(r"^ERROR: not found: ", re.MULTILINE)
NAME = re.compile(r"[A-Za-z][\w.-]*")
LIVE: set[int] = set()
FLIP: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}


class Seen:
    """A pytest plugin: which test ran which line of the changed files, in pytest's own process."""

    def __init__(self, folder: Path, root: Path, files: list[str]) -> None:
        self.folder = folder
        self.files = {str((root / name).resolve()): name for name in files}
        self.lines: dict[str, set[str]] = {}
        self.seconds: dict[str, float] = {}
        self.now: set[str] | None = None
        tool = sys.monitoring.COVERAGE_ID
        sys.monitoring.use_tool_id(tool, "breaks")
        sys.monitoring.register_callback(tool, sys.monitoring.events.LINE, self.line)
        sys.monitoring.set_events(tool, sys.monitoring.events.LINE)

    def line(self, code: CodeType, line: int) -> object:
        name = self.files.get(code.co_filename)
        if name is None or code.co_qualname.startswith("Seen."):
            return sys.monitoring.DISABLE
        if self.now is not None:
            self.now.add(f"{name}:{line}")
        return None

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, object, object]:
        self.now, began = self.lines.setdefault(item.nodeid, set()), time.monotonic()
        try:
            return (yield)
        finally:
            self.now = None
            self.seconds[item.nodeid] = time.monotonic() - began

    def pytest_sessionfinish(self) -> None:
        sys.monitoring.set_events(sys.monitoring.COVERAGE_ID, 0)
        sys.monitoring.free_tool_id(sys.monitoring.COVERAGE_ID)
        if self.lines:
            self.folder.mkdir(parents=True, exist_ok=True)
            lines = {test: sorted(lines) for test, lines in self.lines.items() if lines}
            seen = {"lines": lines, "seconds": {test: self.seconds[test] for test in lines}}
            (self.folder / f"{os.getpid()}.json").write_text(json.dumps(seen))


def watch(config: pytest.Config) -> None:
    """Note which test runs which changed line when the run asks for it, in pytest's process and each worker."""
    if SEEN in os.environ:
        config.pluginmanager.register(
            Seen(Path(os.environ[SEEN]), config.rootpath, os.environ[FILES].split(os.pathsep)), "breaks-seen"
        )


class Break(NamedTuple):
    path: str
    line: int
    what: str
    source: str
    tests: tuple[str, ...]
    limit_s: float


class Ran(NamedTuple):
    """Which tests ran each changed line, as `path:line`, and how long each test took."""

    lines: dict[str, set[str]]
    seconds: dict[str, float]


def git(*args: str) -> str:
    return subprocess.run(["/usr/bin/git", *args], capture_output=True, text=True, check=True).stdout


def is_code(path: str) -> bool:
    return path.endswith(".py") and not path.startswith("tests/")


def changed_lines(base: str) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    path = ""
    for line in git("diff", "-U0", "--no-renames", f"{base}...HEAD").splitlines():
        if line.startswith("+++ "):
            path = line.removeprefix("+++ b/")
        elif line.startswith("@@") and is_code(path):
            start, _, count = line.split()[2].removeprefix("+").partition(",")
            found.setdefault(path, set()).update(range(int(start), int(start) + int(count or 1)))
    return {path: lines for path, lines in found.items() if lines}


def left_alone(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """A type, a default argument, a message, a print, a docstring, the main guard or a flag passed by name:
    a test that pinned any of them would be slop."""
    if isinstance(node, ast.Constant) and isinstance(parents.get(node), ast.keyword):
        return True
    at: ast.AST | None = node
    while at is not None:
        if isinstance(at, (ast.arguments, ast.JoinedStr)) or is_main_guard(at) or is_print(at):
            return True
        if isinstance(at, ast.Subscript) and ast.unparse(at.value) == "Literal":
            return True
        if isinstance(at, ast.Expr) and isinstance(at.value, ast.Constant):
            return True
        at = parents.get(at)
    return False


def edits(node: ast.stmt | ast.expr) -> Iterator[tuple[ast.stmt | ast.expr, ast.stmt | ast.expr, str, ast.AST]]:
    """What a weakened rule looks like: a test dropped, flipped or always one way, a step or a name left
    out. Each is the node it replaces, the part of it the edit is about, what it does, and the node put in
    its place."""
    if isinstance(node, ast.Compare):
        for i, op in enumerate(node.ops):
            if (flipped := FLIP.get(type(op))) is not None:
                yield (
                    node,
                    node,
                    f"{type(op).__name__} -> {flipped.__name__}",
                    ast.Compare(node.left, [*node.ops[:i], flipped(), *node.ops[i + 1 :]], node.comparators),
                )
    elif isinstance(node, ast.BoolOp):
        other = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        yield node, node, f"{type(node.op).__name__} -> {type(other).__name__}", ast.BoolOp(other, node.values)
        for i in range(len(node.values)):
            rest = [*node.values[:i], *node.values[i + 1 :]]
            yield node, node.values[i], f"part {i + 1} of {len(node.values)} dropped", ast.BoolOp(node.op, rest)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield node, node, "not dropped", node.operand
    elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
        yield node, node, f"{node.value} -> {not node.value}", ast.Constant(not node.value)
    elif isinstance(node, (ast.Tuple, ast.List, ast.Set)) and len(node.elts) > 1:
        for i, elt in enumerate(node.elts):
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and NAME.fullmatch(elt.value):
                rest = [*node.elts[:i], *node.elts[i + 1 :]]
                yield (
                    node,
                    elt,
                    f"{elt.value!r} left out",
                    ast.Set(rest) if isinstance(node, ast.Set) else type(node)(rest, ast.Load()),
                )
    if isinstance(node, (ast.If, ast.While, ast.IfExp)) and not isinstance(node.test, ast.Constant):
        for value in (False, True):
            yield node.test, node.test, f"condition always {value}", ast.Constant(value)
    if isinstance(node, (ast.Expr, ast.Raise, ast.AugAssign)):
        yield node, node, "left out", ast.Pass()


def is_main_guard(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)


def is_print(node: ast.AST) -> bool:
    """Output for a person, not a rule."""
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == "print"


def replaced(tree: ast.Module, parents: dict[ast.AST, ast.AST], old: ast.AST, new: ast.AST) -> str:
    """The file's text with one node swapped, then the tree put back as it was."""
    parent = parents[old]
    for name, value in ast.iter_fields(parent):
        if value is old:
            setattr(parent, name, new)
            try:
                return ast.unparse(tree)
            finally:
                setattr(parent, name, old)
        if isinstance(value, list) and any(item is old for item in value):
            i = next(i for i, item in enumerate(value) if item is old)
            value[i] = new
            try:
                return ast.unparse(tree)
            finally:
                value[i] = old
    raise AssertionError(f"{old} is not a child of {parent}")


def breaks_of(text: str, lines: set[int]) -> Iterator[tuple[int, range, str, str]]:
    """Each break of a changed line, as the first line of what it edits, the lines of the node it replaces,
    what it does, and the whole file with it. A rule on a continuation line counts as changed."""
    tree = ast.parse(text)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def changed(node: ast.stmt | ast.expr) -> bool:
        return not lines.isdisjoint(range(node.lineno, cast(int, node.end_lineno) + 1))

    for node in list(ast.walk(tree)):
        if isinstance(node, (ast.stmt, ast.expr)) and changed(node) and not left_alone(node, parents):
            for old, at, what, new in edits(node):
                if changed(at):
                    yield at.lineno, span(old), what, replaced(tree, parents, old, new)


def span(node: ast.stmt | ast.expr) -> range:
    return range(node.lineno, cast(int, node.end_lineno) + 1)


def function_lines(text: str) -> set[int]:
    """The lines that run when a function is called, not when its module is imported. A body on the `def` line
    is left out: a call runs it without the line event that comes with a new line."""
    return {
        line
        for node in ast.walk(ast.parse(text))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for line in range(node.lineno + 1, cast(int, node.end_lineno) + 1)
        if line >= node.body[0].lineno
    }


def read_seen(folder: Path) -> Ran:
    ran = Ran({}, {})
    for file in folder.glob("*.json"):
        seen = json.loads(file.read_text())
        ran.seconds.update(seen["seconds"])
        for test, lines in seen["lines"].items():
            for line in lines:
                ran.lines.setdefault(line, set()).add(test)
    return ran


def plan(changed: dict[str, set[int]], ran: Ran) -> list[Break]:
    return [
        b for path, lines in sorted(changed.items()) for b in plan_file(path, git("show", f"HEAD:{path}"), lines, ran)
    ]


def plan_file(path: str, text: str, lines: set[int], ran: Ran) -> list[Break]:
    in_function = function_lines(text)
    whole_file = {test for line, tests in ran.lines.items() if line.rpartition(":")[0] == path for test in tests}
    todo: list[Break] = []
    for first, node, what, source in breaks_of(text, lines):
        if first in in_function:
            tests = {test for line in node for test in ran.lines.get(f"{path}:{line}", ())}
        else:
            tests = whole_file
        if tests:
            # A break that makes its tests run three times as long has broken them, as a loop that never ends does.
            limit_s = STARTUP_S + 3 * sum(ran.seconds[test] for test in tests)
            todo.append(Break(path, first, what, source, tuple(sorted(tests)), limit_s))
    return todo


def run_tests(
    copy: Path, tests: tuple[str, ...], limit_s: float, *more: str, said: Path = Path(os.devnull)
) -> int | None:
    """pytest's exit code on these tests in a copy, or None past the limit."""
    # A copy's tests never write to the folder of a watched run this one sits in.
    env = {name: value for name, value in os.environ.items() if name != SEEN}
    env |= {"PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *more, *tests]
    # A break left behind by a killed `breaks.py` must not spin for good on a machine that runs other work.
    # A shell refuses to raise its CPU limit, as a break's tests of `run_all` ask from inside a break's own limit.
    cpu_s = min(math.ceil(limit_s), resource.getrlimit(resource.RLIMIT_CPU)[1])
    limited = ["/bin/sh", "-c", f'ulimit -t {cpu_s} && exec "$@"', "sh", *command]
    with (
        said.open("w") as out,
        subprocess.Popen(
            limited, cwd=copy, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
        ) as run,
    ):
        LIVE.add(run.pid)
        try:
            return run.wait(limit_s)
        except subprocess.TimeoutExpired:
            return None
        finally:
            LIVE.discard(run.pid)
            # macOS answers EPERM when the group holds only zombies.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(run.pid, signal.SIGKILL)


def stop_on_signals() -> None:
    """A `breaks.py` told to stop takes its running breaks with it."""

    def stop(signum: int, _: object) -> None:
        for pid in list(LIVE):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)
        os._exit(128 + signum)

    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, stop)


def caught(copy: Path, b: Break) -> bool:
    file = copy / b.path
    original = file.read_text()
    file.write_text(b.source)
    said = copy.with_suffix(".said")
    try:
        code = run_tests(copy, b.tests, b.limit_s, said=said)
        # The unbroken run found every test, so only the break hid one: by changing a test's parameters,
        # or by stopping the import. The whole of each test function tells which.
        if GONE.search(said.read_text()):
            code = run_tests(copy, tuple(sorted({test.partition("[")[0] for test in b.tests})), b.limit_s)
    finally:
        file.write_text(original)
    return code != 0


def run_all(todo: list[Break], workers: int) -> list[Break]:
    """The breaks no test caught, each run in its own copy of the commit."""
    with tempfile.TemporaryDirectory(prefix="breaks-") as folder:
        copies: Queue[Path] = Queue()
        head = git("rev-parse", "HEAD").strip()
        for i in range(workers):
            copy = Path(folder) / str(i)
            # A clone, not an archive: unreel reads its version from the checkout's git.
            git("clone", "-q", "--shared", "--no-checkout", ".", str(copy))
            git("-C", str(copy), "checkout", "-q", "--detach", head)
            copies.put(copy)
        every = tuple(sorted({test for b in todo for test in b.tests}))
        said = Path(folder) / "unbroken.txt"
        if run_tests(copies.queue[0], every, UNBROKEN_LIMIT_S, "-n", str(workers), said=said) != 0:
            print(said.read_text()[-3000:], file=sys.stderr)
            raise SystemExit(
                "breaks: the tests fail in a copy of the commit with nothing broken, so a break proves nothing"
            )

        def one(b: Break) -> Break | None:
            copy = copies.get()
            try:
                return None if caught(copy, b) else b
            finally:
                copies.put(copy)

        with ThreadPoolExecutor(workers) as pool:
            return [b for b in pool.map(one, todo) if b is not None]


def watched_run(changed: dict[str, set[int]], seen: Path, workers: int) -> Ran:
    env = os.environ | {SEEN: str(seen), FILES: os.pathsep.join(changed)}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", str(workers)], env=env, check=False)
    if done.returncode:
        raise SystemExit("breaks: the tests fail with nothing broken, so a break proves nothing")
    return read_seen(seen)


def main() -> int:
    parser = argparse.ArgumentParser(prog="breaks.py", description=__doc__)
    parser.add_argument("base", nargs="?", default="origin/main", help="the commit the changes are read against")
    parser.add_argument("--workers", type=int, default=WORKERS)
    args = parser.parse_args()
    if git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("breaks: the working tree is not its last commit, and the breaks read the commit: commit it")
    stop_on_signals()
    began = time.monotonic()
    changed = changed_lines(args.base)
    with tempfile.TemporaryDirectory(prefix="seen-") as seen:
        todo = plan(changed, watched_run(changed, Path(seen), args.workers)) if changed else []
    missed = run_all(todo, args.workers) if todo else []
    for b in missed:
        print(f"{b.path}:{b.line} {b.what}: {len(b.tests)} tests ran it and none failed")
    print(f"caught {len(todo) - len(missed)} of {len(todo)} breaks in {time.monotonic() - began:.0f} s")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
