"""Tests for the shared node index, which has to agree with ``ast.walk``."""

import ast
import pathlib
import textwrap

import pytest

import charmlint
from charmlint import _ast, _nodes
from charmlint import _models as models

_DEFINITIONS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)

# Python that charmlint's own source has little or none of.
_UNUSUAL = """
    from __future__ import annotations
    import a.b as c, d
    type Alias[T: int, *Ts, **P] = dict[T, P]

    @decorator(lambda x: x)
    @other
    class A[T](Base, metaclass=Meta, **kw): x: int = 1; y = 2

    async def f(a, /, b=1, *args: int, c, d=2, **kwargs) -> None:
        global g
        async with x as y, z:
            async for i in j:
                await k
            else:
                pass
        try:
            raise E from None
        except* (F, G) as h:
            del h
        finally:
            return {**a, "b": 1, None: not -2}

    match p:
        case {"k": [1, *rest], **others} | Cls(a, b=2) if a < b <= c is not None:
            print(f"{a!r:>{width}} {b=}", *args, **kwargs)
        case None | (_ as name):
            assert (n := 1), x[1:2, ...]
"""


def _sources() -> list[str]:
    package = pathlib.Path(charmlint.__file__).parent
    return [
        textwrap.dedent(_UNUSUAL),
        *(path.read_text(encoding="utf-8") for path in sorted(package.rglob("*.py"))),
    ]


@pytest.fixture(scope="module", params=_sources(), ids=lambda text: text[:20].strip())
def module(request: pytest.FixtureRequest) -> models.Module:
    root = pathlib.Path("/charm")
    return _ast.parse(root / "src" / "charm.py", request.param, root)


class TestWalk:
    def test_every_type_matches_ast_walk(self, module: models.Module):
        for node_type in {type(node) for node in ast.walk(module.tree)}:
            expected = [node for node in ast.walk(module.tree) if type(node) is node_type]
            assert list(module.walk(node_type)) == expected, node_type

    @pytest.mark.parametrize(
        "types",
        [
            (ast.Import, ast.ImportFrom),
            (ast.Name, ast.Attribute),
            (ast.Dict, ast.Call),
            _DEFINITIONS,
            # An abstract type and a marker, neither of which is indexed.
            (ast.stmt,),
            (ast.expr, ast.Load),
        ],
    )
    def test_several_types_keep_ast_walk_order(
        self, module: models.Module, types: tuple[type[ast.AST], ...]
    ):
        expected = [node for node in ast.walk(module.tree) if isinstance(node, types)]
        assert list(module.walk(*types)) == expected
        # A second time, now that the answer is remembered.
        assert list(module.walk(*types)) == expected

    @pytest.mark.filterwarnings("ignore:ast:DeprecationWarning")
    def test_old_constant_types_match_ast_walk(self, module: models.Module):
        # Python 3.14 removed these, so there are none to check from then on.
        for node_type in ast.Constant.__subclasses__():
            expected = [node for node in ast.walk(module.tree) if isinstance(node, node_type)]
            assert list(module.walk(node_type)) == expected, node_type

    def test_no_types_yields_every_node(self, module: models.Module):
        assert list(module.walk()) == list(ast.walk(module.tree))


class TestWalkIn:
    def test_matches_ast_walk_of_the_definition(self, module: models.Module):
        types = (ast.Name, ast.Attribute, ast.Call, ast.Assign, *_DEFINITIONS)
        for definition in module.walk(*_DEFINITIONS):
            expected = [node for node in ast.walk(definition) if isinstance(node, types)]
            assert list(module.walk_in(definition, *types)) == expected, definition.name


class TestMentions:
    def test_any_word_will_do(self):
        root = pathlib.Path("/charm")
        module = _ast.parse(root / "src" / "charm.py", "import ops  # Harness\n", root)
        assert module.mentions("ops")
        assert module.mentions("missing", "Harness")
        assert not module.mentions("missing", "absent")


@pytest.mark.parametrize(
    ("node_type", "expected"),
    [
        (ast.Call, True),
        (ast.Constant, True),
        (ast.comprehension, True),
        (ast.Pass, True),
        (ast.AST, False),
        (ast.expr, False),
        (ast.Load, False),
        (ast.operator, False),
    ],
)
def test_is_indexed(node_type: type[ast.AST], expected: bool):
    assert _nodes.is_indexed(node_type) is expected
