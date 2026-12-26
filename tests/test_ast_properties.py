"""Property-based test for ``_ast.walk_statements``.

The example tests in ``test_ast.py`` cover the shapes someone thought of.
This one generates handlers out of nested control flow, runs each of them
down many paths, and compares what really ran after each step with the
continuation that ``walk_statements`` reported for it.

A generated handler makes every decision (whether to take a branch, go round
a loop again, or raise) by calling ``choose()``, so a run is fully described
by the list of answers it was given.
"""

import ast
import contextlib
import textwrap
import types
import warnings
from collections.abc import Iterator
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from charmlint import _ast

# The number of runs of one handler, and of statements in one run. Both only
# bound the work: a path that is cut short is ignored, never misreported.
_MAX_RUNS = 64
_MAX_MARKS = 60


# No deadline, because the time an example takes depends on how much it nests.
@settings(deadline=None)
@given(body=st.deferred(lambda: _blocks(depth=3, in_loop=False)))
def test_continuation_is_what_runs_next(body: list[str]):
    source = "def handler():\n" + textwrap.indent("\n".join(body), "    ")
    function = _parse_function(source)
    continuations = {
        statement.lineno: following.lineno if following else None
        for statement, following in _ast.walk_statements(function.body)
        if _is_step(statement) or isinstance(statement, ast.Break)
    }
    # What follows a ``finally`` clause depends on how it was entered, and
    # walk_statements only follows the normal way in. It also sends a ``break``
    # that leaves the ``try`` straight past the clause. So neither of those is
    # checked.
    unchecked: set[int] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Try) and node.finalbody:
            unchecked.update(
                inner.lineno
                for statement in node.finalbody
                for inner in ast.walk(statement)
                if isinstance(inner, ast.stmt)
            )
            unchecked.update(inner.lineno for inner in _breaks_out_of(node))

    for line, observed in _observe(source).items():
        if line in unchecked:
            continue
        reported = continuations[line]
        if reported is not None:
            # Anything reported must really be able to run next, or a rule
            # would flag code for something that cannot happen.
            assert reported in observed, f"line {line} -> {reported}, saw {observed}\n{source}"
        else:
            # Reporting nothing is right only if the handler ends there or
            # goes back round a loop.
            later = {after for after in observed if after is not None and after > line}
            assert not later, f"line {line} -> nothing, saw {later}\n{source}"


def _breaks_out_of(node: ast.AST) -> Iterator[ast.Break]:
    """Each ``break`` in *node* that leaves it, rather than a loop inside it."""
    if isinstance(node, ast.Break):
        yield node
    # A ``break`` in the body of a loop leaves that loop, but one in its
    # ``else`` leaves the loop around it.
    loops = ast.For | ast.AsyncFor | ast.While
    children = node.orelse if isinstance(node, loops) else ast.iter_child_nodes(node)
    for child in children:
        yield from _breaks_out_of(child)


def _blocks(depth: int, in_loop: bool) -> st.SearchStrategy[list[str]]:
    """The source lines of one to three statements."""
    return st.lists(_statements(depth, in_loop), min_size=1, max_size=3).map(
        lambda statements: [line for statement in statements for line in statement]
    )


def _statements(depth: int, in_loop: bool) -> st.SearchStrategy[list[str]]:
    """The source lines of one statement, with at most *depth* levels inside it."""
    leaves = ["step()", "step()", "return", "raise Boom"]
    if in_loop:
        leaves += ["break", "continue"]
    leaf = st.sampled_from(leaves).map(lambda line: [line])
    if depth == 0:
        return leaf

    block = _blocks(depth - 1, in_loop)
    loop_block = _blocks(depth - 1, in_loop=True)
    optional = st.none() | block
    return st.one_of(
        leaf,
        _compound(("if choose():", block), ("else:", optional)),
        _compound(("for _ in repeat():", loop_block), ("else:", optional)),
        _compound(("while choose():", loop_block), ("else:", optional)),
        _compound(("while True:", loop_block)),
        _compound(("with nothing():", block)),
        _compound(
            ("try:", block),
            ("except Boom:", block),
            ("else:", optional),
            ("finally:", optional),
        ),
        _compound(("try:", block), ("finally:", block)),
        st.tuples(block, block).map(
            lambda cases: [
                "match choose():",
                *_indent(["case True:", *_indent(cases[0]), "case _:", *_indent(cases[1])]),
            ]
        ),
    )


