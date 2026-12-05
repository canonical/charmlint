"""Relation rules — what a charm writes into a relation databag."""

import ast
from collections.abc import Iterator

from .. import _ast
from .. import _models as models
from ._base import Rule


class UnorderedValueInDatabag(Rule):
    """Check for an unordered collection written into a relation databag.

    Juju stores a databag write only when the value differs from the one
    already there, and only then runs ``relation-changed`` on the related
    units. A set of strings iterates in a different order in each Python
    process, and every hook is a new process, so a value built from a set
    without sorting it is different text each time it is written. Every
    write is then a change: the related units are woken although nothing
    has happened, and if they answer with data that is unstable in the
    same way, the charms keep waking each other (the databag "flaps").

    The rule reports a set (a literal, a comprehension, ``set()``,
    ``frozenset()``, or a set method such as ``union``), a ``glob`` result
    or a directory listing in a value written to
    ``<relation>.data[<entity>]``, by key or with ``update``, directly or
    through a local name bound to the databag. It follows the value
    through what carries its order along: ``list``, ``str``, ``join``, an
    f-string, a comprehension, ``json.dumps``, ``yaml.safe_dump``.
    ``sorted`` settles the order, so nothing inside it is reported. A
    serialiser that sorts keys (``json.dumps`` with ``sort_keys=True``,
    and ``yaml.dump`` unless told otherwise) settles a mapping's keys but
    not a list made from a set, which is still reported.

    A collection that reaches the write through a variable, or through a
    function charmlint can't see into, is left alone, so a clean run
    doesn't show that a charm's databags are stable.

    The interface design guidance asks for collections in a databag to be
    written in a stable order:
    https://canonical.com/juju/docs/charmlibs/how-to/design-relation-interfaces/#collections
    """

    category = "RELATIONS"
    number = 3
    name = "unordered-value-in-databag"
    description = "Unordered collection written to a relation databag"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://discourse.charmhub.io/t/your-charm-might-be-flapping-its-databags/20715"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        return [
            self.diagnostic(
                f"{reason} is written to a relation databag — it can "
                "serialise in a different order each time the charm runs, so "
                "Juju sees a change and wakes the related units for nothing",
                path=path,
                line=line,
                fix_hint=(
                    "Sort the value before writing it — `sorted(...)` "
                    "around the collection gives the same bytes every "
                    "time the contents are the same"
                ),
            )
            for path, line, reason in _findings(context)
        ]


# Callables whose result is as unstable as their argument, so the rule
# looks through them to what was passed in.
_TRANSPARENT_CALLS = frozenset({"list", "tuple", "dict", "str", "repr"})

# Serialisers, mapped to whether they sort mapping keys by default. Sorting
# keys settles a mapping or a set, and does nothing for the order of a list.
_SERIALISERS = {"json.dumps": False, "yaml.dump": True, "yaml.safe_dump": True}

# Methods that reformat their receiver without reordering it, so the
# instability of ``",".join(x)`` is the instability of ``x``.
_TRANSPARENT_METHODS = frozenset({
    "join",
    "format",
    "encode",
    "decode",
})

# Calls whose result has no defined order. ``set`` and ``frozenset`` cover
# the constructors; the set-algebra and directory-walking methods are
# matched by name because their receiver's type is unknowable statically.
_SET = "A set"
_UNORDERED_CALLS = {
    "set": _SET,
    "frozenset": _SET,
    "glob.glob": "A glob result",
    "glob.iglob": "A glob result",
    "os.listdir": "A directory listing",
    "os.scandir": "A directory listing",
}
_UNORDERED_METHODS = {
    "union": _SET,
    "intersection": _SET,
    "difference": _SET,
    "symmetric_difference": _SET,
    "iterdir": "A directory listing",
    "rglob": "A glob result",
}

_SET_OPERATORS = (ast.BitOr, ast.BitAnd, ast.BitXor, ast.Sub)


def _findings(context: models.CharmContext) -> Iterator[tuple[str, int, str]]:
    """Yield ``(path, line, reason)`` for each unordered databag write."""
    for module in context.charm_sources():
        imports = _ast.Imports.of(module)
        for written in _databag_values(module):
            for expr in _reachable(written, imports):
                reason = _unordered_source(expr, imports)
                if reason is not None:
                    yield module.path, expr.lineno, reason
                    break


def _databag_values(module: models.Module) -> Iterator[ast.expr]:
    """Yield every expression written into a relation databag.

    ops models relation data as a mapping of mappings, so a write is
    recognised by that shape: ``<relation>.data[<entity>][<key>] = ...``
    for a single key, and ``<relation>.data[<entity>].update({...})`` for
    several at once. A charm just as often binds the databag to a local
    first, so a name assigned from one counts as a databag wherever else
    the module writes through it.
    """
    aliases = _databag_aliases(module)
    for node in module.walk(ast.Assign, ast.AnnAssign, ast.Call):
        if isinstance(node, ast.Call):
            yield from _update_values(node, aliases)
            continue
        if node.value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(_is_databag_entry(target, aliases) for target in targets):
            yield node.value


