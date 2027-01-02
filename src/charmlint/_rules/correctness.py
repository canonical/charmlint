"""Correctness rules — runtime-correctness issues in charm source."""

import ast
import dataclasses
import enum
from collections.abc import Callable, Iterator, Sequence

from .. import _ast
from .. import _models as models
from ._base import Rule


class DeferWithoutReturn(Rule):
    """Flag ``event.defer()`` not followed by ``return``.

    Logging and status updates between the ``defer()`` and the ``return``
    are allowed, since running them twice is harmless, and so is a
    ``break`` out of a loop with nothing after it.
    """

    category = "CORRECTNESS"
    number = 1
    name = "defer-without-return"
    description = "event.defer() not followed by return"
    default_severity = models.Severity.WARNING

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        def is_non_return(
            following: ast.stmt | None, _guarded: set[int], _reraises: set[int]
        ) -> bool:
            # A following `raise` is either reported by CORRECTNESS-002,
            # caught by an enclosing `with` or `except`, or a new exception
            # that a guard in a caller may catch. Exclude it here in every
            # case, rather than emit a second diagnostic or a false positive.
            return following is not None and not isinstance(following, ast.Return | ast.Raise)

        return [
            self.diagnostic(
                "event.defer() is not followed by "
                "`return` — the handler keeps "
                "executing after deferring, so any subsequent "
                "side effects run both now and on the "
                "deferred retry",
                path=path,
                line=line,
                fix_hint=(
                    "Add `return` after `event.defer()` "
                    "(logging and status updates in between "
                    "are fine) so the handler exits "
                    "cleanly and the deferred retry is the "
                    "only execution that performs follow-up "
                    "work"
                ),
            )
            for path, line in _find_defers_followed_by(context, match_next=is_non_return)
        ]


class DeferBeforeRaise(Rule):
    """Flag ``event.defer()`` followed by a re-raise.

    An uncaught exception fails the hook, so the framework never commits
    and the ``defer()`` is never saved. Juju retries the failed hook by
    default instead, which makes the ``defer()`` redundant. Either re-raise
    without deferring (if the failure should propagate) or defer and return
    (if the event should be retried later).

    Only a re-raise is reported: a bare ``raise``, or ``raise e`` in an
    ``except ... as e`` clause. Raising a new exception after ``defer()`` is
    a common way to hand a status to a guard
    (``sunbeam_guard.WaitingExceptionError``, ``StopCharm``) that catches it
    and lets the hook succeed, and the guard is often in a caller, where
    this rule can't see it. A re-raise inside a ``with`` body, or inside the
    body of a ``try`` that has an ``except`` clause, in the same function
    isn't reported either, because a context manager such as a status guard,
    or that ``except`` clause, may catch it.
    """

    category = "CORRECTNESS"
    number = 2
    name = "defer-before-raise"
    description = "event.defer() followed by a re-raise"
    default_severity = models.Severity.WARNING

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        def is_uncaught_reraise(
            following: ast.stmt | None, guarded: set[int], reraises: set[int]
        ) -> bool:
            return (
                isinstance(following, ast.Raise)
                and (following.exc is None or id(following) in reraises)
                and id(following) not in guarded
            )

        return [
            self.diagnostic(
                "event.defer() is followed by a re-raise "
                "— the exception fails the hook, so the "
                "defer is never saved, and Juju retries the "
                "failed hook instead, making the defer redundant",
                path=path,
                line=line,
                fix_hint=(
                    "Either drop the `event.defer()` (if the "
                    "failure should propagate) or replace the "
                    "`raise` with `return` (if the event "
                    "should be retried)"
                ),
            )
            for path, line in _find_defers_followed_by(context, match_next=is_uncaught_reraise)
        ]


class ExecResultNotConsumed(Rule):
    """Flag bare ``container.exec(...)`` calls whose result is discarded.

    A bare ``container.exec(...)`` starts the process but never waits for it,
    never captures its exit code, and can stall the container if ``stdout``
    or ``stderr`` fills the pipe buffer. The result must either be assigned (so the
    caller can ``.wait()`` / ``.wait_output()`` later) or chained directly,
    e.g. ``container.exec(...).wait_output()``.
    """

    category = "CORRECTNESS"
    number = 3
    name = "exec-result-not-consumed"
    description = "container.exec() result not consumed (no .wait() / .wait_output())"
    default_severity = models.Severity.ERROR

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            for node in module.walk(ast.Expr):
                # Only bare expression statements are problematic. A chained
                # ``.wait()`` parses as ``Call(func=Attribute(attr='wait',
                # value=Call(attr='exec', ...)))`` — the outer Expr.value is
                # the wait call, not the exec call — so matching on the
                # statement's own call naturally skips chained calls.
                call = node.value
                if not isinstance(call, ast.Call):
                    continue
                target = _ast.call_target(call)
                if target is None or not target.endswith(".exec"):
                    continue
                # Only ops.Container.exec() (Pebble) is non-blocking and needs a
                # trailing .wait*(). Charms conventionally name that receiver
                # ``container`` (e.g. ``container``, ``self.container``,
                # ``self._container``). The data-platform ``WorkloadBase.exec()``
                # wrapper — ``self.workload.exec(...)``, ``self.exec(...)`` — blocks
                # internally (subprocess, or an internal ``.wait_output()``) and
                # returns a str, so discarding its result is correct. Gating on the
                # receiver name keeps those wrappers from being flagged. This can
                # miss a container bound to an unconventional name, but that trade
                # avoids a large volume of false positives on the wrapper idiom.
                name = _ast.receiver(call)
                if name is None:
                    continue
                lname = name.lower()
                if not (lname == "container" or lname.endswith("_container")):
                    continue
                diagnostics.append(
                    self.diagnostic(
                        "container.exec() result not consumed — the process runs "
                        "asynchronously, no exit code is checked, and a full "
                        "stdout/stderr buffer can stall the container",
                        path=module.path,
                        line=call.lineno,
                        fix_hint=(
                            "Chain `.wait()` or `.wait_output()` on the call, "
                            "or assign the result and call `.wait*()` on it later"
                        ),
                    )
                )
        return diagnostics