def _compound(
    *clauses: tuple[str, st.SearchStrategy[list[str]] | st.SearchStrategy[list[str] | None]],
) -> st.SearchStrategy[list[str]]:
    """A statement made of *clauses*, leaving out any whose block is ``None``."""
    headers = [header for header, _ in clauses]
    return st.tuples(*(block for _, block in clauses)).map(
        lambda blocks: [
            line
            for header, block in zip(headers, blocks, strict=True)
            if block is not None
            for line in [header, *_indent(block)]
        ]
    )


def _indent(lines: list[str]) -> list[str]:
    return ["    " + line for line in lines]


def _parse_function(source: str) -> ast.FunctionDef:
    with warnings.catch_warnings():
        # Python 3.14 warns about leaving a ``finally`` with ``return``.
        warnings.simplefilter("ignore", SyntaxWarning)
        function = ast.parse(source).body[0]
    assert isinstance(function, ast.FunctionDef)
    return function


def _is_step(statement: ast.stmt) -> bool:
    return isinstance(statement, ast.Expr) and ast.unparse(statement) == "step()"


def _observe(source: str) -> dict[int, set[int | None]]:
    """Map the line of each step and ``break`` that ran to the lines seen to run next."""
    function = _parse_function(source)
    _instrument(function)
    module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        code = compile(module, "<generated>", "exec")

    observed: dict[int, set[int | None]] = {}
    # Every run answers False once its given answers run out, and False always
    # leads out of a construct. Running each prefix before the longer ones
    # built from it means the way out of a loop is always seen.
    queue: list[list[bool]] = [[]]
    for _ in range(_MAX_RUNS):
        if not queue:
            break
        answers = queue.pop(0)
        run = _Run(answers, observed)
        run.execute(code)
        queue.extend(
            [*answers, *([False] * extra), True] for extra in range(run.asked - len(answers))
        )
    return observed


def _instrument(node: ast.AST) -> None:
    """Announce each statement before it runs, and each step or ``break`` as it completes."""
    for child in ast.iter_child_nodes(node):
        _instrument(child)
    if isinstance(node, ast.While) and isinstance(node.test, ast.Constant):
        # Lets a run get out of an endless loop.
        node.test = _call("forever")
    for field in ("body", "orelse", "finalbody"):
        block = getattr(node, field, None)
        if not isinstance(block, list):
            continue
        instrumented: list[ast.stmt] = []
        for statement in block:
            instrumented.append(ast.Expr(_call("mark", statement.lineno)))
            if _is_step(statement):
                instrumented.append(ast.Expr(_call("step", statement.lineno)))
                continue
            if isinstance(statement, ast.Break):
                instrumented.append(ast.Expr(_call("done", statement.lineno)))
            instrumented.append(statement)
        setattr(node, field, instrumented)


def _call(name: str, *args: int) -> ast.Call:
    return ast.Call(ast.Name(name, ast.Load()), [ast.Constant(arg) for arg in args], [])


class _Boom(Exception):
    """Raised by a generated handler."""


class _Run:
    """One execution of a handler, steered by a list of answers."""

    def __init__(self, answers: list[bool], observed: dict[int, set[int | None]]):
        self.asked = 0
        self._answers = answers
        self._observed = observed
        self._marks = 0
        # The step or ``break`` that has completed, until something follows it.
        self._completed: int | None = None

    def execute(self, code: types.CodeType) -> None:
        namespace: dict[str, Any] = {
            "Boom": _Boom,
            "choose": self._choose,
            "done": self._done,
            "forever": self._running,
            "mark": self._mark,
            "nothing": contextlib.nullcontext,
            "repeat": self._repeat,
            "step": self._step,
        }
        exec(code, namespace)  # ruff: ignore[exec-builtin] - runs only the code generated above
        with contextlib.suppress(_Boom):
            namespace["handler"]()
        self._follow(None)

    def _running(self) -> bool:
        return self._marks < _MAX_MARKS

    def _choose(self) -> bool:
        self.asked += 1
        return (
            self._running() and self.asked <= len(self._answers) and self._answers[self.asked - 1]
        )

    def _repeat(self) -> Iterator[None]:
        while self._choose():
            yield

    def _step(self, line: int) -> None:
        if self._choose():
            raise _Boom
        self._done(line)

    def _done(self, line: int) -> None:
        self._completed = line

    def _mark(self, line: int) -> None:
        self._marks += 1
        self._follow(line)

    def _follow(self, line: int | None) -> None:
        if self._completed is not None and self._running():
            self._observed.setdefault(self._completed, set()).add(line)
        self._completed = None
