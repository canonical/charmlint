"""An index of a parsed module's nodes, so that rules share one walk of its tree.

Nearly every rule that reads Python starts by picking out the nodes of a
type or two. ``ast.walk`` visits every node in the module to answer that,
and with a few dozen rules asking, those walks came to most of a run.
Walking once and grouping the nodes by type answers all of them.
"""

import ast
import functools
from collections.abc import Sequence

# The leaves that say how a node is used (``Load``, ``Add``, ``NotIn``) rather
# than being code of their own. They're a third of a tree's nodes, and a rule
# reads them from the node that holds them, so they aren't indexed.
_MARKERS = (ast.expr_context, ast.boolop, ast.operator, ast.unaryop, ast.cmpop)

# Fields that never hold an indexed node, whatever the type of the node they're
# on. This only saves looking at them: a field missing from here, such as one
# that a new version of Python adds, is looked at and found to hold no nodes.
_LEAF_FIELDS = frozenset({
    "arg",
    "attr",
    "conversion",
    "ctx",
    "id",
    "is_async",
    "kind",
    "level",
    "module",
    "op",
    "ops",
    "simple",
    "type_comment",
    "type_ignores",
})


class NodeIndex:
    """Every node of a tree in ``ast.walk`` order, and grouped by type."""

    def __init__(self, tree: ast.AST):
        nodes = [tree]
        by_type: dict[type[ast.AST], list[ast.AST]] = {}
        append = nodes.append
        # The list grows while it is iterated, which is what makes this
        # breadth-first, like ``ast.walk``. This loop runs once for every node
        # in the charm, so it's written for speed.
        for node in nodes:
            node_type = type(node)
            if node_type in by_type:
                by_type[node_type].append(node)
            else:
                by_type[node_type] = [node]
            for field in _child_fields(node_type):
                value = getattr(node, field, None)
                if type(value) is list:
                    for item in value:
                        if isinstance(item, ast.AST):
                            append(item)
                elif isinstance(value, ast.AST):
                    append(value)
        self._nodes = nodes
        self._by_type = by_type
        self._merged: dict[tuple[type[ast.AST], ...], Sequence[ast.AST]] = {}

    def of_types(self, types: tuple[type[ast.AST], ...]) -> Sequence[ast.AST]:
        """Return the nodes of the given types, in ``ast.walk`` order.

        Every type has to be one that :func:`is_indexed` accepts.
        """
        present = [t for t in types if t in self._by_type]
        if not present:
            return ()
        if len(present) == 1:
            return self._by_type[present[0]]
        # The groups can't be concatenated, because rules report findings in
        # the order they meet the nodes.
        if types not in self._merged:
            self._merged[types] = [node for node in self._nodes if type(node) in present]
        return self._merged[types]


@functools.cache
def is_indexed(node_type: type[ast.AST]) -> bool:
    """Whether a :class:`NodeIndex` can look up *node_type*.

    It can't for the markers it leaves out, or for a type that no node has as
    its exact type. That's an abstract type such as ``ast.expr``, or one of the
    old kinds of constant that Python had until 3.14, such as ``ast.Str``.
    """
    if node_type is ast.AST or issubclass(node_type, _MARKERS):
        return False
    if node_type is not ast.Constant and issubclass(node_type, ast.Constant):
        return False
    is_abstract = node_type.__base__ is ast.AST and bool(node_type.__subclasses__())
    return not is_abstract


@functools.cache
def _child_fields(node_type: type[ast.AST]) -> tuple[str, ...]:
    """Return the fields of *node_type* that may hold other nodes."""
    if node_type is ast.Constant:
        return ()
    return tuple(field for field in node_type._fields if field not in _LEAF_FIELDS)