def _find_defers_followed_by(
    context: models.CharmContext,
    match_next: Callable[[ast.stmt | None, set[int], set[int]], bool],
) -> list[tuple[str, int]]:
    """Find each ``event.defer()`` whose continuation matches ``match_next``.

    ``match_next`` receives the first statement after the ``event.defer()``
    that isn't harmless to run twice (see :func:`_is_harmless`) — or
    ``None`` if control then leaves the function/module — together with the
    ids of the statements that something may catch an exception around (see
    :func:`_guarded_statements`), and the ids of the ``raise <name>``
    statements that re-raise the exception being handled (see
    :func:`_handler_reraises`). Returns ``(path, lineno)`` for each
    matching ``event.defer()``.
    """
    found: list[tuple[str, int]] = []
    for module in context.charm_sources():
        continuations = list(_ast.walk_statements(module.tree.body))
        following_of = {id(statement): following for statement, following in continuations}
        guarded: set[int] | None = None
        reraises: set[int] = set()
        for statement, following in continuations:
            if not _is_event_defer(statement):
                continue
            if guarded is None:
                guarded = _guarded_statements(module.tree)
                reraises = _handler_reraises(module.tree)
            if match_next(_skip_harmless(following, following_of), guarded, reraises):
                found.append((str(module.file), statement.lineno))
    return found


def _skip_harmless(
    statement: ast.stmt | None, following_of: dict[int, ast.stmt | None]
) -> ast.stmt | None:
    """Follow the continuations from *statement* past harmless statements."""
    seen: set[int] = set()
    while statement is not None and _is_harmless(statement) and id(statement) not in seen:
        seen.add(id(statement))
        statement = following_of.get(id(statement))
    return statement


def _is_harmless(statement: ast.stmt) -> bool:
    """Whether running *statement* both now and on the deferred retry is fine.

    That's logging, a status assignment (``self.unit.status = ...``), an
    ``add_status`` call, ``pass``, and ``break``, whose continuation is
    whatever follows the loop.
    """
    if isinstance(statement, ast.Pass | ast.Break):
        return True
    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
        call = statement.value
        if _ast.is_logging_call(call):
            return True
        return isinstance(call.func, ast.Attribute) and call.func.attr == "add_status"
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, ast.AnnAssign):
        targets = [statement.target]
    else:
        return False
    return all(isinstance(target, ast.Attribute) and target.attr == "status" for target in targets)


def _guarded_statements(tree: ast.Module) -> set[int]:
    """Return the ids of statements where a raised exception may be caught.

    That's the body of any ``with``, since the context manager may swallow
    the exception, and the body of a ``try`` that has an ``except`` clause.
    A ``try`` with only a ``finally`` catches nothing. Only the enclosing
    function counts: a ``with`` around a nested ``def``
    doesn't guard the statements in it, since they run later, somewhere
    else. ``except``, ``else`` and ``finally`` clauses aren't guarded by
    their own ``try``.
    """
    guarded: set[int] = set()
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, inside = stack.pop()
        if inside and isinstance(node, ast.stmt):
            guarded.add(id(node))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            inside = False
        if isinstance(node, ast.With | ast.AsyncWith) or (
            isinstance(node, ast.Try | ast.TryStar) and node.handlers
        ):
            body = {id(child) for child in node.body}
            stack.extend(
                (child, inside or id(child) in body) for child in ast.iter_child_nodes(node)
            )
            continue
        stack.extend((child, inside) for child in ast.iter_child_nodes(node))
    return guarded


def _handler_reraises(tree: ast.Module) -> set[int]:
    """Return the ids of ``raise <name>`` statements that re-raise the handled exception.

    That's a ``raise`` of the name an enclosing ``except ... as <name>:``
    clause binds. A nested function or class in the clause doesn't count,
    since it runs later, somewhere else.
    """
    found: set[int] = set()
    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler) or handler.name is None:
            continue
        stack: list[ast.AST] = list(handler.body)
        while stack:
            node = stack.pop()
            if isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
            ):
                continue
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Name)
                and node.exc.id == handler.name
            ):
                found.add(id(node))
            stack.extend(ast.iter_child_nodes(node))
    return found


def _is_event_defer(node: ast.AST) -> bool:
    """True if ``node`` is the statement ``event.defer()``."""
    if not isinstance(node, ast.Expr):
        return False
    call = node.value
    return (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "defer"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "event"
        and not call.args
        and not call.keywords
    )


# Events whose `defer()` raises RuntimeError. `stop`, `remove`,
# `secret-expired` and `secret-rotate` override `defer()` in `ops.charm`;
# `pre-commit`, `commit`, `collect-unit-status` and `collect-app-status`
# are `LifecycleEvent`s, which raise from the base override in
# `ops.framework`. Action events are handled separately, by suffix.
_NON_DEFERRABLE_EVENTS = frozenset({
    "stop",
    "remove",
    "secret_expired",
    "secret_rotate",
    "pre_commit",
    "commit",
    "collect_unit_status",
    "collect_app_status",
})


def _is_non_deferrable(event: str) -> bool:
    """Whether ops raises from ``defer()`` on the event named *event*."""
    return event in _NON_DEFERRABLE_EVENTS or event.endswith("_action")


def _non_deferrable_handlers(module: models.Module) -> dict[str, list[str]]:
    """Map handler method name -> non-deferrable events it is registered for.

    One handler can be observed for several events, so every non-deferrable
    one is kept: a ``defer()`` in the handler raises for all of them.
    """
    handlers: dict[str, list[str]] = {}
    for observer in _ast.observers(module):
        if observer.event is None or observer.handler is None:
            continue
        if _is_non_deferrable(observer.event):
            handlers.setdefault(observer.handler, []).append(observer.event)
    return handlers