def _databag_aliases(module: models.Module) -> frozenset[str]:
    """Return the names the module binds a whole databag to.

    Module-wide rather than per-scope: a name that means a databag in one
    method is not given a different meaning in the next, and the shape is
    specific enough that a collision would be a surprise.
    """
    return frozenset(
        target.id
        for node in module.walk(ast.Assign)
        if _is_databag(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    )


def _update_values(call: ast.Call, aliases: frozenset[str]) -> Iterator[ast.expr]:
    """Yield the values a ``<databag>.update(...)`` call writes.

    Only what is spelt out at the call: the values of a dict literal, and
    keyword arguments. ``update(payload)`` with a mapping built elsewhere
    is not followed.
    """
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr != "update":
        return
    if not _is_databag(func.value) and not _is_alias(func.value, aliases):
        return
    for arg in call.args:
        if isinstance(arg, ast.Dict):
            yield from arg.values
    for keyword in call.keywords:
        yield keyword.value


def _is_databag_entry(node: ast.expr, aliases: frozenset[str]) -> bool:
    """True for ``<relation>.data[<entity>][<key>]`` — one databag entry."""
    if not isinstance(node, ast.Subscript):
        return False
    return _is_databag(node.value) or _is_alias(node.value, aliases)


def _is_databag(node: ast.expr) -> bool:
    """True for ``<relation>.data[<entity>]`` — one whole databag.

    ops keys a relation's data by a unit or application object
    (``self.app``, ``event.unit``), never by a literal, so
    ``self.client.data["items"]`` is some other ``data`` mapping. That
    matters beyond the one write: a local bound to it would otherwise be
    taken for a databag alias across the whole module.
    """
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "data"
        and not (isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str | int))
    )


def _is_alias(node: ast.expr, aliases: frozenset[str]) -> bool:
    """True for a name the module bound a whole databag to."""
    return isinstance(node, ast.Name) and node.id in aliases


def _reachable(
    expr: ast.expr, imports: _ast.Imports, *, keys_sorted: bool = False
) -> Iterator[ast.expr]:
    """Yield *expr* and every sub-expression whose value flows into it.

    Only the containers and wrappers that carry a value through unchanged
    are followed: a call charmlint cannot see the body of might sort what
    it was passed, so its arguments are not reached, and ``sorted`` is
    left alone the same way. A comprehension is followed into what it
    produces and what it iterates over, since iterating over a set gives
    the set's order.

    *keys_sorted* says that *expr* is handed, as it stands, to a
    serialiser that sorts mapping keys. That settles a set and the order
    a mapping was built in, so neither is reached, but a list keeps the
    order it was made with.

    Names are not followed. A set bound to a local and written later
    (``u = set(names)`` and then ``",".join(u)``) is not seen, although a
    local bound to a databag is (:func:`_databag_aliases`).
    """
    if keys_sorted and _unordered_source(expr, imports) == _SET:
        return
    yield expr
    if isinstance(expr, ast.Call):
        target = _ast.call_target(expr, imports)
        if target in _SERIALISERS:
            sorts = _sorts_keys(expr, default=_SERIALISERS[target])
            for arg in expr.args:
                yield from _reachable(arg, imports, keys_sorted=sorts)
        elif target == "dict" and keys_sorted:
            # Whatever order the argument has only decides the key order.
            for arg in expr.args:
                if isinstance(arg, ast.Dict | ast.DictComp):
                    yield from _reachable(arg, imports, keys_sorted=True)
        elif target in _TRANSPARENT_CALLS:
            for arg in expr.args:
                yield from _reachable(arg, imports)
        elif isinstance(expr.func, ast.Attribute) and expr.func.attr in _TRANSPARENT_METHODS:
            yield from _reachable(expr.func.value, imports)
            for arg in expr.args:
                yield from _reachable(arg, imports)
    elif isinstance(expr, ast.Dict):
        for value in expr.values:
            yield from _reachable(value, imports, keys_sorted=keys_sorted)
    elif isinstance(expr, ast.List | ast.Tuple):
        for element in expr.elts:
            yield from _reachable(element, imports, keys_sorted=keys_sorted)
    elif isinstance(expr, ast.JoinedStr):
        for part in expr.values:
            if isinstance(part, ast.FormattedValue):
                yield from _reachable(part.value, imports)
    elif isinstance(expr, ast.BinOp):
        # ``a | b`` and the like combine sets or mappings into another one,
        # where ``"%s" % a`` has already made text of its operand.
        combines = keys_sorted and isinstance(expr.op, _SET_OPERATORS)
        yield from _reachable(expr.left, imports, keys_sorted=combines)
        yield from _reachable(expr.right, imports, keys_sorted=combines)
    elif isinstance(expr, ast.DictComp):
        yield from _reachable(expr.key, imports)
        yield from _reachable(expr.value, imports, keys_sorted=keys_sorted)
        if not keys_sorted:
            # Otherwise the iteration order only decides the key order.
            for generator in expr.generators:
                yield from _reachable(generator.iter, imports)
    elif isinstance(expr, ast.ListComp | ast.GeneratorExp):
        # Only a list reaches a serialiser as it stands; a generator is
        # always consumed by something else first.
        elt_keys_sorted = keys_sorted and isinstance(expr, ast.ListComp)
        yield from _reachable(expr.elt, imports, keys_sorted=elt_keys_sorted)
        for generator in expr.generators:
            yield from _reachable(generator.iter, imports)


def _unordered_source(expr: ast.expr, imports: _ast.Imports) -> str | None:
    """Describe *expr* if it has no defined order, else ``None``."""
    if isinstance(expr, ast.Set | ast.SetComp):
        return _SET
    if not isinstance(expr, ast.Call):
        return None
    target = _ast.call_target(expr, imports)
    if target in _UNORDERED_CALLS:
        return _UNORDERED_CALLS[target]
    if isinstance(expr.func, ast.Attribute):
        return _UNORDERED_METHODS.get(expr.func.attr)
    return None


def _sorts_keys(call: ast.Call, *, default: bool) -> bool:
    """True if the serialiser *call* sorts the keys of what it is given.

    A ``sort_keys`` that isn't a literal is taken to be true: the rule
    doesn't guess at a value it can't see.
    """
    sort_keys = _ast.keyword(call, "sort_keys")
    if sort_keys is None:
        return default
    return not (isinstance(sort_keys, ast.Constant) and sort_keys.value is False)
