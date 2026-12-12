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
    secret anywhere: ``<...>.get_secret(...)``, ``get_content``/
    ``peek_content`` on something whose name says ``secret``, or
    ``Secret.get_content``/``Secret.peek_content`` with ``Secret`` imported
    from ``ops``.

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
        reads: list[tuple[models.Module, ast.Call]] = []
        for module in context.charm_sources():
            if _mentions_secret_changed(module) or _has_opaque_observe(module):
                return []
            for observer in _ast.observers(module):
                if observer.event == _CHANGED_EVENT or _may_observe_secret_changed(
                    module, observer
                ):
                    return []
            imports = _ast.Imports.of(module)
            reads.extend(
                (module, call) for call in module.walk(ast.Call) if _is_secret_read(call, imports)
            )
        if not reads:
            return []
        module, call = reads[0]
        return [
            self.diagnostic(
                "Charm reads Juju secrets but never handles 'secret-changed', "
                "so a changed secret value is only picked up when another event fires",
                path=module.path,
                line=call.lineno,
                fix_hint=(
                    "Add `framework.observe(self.on.secret_changed, self._on_secret_changed)` "
                    "in __init__ and a handler that re-reads the secret and reconciles"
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


def _is_secret_read(call: ast.Call, imports: _ast.Imports) -> bool:
    """Whether *call* reads a Juju secret."""
    if not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr == "get_secret":
        return True
    if call.func.attr not in _CONTENT_READS:
        return False
    return _says_secret(call.func.value) or _ast.call_target(call, imports) in _OPS_SECRET_CALLS


def _says_secret(expr: ast.expr) -> bool:
    """Whether any name in *expr* spells ``secret``."""
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and "secret" in node.id.casefold():
            return True
        if isinstance(node, ast.Attribute) and "secret" in node.attr.casefold():
            return True
    return False