def _defer_calls(func: ast.FunctionDef | ast.AsyncFunctionDef, event: str) -> list[ast.Call]:
    """Return every ``<event>.defer()`` call in *func*, in walk order.

    Nested function definitions are walked as well: a ``defer()`` inside a
    closure still runs as part of the handler.
    """
    return [
        node
        for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and not node.args
        and not node.keywords
        and _ast.call_target(node) == f"{event}.defer"
    ]


class NonDeferrableEventDeferred(Rule):
    """Flag ``event.defer()`` inside a handler for a non-deferrable event.

    Only handlers registered as ``self.<handler>`` in a
    ``framework.observe(...)`` call are matched, and only ``defer()`` on a
    plain local name (the handler's event argument) counts — deferring a
    *different* event that was stashed on ``self`` isn't this bug.

    A handler observing both a deferrable and a non-deferrable event is
    still flagged: the ``defer()`` raises whenever the non-deferrable
    event is the one being dispatched.
    """

    category = "CORRECTNESS"
    number = 4
    name = "non-deferrable-event-deferred"
    description = "event.defer() called in a handler for a non-deferrable event"
    default_severity = models.Severity.ERROR
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/explanation/defer-guidance/"
        "#not-possible-actions-shutting-down-framework-generated-events-secrets"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            diagnostics.extend(self._check_module(module))
        return diagnostics

    def _check_module(self, module: models.Module) -> list[models.Diagnostic]:
        handlers = _non_deferrable_handlers(module)
        if not handlers:
            return []
        diagnostics: list[models.Diagnostic] = []
        # `handlers` was built from the module's observe calls; walk the
        # module's functions to find the ones those calls named.
        for func in module.functions():
            if func.name not in handlers:
                continue
            events = handlers[func.name]
            # The event argument is the handler's second parameter; a
            # `defer()` on any other local name is a different object.
            params = [arg.arg for arg in func.args.args]
            if len(params) < 2:
                continue
            event_param = params[1]
            pretty = ", ".join(f"'{event.replace('_', '-')}'" for event in events)
            for call in _defer_calls(func, event_param):
                diagnostics.append(
                    self.diagnostic(
                        f"'{func.name}' calls {event_param}.defer(), but is registered for "
                        f"{pretty}, which cannot be deferred — this raises RuntimeError "
                        f"at runtime",
                        path=module.path,
                        line=call.lineno,
                        fix_hint=(
                            "Remove the defer() call: handle the condition inline, retry "
                            "briefly, or (for actions) fail the action with a message"
                        ),
                    )
                )
        return diagnostics


# The events ``ops.CharmEvents`` declares for every charm, whatever its
# metadata says. Kept as literals rather than read from an installed ops:
# charmlint lints a charm it does not import, and the charm's ops version
# is not charmlint's.
_LIFECYCLE_EVENTS = frozenset({
    "install",
    "start",
    "stop",
    "remove",
    "update_status",
    "config_changed",
    "upgrade_charm",
    "pre_series_upgrade",
    "post_series_upgrade",
    "leader_elected",
    "leader_settings_changed",
    "collect_metrics",
    "secret_changed",
    "secret_expired",
    "secret_rotate",
    "secret_remove",
    "collect_app_status",
    "collect_unit_status",
})

# The per-name events ``CharmBase.__init__`` defines from the charm's
# metadata, as ``<name><suffix>``. Each entry gives the suffix, the
# metadata section the name has to be declared in, and how to describe
# that declaration in a fix hint.
_METADATA_EVENTS: tuple[tuple[str, str, str], ...] = (
    ("_relation_created", "relations", "an endpoint under `provides:`, `requires:` or `peers:`"),
    ("_relation_joined", "relations", "an endpoint under `provides:`, `requires:` or `peers:`"),
    ("_relation_changed", "relations", "an endpoint under `provides:`, `requires:` or `peers:`"),
    ("_relation_departed", "relations", "an endpoint under `provides:`, `requires:` or `peers:`"),
    ("_relation_broken", "relations", "an endpoint under `provides:`, `requires:` or `peers:`"),
    ("_storage_attached", "storage", "a storage under `storage:`"),
    ("_storage_detaching", "storage", "a storage under `storage:`"),
    ("_pebble_ready", "containers", "a container under `containers:`"),
    ("_pebble_custom_notice", "containers", "a container under `containers:`"),
    ("_pebble_check_failed", "containers", "a container under `containers:`"),
    ("_pebble_check_recovered", "containers", "a container under `containers:`"),
    ("_action", "actions", "an action under `actions:`"),
)

_CHARM_EVENTS_BASES = frozenset({"ops.CharmEvents", "ops.charm.CharmEvents"})
_EVENT_SOURCE = frozenset({"ops.EventSource", "ops.framework.EventSource"})


def _names(section: models.Yaml) -> set[str]:
    """Return the underscored declared names in a metadata section.

    Juju spells endpoint, storage, container and action names with
    hyphens; ops replaces them with underscores when it defines the
    events, so that is the form to compare against. A key YAML did not
    construct as a string (an unquoted ``on:`` is the boolean ``True``
    under YAML 1.1) is not a name any of these sections can use.
    """
    return {key.replace("-", "_") for key in section if isinstance(key, str)}


def _base_names(node: ast.ClassDef, imports: _ast.Imports) -> list[str | None]:
    """Return each base of *node*, resolved through *imports*.

    An entry is ``None`` for a base that is not a plain name chain — a
    subscripted generic, say — which is a base this rule cannot identify.
    """
    return [imports.resolve(base) for base in node.bases]


