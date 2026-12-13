"""Juju-ness rules — using Juju's and ops' own APIs the way they expect."""

import ast

from .. import _ast
from .. import _models as models
from ._base import Rule

_CHANGED_EVENT = "secret_changed"

# ops' Secret content readers, and the canonical names :meth:`Imports.resolve`
# gives the two that ops also offers as class methods on ``Secret``.
_CONTENT_READS = frozenset({"get_content", "peek_content"})
_OPS_SECRET_CALLS = frozenset({"ops.Secret.get_content", "ops.Secret.peek_content"})


class NoSecretChangedObserver(Rule):
    """Flag a charm that reads Juju secrets but never observes ``secret-changed``.

    ``secret-changed`` fires when the content of a tracked secret changes.
    A charm that reads secret content and never handles the event keeps
    working with the old value until some other event fires, so an operator
    who updates a secret sees no effect, possibly for a long time.

    A charm matches when its own source, or a library it publishes, reads a
    secret anywhere: ``get_content``/``peek_content`` on something whose
    name says ``secret`` or that was assigned a secret fetched from the
    model, or ``Secret.get_content``/``Secret.peek_content`` with ``Secret``
    imported from ``ops``. Every read is reported, on its own line. A
    ``get_secret`` on anything but the model is a different API and does
    not count. A ``get_secret`` counts only when the charm reads secret
    content somewhere: one used purely to remove a secret the charm owns
    never goes stale, so a handle on its own is not a read.

    The rule stays quiet wherever the charm might already handle the event:
    a literal ``secret-changed`` observer; any ``<...>.on.secret_changed``
    reference; an observer whose event could not be decoded; or a helper
    whose name starts with ``observe`` that may wire it dynamically. Reads
    in vendored libraries and tests are outside the charm's own source.
    """

    category = "JUJU"
    number = 1
    name = "no-secret-changed-observer"
    description = "Charm reads Juju secrets but does not observe secret-changed"
    default_severity = models.Severity.WARNING
    reference_url = "https://canonical.com/juju/docs/ops/latest/howto/manage-secrets/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        # (module, call, is a content read), in source order within each module.
        reads: list[tuple[models.Module, ast.Call, bool]] = []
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
            for call in sorted(module.walk(ast.Call), key=lambda c: c.lineno):
                if _reads_content(call, imports, variables):
                    reads.append((module, call, True))
                elif _fetches_secret(call):
                    reads.append((module, call, False))
        if not any(is_content for _, _, is_content in reads):
            # Every match is a bare ``get_secret``: a handle the charm uses
            # for something other than reading, so no value can go stale.
            return []
        findings = []
        reported: set[tuple[str, int]] = set()
        for module, call, _ in reads:
            # A chained ``get_secret(...).get_content()`` is one read on
            # one line, not two findings for the same line.
            if (module.path, call.lineno) in reported:
                continue
            reported.add((module.path, call.lineno))
            findings.append(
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
            )
        return findings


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
    value = call.func.value
    return (
        _says_secret(value)
        or _ast.call_target(call, imports) in _OPS_SECRET_CALLS
        or (isinstance(value, ast.Name) and value.id in variables)
        or (isinstance(value, ast.Attribute) and value.attr in variables)
    )


def _fetches_secret(call: ast.Call) -> bool:
    """Whether *call* fetches a Juju secret handle from the ops model."""
    if not isinstance(call.func, ast.Attribute) or call.func.attr != "get_secret":
        return False
    receiver = _ast.receiver(call)
    # ``self.model``, ``charm.model``, ``framework.model``, ``self._model`` —
    # every way charms reach the model still names it ``model``.
    return receiver is not None and receiver.lstrip("_") == "model"


def _says_secret(expr: ast.expr) -> bool:
    """Whether any name in *expr* has ``secret`` as one of its words."""
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and _names_secret(node.id):
            return True
        if isinstance(node, ast.Attribute) and _names_secret(node.attr):
            return True
    return False


def _names_secret(name: str) -> bool:
    """Whether a ``_``-separated *name* has ``secret`` or ``secrets`` as a word."""
    return any(word in ("secret", "secrets") for word in name.casefold().split("_"))
