"""Juju-ness rules: using Juju's and ops' own APIs the way they expect."""

import ast
import pathlib
from collections.abc import Iterable

from .. import _ast
from .. import _models as models
from ._base import Rule

_CHANGED_EVENT = "secret_changed"

# ops' Secret content readers, and the canonical names :meth:`Imports.resolve`
# gives the two that ops also offers as class methods on ``Secret``.
_CONTENT_READS = frozenset({"get_content", "peek_content"})
_OPS_SECRET_CALLS = frozenset({"ops.Secret.get_content", "ops.Secret.peek_content"})

# Top-level modules whose classes observe nothing for the charms built on them.
_PLAIN_BASE_MODULES = frozenset({"abc", "object", "ops", "typing"})


class NoSecretChangedObserver(Rule):
    """Flag a charm that reads Juju secrets but never observes ``secret-changed``.

    ``secret-changed`` fires when the content of a tracked secret changes.
    A charm that reads secret content and never handles the event keeps
    working with the old value until some other event fires, so an operator
    who updates a secret sees no effect, possibly for a long time.

    A charm matches when its own source, or a library it publishes, reads
    secret content anywhere. A read is ``get_content`` or ``peek_content``
    called on one of these:

    * a secret fetched from the model, as in
      ``self.model.get_secret(...).get_content()``;
    * a name that was assigned a secret fetched from the model;
    * a variable or attribute with ``secret`` or ``secrets`` as one of the
      ``_``-separated words of its name;
    * the result of a method on ``self`` whose name has ``secret`` as a
      word, such as ``self._get_secret(label)``;
    * ``Secret``, imported from ``ops``.

    A ``get_secret`` on something other than the model is a different API,
    and a handle that is only removed or updated never goes stale, so
    neither is a read on its own. The finding is one for the whole charm,
    anchored at its first read.

    The rule stays quiet wherever the charm might already handle the event:
    a literal ``secret-changed`` observer; any ``<...>.on.secret_changed``
    reference; an observer whose event could not be decoded; or a helper
    whose name starts with ``observe`` that may wire it dynamically. It's
    also quiet when the class handed to ``ops.main()`` inherits from one
    that isn't in the charm's source or its vendored libraries, because
    shared base classes such as those in ``ops_sunbeam`` and ``paas_charm``
    observe the event for the charm. Reads in vendored libraries and tests
    are outside the charm's own source.
    """

    category = "JUJU"
    number = 1
    name = "no-secret-changed-observer"
    description = "Charm reads Juju secrets but does not observe secret-changed"
    default_severity = models.Severity.WARNING
    reference_url = "https://canonical.com/juju/docs/ops/latest/howto/manage-secrets/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        if not any(module.mentions(*_CONTENT_READS) for module in context.charm_sources()):
            return []
        # Every module is checked for an observer before any read is reported.
        first: tuple[models.Module, ast.Call] | None = None
        for module in context.charm_sources():
            if _mentions_secret_changed(module) or _has_opaque_observe(module):
                return []
            for observer in _ast.observers(module):
                if observer.event == _CHANGED_EVENT or (
                    not observer.resolved and _may_observe_secret_changed(module, observer)
                ):
                    return []
            imports = _ast.Imports.of(module)
            variables = _secret_variables(module)
            for call in sorted(module.walk(ast.Call), key=lambda c: (c.lineno, c.col_offset)):
                if first is None and _reads_content(call, imports, variables):
                    first = (module, call)
        if first is None or _base_may_observe(context):
            return []
        module, call = first
        return [
            self.diagnostic(
                "Charm reads Juju secrets but never handles 'secret-changed', "
                "so a changed secret value is only picked up when another event fires",
                path=module.path,
                line=call.lineno,
                fix_hint=(
                    "Add `framework.observe(self.on.secret_changed, "
                    "self._on_secret_changed)` in __init__ and a handler that "
                    "re-reads the secret and reconciles"
                ),
            )
        ]


def _mentions_secret_changed(module: models.Module) -> bool:
    """Whether *module* names ``<...>.on.secret_changed`` anywhere."""
    return any(
        node.attr == _CHANGED_EVENT
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "on"
        for node in module.walk(ast.Attribute)
    )


def _may_observe_secret_changed(module: models.Module, observer: _ast.Observer) -> bool:
    """Whether an unresolved observer may still be watching ``secret-changed``."""
    event = observer.call.args[0]
    if isinstance(event, ast.Attribute):
        return event.attr == _CHANGED_EVENT
    if not isinstance(event, ast.Name):
        return True
    for loop in module.walk(ast.For):
        if isinstance(loop.target, ast.Name) and loop.target.id == event.id:
            if isinstance(loop.iter, (ast.List, ast.Tuple)):
                return any(
                    not isinstance(element, ast.Attribute) or element.attr == _CHANGED_EVENT
                    for element in loop.iter.elts
                )
            return True
    return True


def _has_opaque_observe(module: models.Module) -> bool:
    """Whether an unreadable helper may be wiring observers."""
    decoded = {id(observer.call) for observer in _ast.observers(module)}
    for call in module.walk(ast.Call):
        func = call.func
        name = (
            func.attr
            if isinstance(func, ast.Attribute)
            else func.id
            if isinstance(func, ast.Name)
            else None
        )
        if name is not None and name.startswith("observe") and id(call) not in decoded:
            return True
    return False