def _custom_event_names(context: models.CharmContext) -> tuple[set[str], bool]:
    """Return the event names the charm's own code defines, and whether that is all.

    Two ways a charm adds an event to ``self.on``: an ``EventSource`` on
    a ``CharmEvents`` subclass, or a ``define_event`` call. Both are
    swept for over the *whole* charm, vendored libraries included — an
    event a library defines is as real as one the charm defines, and
    over-collecting here only ever makes the rule quieter.

    The flag is ``False`` when a ``define_event`` call was found whose
    name could not be read statically (``f"{alias}_database_created"``,
    the data-platform libraries' idiom). The charm then has events this
    rule cannot name, so no event name can be called impossible —
    ``self.on`` is the same object throughout a charm, and there is no
    telling from a call site which object a library's ``self.on`` was.
    Handler names are unaffected, so that half of the rule still runs.
    """
    found: set[str] = set()
    complete = True
    for module in context.modules():
        imports = _ast.Imports.of(module)
        for node in module.walk(ast.ClassDef):
            if not _CHARM_EVENTS_BASES.intersection(
                base for base in _base_names(node, imports) if base
            ):
                continue
            found.update(_event_sources(node, imports))
        for call in module.walk(ast.Call):
            if not (isinstance(call.func, ast.Attribute) and call.func.attr == "define_event"):
                continue
            name = _ast.dict_key(call.args[0]) if call.args else None
            if name is None:
                complete = False
            else:
                found.add(name)
    return found, complete


def _event_sources(node: ast.ClassDef, imports: _ast.Imports) -> Iterator[str]:
    """Yield the ``x = EventSource(...)`` attribute names declared in *node*."""
    for statement in node.body:
        if not isinstance(statement, ast.Assign) or not isinstance(statement.value, ast.Call):
            continue
        if imports.resolve(statement.value.func) not in _EVENT_SOURCE:
            continue
        for target in statement.targets:
            if isinstance(target, ast.Name):
                yield target.id


def _on_receiver(expr: ast.expr) -> str | None:
    """Return the object an observed event hangs off, e.g. ``"self"``.

    ``self.on.config_changed`` and ``self.on['db'].relation_changed`` both
    give ``"self"``; ``self.database.on.database_created`` gives
    ``"self.database"``, which is a library's own event source rather than
    the charm's. Returns ``None`` when the expression is not an event
    reference this rule recognises.
    """
    if isinstance(expr, ast.Call):
        # getattr(self.on, '<event>')
        target = expr.args[0] if expr.args else None
        if isinstance(target, ast.Attribute) and target.attr == "on":
            return _ast.dotted_name(target.value)
        return None
    if not isinstance(expr, ast.Attribute):
        return None
    parent = expr.value
    if isinstance(parent, ast.Subscript):
        parent = parent.value
    if isinstance(parent, ast.Attribute) and parent.attr == "on":
        return _ast.dotted_name(parent.value)
    return None


@dataclasses.dataclass(frozen=True)
class _CharmClass:
    """A charm class, with what its ``observe`` calls can legitimately name."""

    node: ast.ClassDef
    # Every name that could answer ``self.<name>`` — methods, class
    # attributes and anything assigned to ``self`` in a method body.
    # Deliberately over-collected: a name here silences the rule.
    attributes: frozenset[str]
    # False when the class does something that makes its attributes
    # unknowable (``setattr``, a ``__getattr__``), so no handler can be
    # called missing.
    attributes_known: bool
    # False when the class replaces ``on`` with an event source this rule
    # could not resolve, so no event name can be called impossible.
    events_known: bool


def _charm_classes(module: models.Module, custom_events: set[str]) -> Iterator[_CharmClass]:
    """Yield each class in *module* whose ``self.on`` is the charm's own.

    Only a class whose bases are *all* ``ops.CharmBase`` qualifies. A charm
    built on an intermediate base class — a shared base in another package,
    or one of the framework wrappers — inherits handlers this rule cannot
    see and may inherit a different ``on``, so it is skipped rather than
    guessed at.
    """
    imports = _ast.Imports.of(module)
    for node in module.walk(ast.ClassDef):
        bases = _base_names(node, imports)
        if not bases or any(base not in _ast.CHARM_BASES for base in bases):
            continue
        yield _CharmClass(
            node=node,
            attributes=frozenset(_attribute_names(node)),
            attributes_known=not _has_dynamic_attributes(node),
            events_known=_events_are_known(node, custom_events),
        )


