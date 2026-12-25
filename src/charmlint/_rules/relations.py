"""Relation rules — output a charm writes where other charms or its workload read it."""

import ast
import dataclasses
from collections.abc import Iterator, Sequence

from .. import _ast
from .. import _models as models
from ._base import Rule

# Annotation spellings that mark a value as unordered: the ``set`` and
# ``frozenset`` builtins and their ``typing``/``collections.abc`` spellings.
_SET_ANNOTATIONS = frozenset({"set", "frozenset", "Set", "FrozenSet", "MutableSet", "AbstractSet"})
_SET_CONSTRUCTORS = frozenset({"set", "frozenset"})
_DICT_VIEWS = frozenset({"keys", "values"})
# Method calls that write output, matched by name: ``Container.push`` and the
# file-writing spellings (``Path.write_text``, ``file.write``, ``json.dump``).
_WRITING_METHODS = frozenset({"push", "write", "write_text", "write_bytes", "dump", "safe_dump"})
# Calls that build a value whose order still follows that of a tainted
# argument. ``sorted`` is deliberately absent — it makes the order stable.
_ORDER_KEEPING_CALLS = frozenset({"join", "format", "str", "list", "tuple", "repr"})
# The letters an ``open()`` mode must contain for the call to write.
_WRITE_MODE_LETTERS = ("w", "a", "x", "+")
_TEST_SCOPES = frozenset({
    models.Scope.TESTS_UNIT,
    models.Scope.TESTS_INTEGRATION,
    models.Scope.TESTS_OTHER,
})


@dataclasses.dataclass(frozen=True)
class _Unordered:
    """The unordered sources of the charm being linted, by how they are reached.

    Both hold names, matched wherever they appear in the charm's own code:
    charmlint has no type inference, so a method that returns a ``Set`` in a
    library is recognised at the call site by its name, and an event class's
    set-valued attribute by the name it stores the parameter under.
    """

    calls: frozenset[str]
    attributes: frozenset[str]


# An empty table, for propagating taint through a parameter list without any
# syntax- or annotation-derived sources behind it.
_NO_UNORDERED = _Unordered(calls=frozenset(), attributes=frozenset())


class UnsortedIterationFeedingOutput(Rule):
    """Flag iteration over a ``set``, ``frozenset`` or dict view that is written somewhere.

    A set's iteration order depends on the process hash seed, which changes
    on every hook run. When such an iteration feeds a relation-databag write
    (the value written, or the key it is written under), a ``Container.push``,
    a file write (``write_text``, ``open(..., "w")``, ``json.dump``) or a
    template ``render(source, target, ...)`` call, the output differs between
    hooks even though nothing changed: related charms get spurious
    ``relation-changed`` events, and a charm that restarts its workload when
    a rendered file changes restarts it for nothing.

    The unordered source is recognised from its spelling (``{...}``,
    ``set(...)``, ``frozenset(...)``, ``.keys()``, ``.values()``) and from
    type annotations: a call to a function annotated ``-> Set[...]``, and an
    attribute assigned from a ``Set``-annotated parameter (``event.certificates``,
    say), count as unordered. Annotations and the written-output calls are
    matched by their usual names — aliases (``from typing import Set as S``)
    and string-quoted annotations are not resolved.

    Passed over: iteration wrapped in ``sorted(...)`` anywhere in the chain;
    iteration over ordered sources such as lists, tuples and strings;
    results that only reach logging, a membership check or ``len()``;
    ``dict.items()``; dict displays iterated in place
    (``{"a": 1}.keys()``); vendored libraries under ``lib/charms/<other>/``;
    and dataflow that crosses function boundaries — only iteration and write
    in the same function, nested functions included, are matched.
    """

    category = "RELATIONS"
    number = 1
    name = "unsorted-set-iteration-feeding-output"
    description = "Set or dict-view iteration whose order reaches relation data or a written file"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/reference/ops/#ops.model.RelationData"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        unordered = _unordered_sources(context)
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            for func in module.functions():
                diagnostics.extend(self._check_function(module, func, unordered))
        return diagnostics

    def _check_function(
        self,
        module: models.Module,
        func: ast.FunctionDef | ast.AsyncFunctionDef,
        unordered: _Unordered,
    ) -> list[models.Diagnostic]:
        taints: set[str] = _annotated_params(func)
        message = (
            f"unordered iteration in '{func.name}' reaches this write: the order of a "
            "set or dict view depends on the process hash seed, which changes every "
            "hook run, so the output changes even when nothing else did"
        )
        diagnostics: list[models.Diagnostic] = []
        for statement in _statements(func.body):
            _update_taints(statement, taints, unordered)
            for line in _sink_lines(statement, taints, unordered):
                diagnostics.append(
                    self.diagnostic(
                        message,
                        path=module.path,
                        line=line,
                        fix_hint="sort the iterated collection (e.g. `for x in sorted(items):`) "
                        "so the output is stable across hook runs",
                    )
                )
        return diagnostics