def _base_may_observe(context: models.CharmContext) -> bool:
    """Whether the charm class may inherit a ``secret-changed`` observer.

    Follows the bases of each class handed to ``ops.main()``. One that
    isn't in the charm's files comes from a package charmlint can't read,
    so it may observe the event. One in a vendored library can be read.
    """
    modules = list(
        context.modules(models.Scope.SRC, models.Scope.OWNED_LIB, models.Scope.VENDORED_LIB)
    )
    pending: list[tuple[models.Module, ast.ClassDef]] = []
    for module in context.charm_sources():
        imports = _ast.Imports.of(module)
        for call in module.walk(ast.Call):
            if _ast.call_target(call, imports) in _ast.OPS_MAIN_TARGETS and call.args:
                name = imports.resolve(call.args[0])
                if name is not None:
                    pending.extend(_find_class(name, module, modules))
    seen: set[int] = set()
    while pending:
        module, node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if module.scope is models.Scope.VENDORED_LIB and _mentions_secret_changed(module):
            return True
        imports = _ast.Imports.of(module)
        for base in node.bases:
            # ``TypedCharmBase[CharmConfig]`` inherits from ``TypedCharmBase``.
            name = imports.resolve(base.value if isinstance(base, ast.Subscript) else base)
            if name is not None and name.partition(".")[0] in _PLAIN_BASE_MODULES:
                continue
            found = _find_class(name, module, modules) if name is not None else []
            if not found:
                return True
            pending.extend(found)
    return False


def _find_class(
    name: str, module: models.Module, modules: Iterable[models.Module]
) -> list[tuple[models.Module, ast.ClassDef]]:
    """The definitions that *name*, as resolved in *module*, may refer to.

    A dotted name has to be in a file or package named like the module it
    was imported from, so that ``paas_charm.go.Charm`` doesn't match an
    unrelated ``Charm``. A bare one is in *module* itself, or else came from
    a relative import, which could be any of *modules*.
    """
    parent, _, class_name = name.rpartition(".")
    if not parent:
        own = [(module, node) for node in module.walk(ast.ClassDef) if node.name == class_name]
        if own:
            return own
    package = parent.rpartition(".")[2]
    return [
        (candidate, node)
        for candidate in modules
        if not package or package in pathlib.PurePosixPath(candidate.path).with_suffix("").parts
        for node in candidate.walk(ast.ClassDef)
        if node.name == class_name
    ]


def _secret_variables(module: models.Module) -> set[str]:
    """Names in *module* that hold a secret fetched from the model.

    ``key = self.model.get_secret(...)`` names a secret without saying
    ``secret``, so the assignment is what makes ``key.get_content()`` a
    read of secret content.
    """
    names: set[str] = set()
    for node in module.walk(ast.Assign, ast.AnnAssign):
        if not isinstance(node.value, ast.Call) or not _fetches_secret(node.value):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name | ast.Attribute):
                names.add(target.id if isinstance(target, ast.Name) else target.attr)
    return names


def _reads_content(call: ast.Call, imports: _ast.Imports, variables: set[str]) -> bool:
    """Whether *call* reads the content of a Juju secret."""
    if not isinstance(call.func, ast.Attribute) or call.func.attr not in _CONTENT_READS:
        return False
    if _ast.call_target(call, imports) in _OPS_SECRET_CALLS:
        return True
    return _is_secret(call.func.value, variables)


def _is_secret(expr: ast.expr, variables: set[str]) -> bool:
    """Whether *expr*, the receiver of a content read, is a Juju secret.

    Only the receiver's own name counts, not the names inside it, so
    ``vault.get_secret(path).get_content()`` is not a read. A capitalised
    name is a class, and only ops' ``Secret`` is one whose content is
    read, which the import check handles.
    """
    if isinstance(expr, ast.Subscript):
        return _is_secret(expr.value, variables)
    if isinstance(expr, ast.Call):
        return _fetches_secret(expr) or _is_own_secret_helper(expr)
    if isinstance(expr, ast.Name):
        name = expr.id
    elif isinstance(expr, ast.Attribute):
        name = expr.attr
    else:
        return False
    if name in variables:
        return True
    return not name[:1].isupper() and _names_secret(name)


def _fetches_secret(call: ast.Call) -> bool:
    """Whether *call* fetches a Juju secret handle from the ops model."""
    if not isinstance(call.func, ast.Attribute) or call.func.attr != "get_secret":
        return False
    receiver = _ast.receiver(call)
    # ``self.model``, ``charm.model``, ``framework.model`` and ``self._model``:
    # every way charms reach the model still names it ``model``.
    return receiver is not None and receiver.lstrip("_") == "model"


def _is_own_secret_helper(call: ast.Call) -> bool:
    """Whether *call* is a method on ``self`` whose name says ``secret``."""
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "self"
        and _names_secret(func.attr)
    )


def _names_secret(name: str) -> bool:
    """Whether a ``_``-separated *name* has ``secret`` or ``secrets`` as a word."""
    return any(word in ("secret", "secrets") for word in name.casefold().split("_"))