def _attribute_names(node: ast.ClassDef) -> Iterator[str]:
    """Yield every name ``self.<name>`` could resolve to on *node*.

    Methods (at any nesting, so one defined under ``if TYPE_CHECKING:``
    still counts), class-level assignments, and attributes assigned to
    ``self`` anywhere in the body.
    """
    for child in ast.walk(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            yield child.name
        elif (
            isinstance(child, ast.Attribute)
            and isinstance(child.ctx, ast.Store)
            and isinstance(child.value, ast.Name)
            and child.value.id == "self"
        ):
            yield child.attr
    for statement in node.body:
        # A class-body import binds a class attribute, which is how a
        # charm too big for one file hangs its action handlers off
        # ``from actions.enable import on_enable_action``.
        if isinstance(statement, ast.Import | ast.ImportFrom):
            for alias in statement.names:
                yield (alias.asname or alias.name).split(".", 1)[0]
            continue
        targets = (
            [statement.target]
            if isinstance(statement, ast.AnnAssign)
            else statement.targets
            if isinstance(statement, ast.Assign)
            else []
        )
        for target in targets:
            if isinstance(target, ast.Name):
                yield target.id


def _has_dynamic_attributes(node: ast.ClassDef) -> bool:
    """Whether *node* can grow attributes this rule cannot enumerate."""
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id == "setattr":
            return True
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and child.name in (
            "__getattr__",
            "__getattribute__",
        ):
            return True
    return False


def _events_are_known(node: ast.ClassDef, custom_events: set[str]) -> bool:
    """Whether *node*'s ``on`` is an event source this rule can enumerate.

    A charm that declares its own ``on = MyCharmEvents()`` is understood
    when ``MyCharmEvents`` is one of the ``CharmEvents`` subclasses found
    in the charm tree. When it is not — a base class from a pip
    dependency, say — the events it adds are invisible, and the rule
    stays silent for the whole class.
    """
    for statement in node.body:
        if not isinstance(statement, ast.AnnAssign | ast.Assign):
            continue
        targets = [statement.target] if isinstance(statement, ast.AnnAssign) else statement.targets
        if not any(isinstance(t, ast.Name) and t.id == "on" for t in targets):
            continue
        value = statement.value
        if not isinstance(value, ast.Call):
            return False
        name = _ast.dotted_name(value.func)
        if name is None or name.rsplit(".", 1)[-1] not in custom_events:
            return False
    return True


class ObserveTargetMismatch(Rule):
    """Detect ``framework.observe()`` calls that cannot possibly work.

    Both arguments are resolved: the event has to be one the charm
    really has, and the handler has to be a method the charm class
    really defines. Either one wrong is an ``AttributeError`` the first
    time the charm is constructed, which is every hook — the charm is
    completely dead, and only a deploy shows it. Rename refactors are
    the usual cause: an endpoint renamed in ``charmcraft.yaml`` but not
    in ``src/``, or a handler renamed and one observer missed.

    Silence is the answer to anything the rule cannot resolve: an event
    reference built from a variable, a handler on another object, a
    charm class with a base this rule cannot see, a custom event source
    it cannot find, or a ``define_event`` call with a computed name. A
    charm that is merely hard to read must not be reported as broken.
    Each half is silenced on its own, so a charm whose event names are
    unknowable is still checked for handlers that do not exist.

    Both halves are reported when both are broken. Only the event
    raises at runtime — the arguments are evaluated left to right — but
    a rename refactor that missed both wants both listed, so that one
    pass over the findings fixes the call rather than two.
    """

    category = "CORRECTNESS"
    number = 8
    name = "observe-target-mismatch"
    description = "framework.observe() names an event or handler that cannot exist"
    default_severity = models.Severity.ERROR
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/reference/ops/#ops.Framework.observe"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        custom_events, complete = _custom_event_names(context)
        known_events = self._known_events(context, custom_events) if complete else None
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            observers = _ast.observers(module)
            for charm in _charm_classes(module, custom_events):
                diagnostics.extend(self._check_class(charm, observers, module, known_events))
        return diagnostics

    def _known_events(
        self, context: models.CharmContext, custom_events: set[str]
    ) -> set[str] | None:
        """Return every event the charm can have, or ``None`` if unknowable.

        A charm with no metadata at all has nothing to derive event names
        from, and reporting every metadata-derived event as impossible
        would be a rule failure rather than a charm one.
        """
        if not context.metadata.present:
            return None
        known = set(_LIFECYCLE_EVENTS) | custom_events
        sections = {
            "relations": _names(context.metadata.get("provides"))
            | _names(context.metadata.get("requires"))
            | _names(context.metadata.get("peers")),
            "storage": _names(context.metadata.get("storage")),
            "containers": _names(context.metadata.get("containers")),
            "actions": _names(context.actions),
        }
        for suffix, section, _ in _METADATA_EVENTS:
            known.update(f"{name}{suffix}" for name in sections[section])
        return known

    def _check_class(
        self,
        charm: _CharmClass,
        observers: list[_ast.Observer],
        module: models.Module,
        known_events: set[str] | None,
    ) -> Iterator[models.Diagnostic]:
        """Report each broken ``observe`` call in one charm class."""
        nodes = {id(node) for node in ast.walk(charm.node)}
        for observer in observers:
            if id(observer.call) not in nodes:
                continue
            for diagnostic in (
                self._check_event(observer, charm, module, known_events),
                self._check_handler(observer, charm, module),
            ):
                if diagnostic is not None:
                    yield diagnostic

    def _check_event(
        self,
        observer: _ast.Observer,
        charm: _CharmClass,
        module: models.Module,
        known_events: set[str] | None,
    ) -> models.Diagnostic | None:
        """Report an event the charm cannot have, if this is one."""
        if known_events is None or not charm.events_known or observer.event is None:
            return None
        # Only the charm's own ``self.on`` is described by the charm's
        # metadata; ``self.<lib>.on.<event>`` belongs to that library.
        if _on_receiver(observer.call.args[0]) != "self":
            return None
        if observer.event in known_events:
            return None
        return self.diagnostic(
            f"Charm has no event 'self.on.{observer.event}' — it is not a lifecycle event, "
            f"and nothing declared in the charm's metadata defines it",
            path=module.path,
            line=observer.call.args[0].lineno,
            fix_hint=self._event_hint(observer.event),
        )

    def _event_hint(self, event: str) -> str:
        """Suggest the declaration a metadata-derived event name is missing."""
        for suffix, _, declaration in _METADATA_EVENTS:
            if event.endswith(suffix) and len(event) > len(suffix):
                name = event[: -len(suffix)].replace("_", "-")
                return (
                    f"Declare '{name}' as {declaration} in charmcraft.yaml, "
                    f"or correct the event name"
                )
        return "Correct the event name, or define it on the charm's `CharmEvents` subclass"

    def _check_handler(
        self, observer: _ast.Observer, charm: _CharmClass, module: models.Module
    ) -> models.Diagnostic | None:
        """Report a handler the charm class does not define, if this is one."""
        if not charm.attributes_known or observer.handler is None:
            return None
        if observer.handler in charm.attributes:
            return None
        return self.diagnostic(
            f"Observer handler 'self.{observer.handler}' is not defined on '{charm.node.name}'",
            path=module.path,
            line=observer.call.args[1].lineno,
            fix_hint=(
                f"Define `{observer.handler}` on '{charm.node.name}', "
                f"or point the observer at the handler it was renamed to"
            ),
        )


class ContainerNameMismatch(Rule):
    """Detect ``get_container()`` calls naming an undeclared container.

    A container name that isn't declared under ``containers:`` raises
    ``ops.ModelError`` the first time the hook runs, and the classic way
    to get there is to assume the container is named after the app.

    Only the charm's own ``src/`` is checked. A library the charm
    publishes is written to run inside *other* charms, so a container
    name there refers to a container this charm's metadata has no reason
    to declare.

    Nothing is reported unless the charm declares at least one container
    of its own, and nothing at all is reported for a charm using a
    charmcraft ``extensions:`` profile. Both are cases where the
    containers charmcraft ends up building are not the containers
    charmlint can read: a ``go-framework`` charm's ``app`` container is
    injected by the extension, and a charm whose metadata is generated
    (from a ``metadata.yaml.j2``, say) declares its containers somewhere
    charmlint never sees. Reporting those means reporting a charm we
    failed to understand.
    """

    category = "CORRECTNESS"
    number = 9
    name = "container-name-mismatch"
    description = "get_container() names a container not declared in containers:"
    default_severity = models.Severity.ERROR
    reference_url = "https://canonical.com/juju/docs/charmcraft/stable/reference/files/charmcraft-yaml-file/#charmcraft-yaml-key-containers"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        if context.metadata.get("extensions"):
            return []
        containers = context.metadata.get("containers")
        declared = {str(name) for name in containers}
        if not declared:
            return []
        diagnostics: list[models.Diagnostic] = []
        for module in context.modules(models.Scope.SRC):
            for name in _get_container_names(module):
                if name.value in declared:
                    continue
                known = ", ".join(f"'{c}'" for c in sorted(declared))
                diagnostics.append(
                    self.diagnostic(
                        f"get_container('{name.value}') does not match a container "
                        f"declared in {containers.source} — declared: {known}",
                        path=module.path,
                        line=name.lineno,
                        fix_hint=(
                            f"Use one of the declared names, or add '{name.value}' "
                            f"to 'containers:'"
                        ),
                    )
                )
        return diagnostics


class UnsortedSetIterationFeedingOutput(Rule):
    """Flag a file or container write whose content depends on the order of a set.

    A set of strings iterates in a different order in each Python process,
    and every hook is a new process. If that order decides what a charm
    writes, the file differs between hooks although nothing has changed. A
    charm that restarts its workload when a file changes then restarts it for
    nothing.

    The rule reports a ``Container.push``, a file write (``write_text``,
    ``write``, ``json.dump``), or a template ``render(source, target, ...)`` in
    two cases. In the first, the content is built from the whole set, such as
    ``"\\n".join(certificates)``. In the second, a loop over the set writes each
    item to a path that doesn't come from the item, such as
    ``f"{index}.crt"`` with ``enumerate``.

    A set is recognised from ``{...}``, ``set(...)``, ``frozenset(...)``, a
    function annotated as returning a set, or an attribute assigned from a
    parameter annotated as a set. The set and the write must be in the same
    function.

    These aren't reported:

    - anything sorted with ``sorted(...)``
    - a loop that writes each item to a path named after the item
    - a write after the set has been compared with ``==`` or ``!=``, because it
      only happens when the set has changed
    - relation data
    """

    category = "CORRECTNESS"
    number = 10
    name = "unsorted-set-iteration-feeding-output"
    description = "File or container write whose content depends on the order of a set"
    default_severity = models.Severity.WARNING

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        return [
            self.diagnostic(
                f"what '{function}' writes here depends on the order of a set, which "
                "differs between hooks, so the output changes even when nothing else did",
                path=path,
                line=line,
                fix_hint="Sort the set first, for example `for item in sorted(items):`",
            )
            for path, line, function in _order_dependent_writes(context)
        ]


_GET_CONTAINER = "get_container"
_NAME_KEYWORD = "container_name"


def _get_container_names(module: models.Module) -> list[ast.Constant]:
    """Return the name node of each ``get_container("name")`` call in *module*.

    Matched on the method name alone. ``get_container`` is
    ``ops.Unit.get_container`` in practice — charmlint has no type
    inference, so a same-named method on an unrelated object would match
    too, but no such method is in common use in charms.
    """
    found: list[ast.Constant] = []
    for call in module.walk(ast.Call):
        if not isinstance(call.func, ast.Attribute) or call.func.attr != _GET_CONTAINER:
            continue
        name = _container_name(call)
        if name is not None:
            found.append(name)
    return found


def _container_name(call: ast.Call) -> ast.Constant | None:
    """Return the string-literal name a ``get_container`` call asks for.

    ``None`` for a name this rule cannot read: a variable, an f-string, a
    lookup into ``self.meta.containers``. Those are the spellings that
    *cannot* be checked against the declared names, and they are also the
    spellings that are usually right, so leaving them alone costs little.
    """
    argument = call.args[0] if call.args else _ast.keyword(call, _NAME_KEYWORD)
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return argument
    return None


# Annotations that mark a value as a set: the builtins, and their ``typing``
# and ``collections.abc`` spellings.
_SET_ANNOTATIONS = frozenset({"set", "frozenset", "Set", "FrozenSet", "MutableSet", "AbstractSet"})
_SET_CONSTRUCTORS = frozenset({"set", "frozenset"})
# Calls whose result is in the same order as their argument.
_ORDER_KEEPING_CALLS = frozenset({
    "enumerate",
    "filter",
    "format",
    "iter",
    "join",
    "list",
    "map",
    "repr",
    "reversed",
    "str",
    "tuple",
    "zip",
})
# Calls whose result says nothing about which item came last.
_ORDER_FREE_CALLS = frozenset({"all", "any", "bool", "float", "int", "len", "max", "min", "sum"})
_TEST_SCOPES = frozenset({
    models.Scope.TESTS_UNIT,
    models.Scope.TESTS_INTEGRATION,
    models.Scope.TESTS_OTHER,
})


class _Taint(enum.IntEnum):
    """How a value relates to a set."""

    NONE = 0
    # One item of a set, or something made from one item.
    ITEM = 1
    # The whole set, or something that has its order.
    ORDER = 2


@dataclasses.dataclass(frozen=True)
class _SetSources:
    """The names that give a set, wherever they appear in the charm's own code.

    charmlint has no type inference, so a function that returns a set is
    recognised by its name at the call site, and an event's set-valued
    attribute by the name that its class stores the parameter under.
    """

    calls: frozenset[str] = frozenset()
    attributes: frozenset[str] = frozenset()


def _order_dependent_writes(context: models.CharmContext) -> Iterator[tuple[str, int, str]]:
    """Yield the path, line, and function name of each write that depends on a set's order."""
    sources = _set_sources(context)
    for module in context.charm_sources():
        for func in module.functions():
            taints = dict.fromkeys(_set_params(func), _Taint.ORDER)
            loop_locals: set[str] = set()
            for statement in _statements(func.body):
                _update_taints(statement, taints, loop_locals, sources)
                for expr in _iter_exprs(statement):
                    if isinstance(expr, ast.Call) and _is_order_dependent(expr, taints, sources):
                        yield module.path, expr.lineno, func.name


def _set_sources(context: models.CharmContext) -> _SetSources:
    """Collect the functions and attributes that are annotated as sets.

    Vendored libraries are read too, because the charm calls into them: the
    annotation on a library's ``get_all_certificates()`` is what makes the
    charm's call recognisable.
    """
    calls: set[str] = set()
    attributes: set[str] = set()
    for module in context.modules():
        if module.scope in _TEST_SCOPES:
            continue
        for func in module.functions():
            if _is_set_annotation(func.returns):
                calls.add(func.name)
            if params := _set_params(func):
                attributes.update(_attrs_assigned_params(func, params))
    return _SetSources(calls=frozenset(calls), attributes=frozenset(attributes))


def _is_set_annotation(annotation: ast.expr | None) -> bool:
    """Return whether *annotation* marks a value as a set or frozenset."""
    if isinstance(annotation, ast.Name | ast.Attribute):
        name = annotation.id if isinstance(annotation, ast.Name) else annotation.attr
        return name in _SET_ANNOTATIONS
    if isinstance(annotation, ast.Subscript):
        return _is_set_annotation(annotation.value)
    return False


def _set_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Return the names of *func*'s parameters that are annotated as a set."""
    return {
        arg.arg
        for arg in (func.args.args + func.args.posonlyargs + func.args.kwonlyargs)
        if _is_set_annotation(arg.annotation)
    }


def _attrs_assigned_params(
    func: ast.FunctionDef | ast.AsyncFunctionDef, params: set[str]
) -> set[str]:
    """Return the ``self.<attr>`` names that *func* assigns from one of *params*.

    This is how an event class exposes a set: ``__init__`` stores its
    parameter, sometimes with a fallback such as ``param or set()``.
    """
    taints = dict.fromkeys(params, _Taint.ORDER)
    attrs: set[str] = set()
    for node in ast.walk(func):
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            continue
        if _taint(node.value, taints, _SetSources()) is not _Taint.ORDER:
            continue
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            name = _ast.dotted_name(target)
            if name is not None and name.startswith("self.") and name.count(".") == 1:
                attrs.add(name.removeprefix("self."))
    return attrs


def _statements(body: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield *body*'s statements in order, without those of nested definitions.

    ``_ast.walk_statements`` goes into nested functions, which
    ``Module.functions()`` already yields separately.
    """
    for statement in body:
        yield statement
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        for field in ("body", "orelse", "finalbody"):
            yield from _statements(getattr(statement, field, []))
        for handler in getattr(statement, "handlers", []):
            yield from _statements(handler.body)


def _update_taints(
    statement: ast.stmt,
    taints: dict[str, _Taint],
    loop_locals: set[str],
    sources: _SetSources,
) -> None:
    """Apply *statement*'s bindings to *taints*.

    *loop_locals* collects the names that a loop's body assigns, so that text
    built up within one iteration isn't mistaken for text built from them all.
    """
    if isinstance(statement, ast.Assign | ast.AnnAssign):
        taint = _Taint.NONE
        if statement.value is not None:
            taint = _taint(statement.value, taints, sources)
        if isinstance(statement, ast.AnnAssign) and _is_set_annotation(statement.annotation):
            taint = _Taint.ORDER
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        for target in targets:
            _bind(target, taint, taints)
    elif isinstance(statement, ast.AugAssign):
        added = _taint(statement.value, taints, sources)
        name = _ast.dotted_name(statement.target)
        if name is not None and added is not _Taint.NONE:
            taints[name] = added if name in loop_locals else _Taint.ORDER
    elif isinstance(statement, ast.For | ast.AsyncFor):
        _bind_loop(statement.target, statement.iter, taints, sources)
        for inner in _statements(statement.body):
            if isinstance(inner, ast.Assign):
                loop_locals.update(filter(None, map(_ast.dotted_name, inner.targets)))
    elif isinstance(statement, ast.With | ast.AsyncWith):
        for item in statement.items:
            if item.optional_vars is not None:
                _bind(item.optional_vars, _taint(item.context_expr, taints, sources), taints)
    elif isinstance(statement, ast.If):
        for name in _compared_names(statement):
            # An explicit entry also overrides an attribute that's known to be a set.
            taints[name] = _Taint.NONE


def _taint(expr: ast.expr | None, taints: dict[str, _Taint], sources: _SetSources) -> _Taint:
    """Return how *expr*'s value relates to a set."""

    def strongest(*exprs: ast.expr | None) -> _Taint:
        return max((_taint(e, taints, sources) for e in exprs), default=_Taint.NONE)

    match expr:
        case ast.Set():
            return _Taint.ORDER
        case ast.Name(id=name):
            return taints.get(name, _Taint.NONE)
        case ast.Attribute(value=value, attr=attr):
            dotted = _ast.dotted_name(expr)
            if dotted in taints:
                return taints[dotted]
            if attr in sources.attributes:
                return _Taint.ORDER
            return min(strongest(value), _Taint.ITEM)
        case ast.Subscript(value=value, slice=index):
            return min(strongest(value, index), _Taint.ITEM)
        case ast.Call():
            return _call_taint(expr, taints, sources)
        case ast.ListComp() | ast.SetComp() | ast.GeneratorExp() | ast.DictComp():
            return strongest(*(generator.iter for generator in expr.generators))
        case ast.JoinedStr(values=values) | ast.BoolOp(values=values):
            return strongest(*values)
        case ast.FormattedValue(value=value) | ast.Starred(value=value):
            return strongest(value)
        case ast.BinOp(left=left, right=right):
            return strongest(left, right)
        case ast.IfExp(body=body, orelse=orelse):
            return strongest(body, orelse)
        case ast.List(elts=elts) | ast.Tuple(elts=elts):
            return strongest(*elts)
        case ast.Dict(keys=keys, values=values):
            return strongest(*keys, *values)
    return _Taint.NONE


def _call_taint(call: ast.Call, taints: dict[str, _Taint], sources: _SetSources) -> _Taint:
    """Return how the result of *call* relates to a set.

    A call that isn't recognised might sort its argument, so it isn't taken to
    keep a set's order. What it makes from one item still belongs to that item.
    """
    name = _call_name(call)
    if name in sources.calls or name in _SET_CONSTRUCTORS:
        return _Taint.ORDER
    if name in _ORDER_FREE_CALLS:
        return _Taint.NONE
    inputs = [*call.args, *(kw.value for kw in call.keywords)]
    if isinstance(call.func, ast.Attribute):
        inputs.append(call.func.value)
    found = {_taint(value, taints, sources) for value in inputs}
    if name in _ORDER_KEEPING_CALLS and _Taint.ORDER in found:
        return _Taint.ORDER
    return _Taint.ITEM if _Taint.ITEM in found else _Taint.NONE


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


def _bind(target: ast.expr, taint: _Taint, taints: dict[str, _Taint]) -> None:
    """Record *taint* for each name that *target* binds.

    A subscript is skipped: ``d[k] = item`` doesn't give ``d`` a set's order.
    """
    if isinstance(target, ast.Tuple | ast.List):
        for element in target.elts:
            _bind(element, taint, taints)
    elif isinstance(target, ast.Starred):
        _bind(target.value, taint, taints)
    elif (name := _ast.dotted_name(target)) is not None:
        taints[name] = taint


def _bind_loop(
    target: ast.expr, iterable: ast.expr, taints: dict[str, _Taint], sources: _SetSources
) -> None:
    """Bind the names of a ``for`` loop over *iterable*.

    The index from ``enumerate`` isn't made from the item, and neither is what
    ``zip`` pairs it with, so those names aren't tainted by the set.
    """
    if isinstance(iterable, ast.Call) and isinstance(target, ast.Tuple):
        name = _call_name(iterable)
        if name == "enumerate" and iterable.args and len(target.elts) == 2:
            _bind(target.elts[0], _Taint.NONE, taints)
            _bind_loop(target.elts[1], iterable.args[0], taints, sources)
            return
        if name == "zip" and len(iterable.args) == len(target.elts):
            for element, zipped in zip(target.elts, iterable.args, strict=True):
                _bind_loop(element, zipped, taints, sources)
            return
    _bind(target, min(_taint(iterable, taints, sources), _Taint.ITEM), taints)


def _compared_names(statement: ast.If) -> Iterator[str]:
    """Yield the names that *statement* uses to check whether something changed.

    These are the names in ``if keys == current: return`` and in
    ``if keys != current:``. charmlint can't tell whether the other side is
    what the write would replace, so any such comparison counts.
    """
    leaves = _ast.is_terminal(statement.body[-1])
    for node in ast.walk(statement.test):
        if isinstance(node, ast.Compare) and any(
            isinstance(op, ast.NotEq) or (leaves and isinstance(op, ast.Eq)) for op in node.ops
        ):
            yield from filter(None, map(_ast.dotted_name, [node.left, *node.comparators]))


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


def _is_order_dependent(call: ast.Call, taints: dict[str, _Taint], sources: _SetSources) -> bool:
    """Return whether *call* writes something that depends on a set's order."""
    write = _destination_and_content(call)
    if write is None:
        return False
    destination, content = write
    written = max((_taint(value, taints, sources) for value in content), default=_Taint.NONE)
    if written is _Taint.ITEM:
        # Each item has its own destination, so the order makes no difference.
        return _taint(destination, taints, sources) is not _Taint.ITEM
    return written is _Taint.ORDER


def _destination_and_content(call: ast.Call) -> tuple[ast.expr, list[ast.expr]] | None:
    """Return where *call* writes and what it writes there, or ``None`` if it doesn't write.

    A Jinja ``Template.render(**context)`` only returns a string, so ``render``
    counts only when it's given a target. The same goes for a ``dump`` with no
    stream.
    """
    if not isinstance(call.func, ast.Attribute | ast.Name):
        return None
    keywords = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}
    arguments = [*call.args, *keywords.values()]
    match _call_name(call):
        case "write" | "write_text" | "write_bytes" if isinstance(call.func, ast.Attribute):
            return call.func.value, arguments
        case "push":
            position, keyword = 0, "path"
        case "dump" | "safe_dump":
            position, keyword = 1, "stream"
        case "render":
            position, keyword = 1, "target"
        case _:
            return None
    destination = call.args[position] if len(call.args) > position else keywords.get(keyword)
    if destination is None:
        return None
    return destination, [value for value in arguments if value is not destination]