def _unordered_sources(context: models.CharmContext) -> _Unordered:
    """Collect the charm's unordered sources from syntax and annotations.

    Annotations are read from every collected module, vendored libraries
    included: the charm's own code calls into them, and a ``-> Set[str]``
    return annotation there is what makes ``get_all_certificates()``
    recognisable at the call site. Tests are left out — a test helper's
    annotations say nothing about the charm.
    """
    calls: set[str] = set()
    attributes: set[str] = set()
    for module in context.modules():
        if module.scope in _TEST_SCOPES:
            continue
        for func in module.functions():
            if _is_set_annotation(func.returns):
                calls.add(func.name)
            set_params = {
                arg.arg
                for arg in (func.args.args + func.args.posonlyargs + func.args.kwonlyargs)
                if _is_set_annotation(arg.annotation)
            }
            if set_params:
                attributes.update(_attrs_assigned_params(func, set_params))
    return _Unordered(calls=frozenset(calls), attributes=frozenset(attributes))


def _annotated_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Return the names of *func*'s parameters annotated as a set."""
    return {
        arg.arg
        for arg in (func.args.args + func.args.posonlyargs + func.args.kwonlyargs)
        if _is_set_annotation(arg.annotation)
    }


def _statements(body: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield *body*'s statements in execution order, without nested definitions.

    A nested ``def`` or ``class`` body is left for its own pass —
    ``Module.functions()`` yields nested functions separately, so walking
    into one here would analyse it twice.
    """
    for statement in body:
        yield statement
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        for field in ("body", "orelse", "finalbody"):
            inner = getattr(statement, field, None)
            if isinstance(inner, list):
                yield from _statements(inner)
        for handler in getattr(statement, "handlers", []):
            yield from _statements(handler.body)


def _update_taints(statement: ast.stmt, taints: set[str], unordered: _Unordered) -> None:
    """Apply *statement*'s bindings to *taints*.

    A name bound to an unordered or tainted expression is tainted; a name
    rebound to anything else is clean again.
    """
    if isinstance(statement, ast.Assign | ast.AnnAssign):
        tainted = (
            _taints(statement.value, taints, unordered) if statement.value is not None else False
        )
        if isinstance(statement, ast.AnnAssign) and _is_set_annotation(statement.annotation):
            tainted = True
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        for target in targets:
            _rebind(target, tainted, taints)
    elif isinstance(statement, ast.AugAssign):
        if _taints(statement.value, taints, unordered):
            _rebind(statement.target, True, taints)
    elif isinstance(statement, ast.For | ast.AsyncFor):
        _rebind(statement.target, _iter_taints(statement.iter, taints, unordered), taints)
    elif isinstance(statement, ast.With | ast.AsyncWith):
        for item in statement.items:
            if item.optional_vars is not None:
                _rebind(item.optional_vars, _taints(item.context_expr, taints, unordered), taints)


def _sink_lines(statement: ast.stmt, taints: set[str], unordered: _Unordered) -> list[int]:
    """Return the lines of the output writes in *statement* that a tainted value reaches.

    A relation-databag write (``relation.data[unit]["k"] = ...``) is the
    statement itself — tainted through its value, or through the key it
    writes under, which sets the databag's key order; every other sink is a
    call among its expressions.
    """
    lines: list[int] = []
    if isinstance(statement, ast.Assign | ast.AnnAssign | ast.AugAssign):
        value = statement.value
        if _is_relation_data_write(statement) and (
            (value is not None and _taints(value, taints, unordered))
            or _has_tainted_key(statement, taints, unordered)
        ):
            lines.append(statement.lineno)
    for expr in _iter_exprs(statement):
        if isinstance(expr, ast.Call) and _is_sink(expr, taints, unordered):
            lines.append(expr.lineno)
    return lines


def _is_relation_data_write(statement: ast.Assign | ast.AnnAssign | ast.AugAssign) -> bool:
    """Return whether *statement* assigns into a relation databag.

    Matches ``<...>.data[...]`` and ``<...>.data[...][...]``, the shapes of
    ``relation.data[app]["key"] = value`` and a whole-databag replacement.
    ``data`` is taken at face value: a relation databag is the only thing
    charms subscript-assign through a ``.data`` attribute, and telling it
    from a look-alike would need type information.
    """
    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
    return any(_is_relation_data_target(target) for target in targets)


def _is_relation_data_target(target: ast.expr) -> bool:
    node = target
    while isinstance(node, ast.Subscript):
        node = node.value
    return isinstance(node, ast.Attribute) and node.attr == "data"


def _has_tainted_key(
    statement: ast.Assign | ast.AnnAssign | ast.AugAssign, taints: set[str], unordered: _Unordered
) -> bool:
    """Return whether one of *statement*'s assignment targets is subscripted by a tainted value.

    ``for key in config.keys(): relation.data[app][key] = "x"`` writes a
    constant value, but the order the keys are inserted in — and so the
    databag's serialized form — still follows the unordered iteration.
    """
    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
    for target in targets:
        node = target
        while isinstance(node, ast.Subscript):
            if _taints(node.slice, taints, unordered):
                return True
            node = node.value
    return False


def _iter_exprs(node: ast.AST) -> Iterator[ast.expr]:
    """Yield the expressions of *node*, not descending into nested statements.

    Each statement reached through ``_statements`` checks its own expressions
    only, so a call inside a loop body is reported from the body statement
    that holds it, exactly once.
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.stmt):
            continue
        if isinstance(child, ast.expr):
            yield child
        yield from _iter_exprs(child)


def _is_sink(call: ast.Call, taints: set[str], unordered: _Unordered) -> bool:
    """Return whether *call* writes output that a tainted value reaches.

    ``render(...)`` is a sink only in its file-writing shape — a template
    library's ``render(source, target, context)`` — which carries the target
    path as a positional argument; a Jinja ``Template.render(**context)`` only
    returns a string, and the write that consumes its result is matched there.
    ``open(...)`` is a sink only in a mode that writes.
    """
    name = _call_name(call)
    if name is None:
        return False
    if name in _WRITING_METHODS:
        return any(_taints(arg, taints, unordered) for arg in call.args) or any(
            _taints(kw.value, taints, unordered) for kw in call.keywords if kw.arg
        )
    if name == "render":
        return len(call.args) >= 2 and any(_taints(arg, taints, unordered) for arg in call.args)
    if name == "open":
        mode = call.args[1] if len(call.args) > 1 else _ast.keyword(call, "mode")
        return (
            isinstance(mode, ast.Constant)
            and isinstance(mode.value, str)
            and any(letter in mode.value for letter in _WRITE_MODE_LETTERS)
            and any(_taints(arg, taints, unordered) for arg in call.args)
        )
    return False


def _attrs_assigned_params(
    func: ast.FunctionDef | ast.AsyncFunctionDef, params: set[str]
) -> set[str]:
    """Return the ``self.<attr>`` names *func* assigns from one of *params*.

    This is how an event class exposes a set: ``__init__`` takes a
    ``Set[str]`` parameter and stores it on ``self`` — plain, annotated, or
    with a fallback such as ``param or set()`` — and handlers later read
    ``event.certificates``.
    """
    attrs: set[str] = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if value is None or not _taints(value, params, _NO_UNORDERED):
            continue
        for target in targets:
            name = _self_attr_name(target)
            if name is not None:
                attrs.add(name)
    return attrs


def _self_attr_name(target: ast.expr) -> str | None:
    """Return the attribute name of a ``self.<attr>`` assignment target, else ``None``."""
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
    ):
        return target.attr
    return None


def _taints(expr: ast.expr, taints: set[str], unordered: _Unordered) -> bool:
    """Return whether the order of *expr*'s value follows an unordered source.

    Taint propagates through simple assignments' values — strings built with
    f-strings, concatenation, ``join``, ``format`` and the other
    order-keeping calls — and through comprehensions over a tainted iterable.
    ``sorted(...)`` stops it: its output is stable.
    """
    if _is_unordered_source(expr, unordered):
        return True
    if isinstance(expr, ast.Name):
        return expr.id in taints
    if isinstance(expr, ast.Attribute):
        dotted = _ast.dotted_name(expr)
        return dotted is not None and dotted in taints
    if isinstance(expr, ast.Call):
        if _call_name(expr) in _ORDER_KEEPING_CALLS:
            return any(_taints(arg, taints, unordered) for arg in expr.args) or any(
                _taints(kw.value, taints, unordered) for kw in expr.keywords
            )
        return False
    if isinstance(expr, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
        return any(_iter_taints(gen.iter, taints, unordered) for gen in expr.generators)
    if isinstance(expr, ast.JoinedStr):
        return any(_taints(value, taints, unordered) for value in expr.values)
    if isinstance(expr, ast.FormattedValue | ast.Starred):
        return _taints(expr.value, taints, unordered)
    if isinstance(expr, ast.BinOp | ast.BoolOp):
        operands = [expr.left, expr.right] if isinstance(expr, ast.BinOp) else list(expr.values)
        return any(_taints(operand, taints, unordered) for operand in operands)
    if isinstance(expr, ast.List | ast.Tuple | ast.Set):
        return any(_taints(elt, taints, unordered) for elt in expr.elts)
    if isinstance(expr, ast.Dict):
        return any(
            _taints(item, taints, unordered)
            for item in (expr.keys + expr.values)
            if item is not None
        )
    return False


def _iter_taints(expr: ast.expr, taints: set[str], unordered: _Unordered) -> bool:
    """Return whether iterating *expr* visits its elements in an unstable order.

    Beyond ``_taints``, a call that wraps an iterable keeps its order
    unstable — ``enumerate(ca_certs)`` and ``zip(names, certs)``, like
    ``list(some_set)`` — except ``sorted``, which stabilises it.
    """
    if _taints(expr, taints, unordered):
        return True
    if isinstance(expr, ast.Call):
        return _call_name(expr) != "sorted" and any(
            _iter_taints(arg, taints, unordered) for arg in expr.args
        )
    if isinstance(expr, ast.Tuple):
        return any(_iter_taints(elt, taints, unordered) for elt in expr.elts)
    return False


def _is_unordered_source(expr: ast.expr, unordered: _Unordered) -> bool:
    """Return whether *expr* is syntactically an unordered collection.

    A set display or constructor, a dict view, a call to a function the charm
    tree annotates as set-returning, or an attribute it builds as a set.
    A dict view counts unless it reads a dict display in place, whose key
    order is fixed by the source text.
    """
    if isinstance(expr, ast.Set):
        return True
    if isinstance(expr, ast.Call):
        name = _call_name(expr)
        if name in unordered.calls or name in _SET_CONSTRUCTORS:
            return True
        return name in _DICT_VIEWS and not _reads_dict_display(expr)
    if isinstance(expr, ast.Attribute):
        return expr.attr in unordered.attributes
    return False


def _reads_dict_display(view: ast.Call) -> bool:
    """Return whether a ``.keys()``/``.values()`` call reads a dict display.

    ``{"a": 1}.keys()`` iterates in source order, so it is as stable as a
    list. A receiver reached any other way — a name, an attribute, a
    constructor call — is left unordered: whether the dict behind it was
    built in a stable order is not visible here.
    """
    func = view.func
    return isinstance(func, ast.Attribute) and isinstance(func.value, ast.Dict)


def _call_name(call: ast.Call) -> str | None:
    """Return the name being called, else ``None``.

    ``ch_templating.render`` → ``"render"``, ``"\\n".join`` → ``"join"``. The
    file-writing and templating APIs the rule matches are reached under too
    many import spellings — and on receivers as varied as a module alias, a
    ``Path(...)`` constructor and a string literal — for the full dotted
    name to help.
    """
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _rebind(target: ast.expr, tainted: bool, taints: set[str]) -> None:
    """Add or remove the names *target* binds, according to *tainted*."""
    for name in _target_names(target):
        if tainted:
            taints.add(name)
        else:
            taints.discard(name)


def _target_names(target: ast.expr) -> Iterator[str]:
    """Yield the names *target* binds.

    Plain names and ``self.<attr>``-style attribute chains — an attribute
    assigned from an unordered source is tainted like a name, so
    ``self.items = {1, 2}; for x in self.items: ...`` is followed. Subscript
    targets are skipped: ``d[k] = tainted`` does not make ``d``'s order
    unstable.
    """
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, ast.Attribute):
        dotted = _ast.dotted_name(target)
        if dotted is not None:
            yield dotted
    elif isinstance(target, ast.Tuple | ast.List | ast.Starred):
        elt: ast.expr
        for elt in target.elts if isinstance(target, ast.Tuple | ast.List) else [target.value]:
            yield from _target_names(elt)


def _is_set_annotation(annotation: ast.expr | None) -> bool:
    """Return whether *annotation* marks a value as a set or frozenset."""
    if isinstance(annotation, ast.Name | ast.Attribute):
        name = annotation.id if isinstance(annotation, ast.Name) else annotation.attr
        return name in _SET_ANNOTATIONS
    if isinstance(annotation, ast.Subscript):
        return _is_set_annotation(annotation.value)
    return False
