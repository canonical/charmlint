"""Correctness rules — runtime-correctness issues in charm source."""

import ast
import dataclasses
from collections.abc import Callable, Iterator, Sequence

from .. import _ast
from .. import _models as models
from ._base import Rule


class DeferWithoutReturn(Rule):
    """Flag ``event.defer()`` not immediately followed by ``return``."""

    category = "CORRECTNESS"
    number = 1
    name = "defer-without-return"
    description = "event.defer() not immediately followed by return"
    default_severity = models.Severity.WARNING

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        def is_non_return(following: ast.stmt | None) -> bool:
            # A following `raise` is a defer that never persists; that case
            # is reported by CORRECTNESS-002, so exclude it here rather than
            # emit a second diagnostic on the same line.
            return following is not None and not isinstance(following, ast.Return | ast.Raise)

        return [
            self.diagnostic(
                "event.defer() is not immediately followed by "
                "`return` — the handler keeps "
                "executing after deferring, so any subsequent "
                "side effects run both now and on the "
                "deferred retry",
                path=path,
                line=line,
                fix_hint=(
                    "Add `return` immediately after "
                    "`event.defer()` so the handler exits "
                    "cleanly and the deferred retry is the "
                    "only execution that performs follow-up "
                    "work"
                ),
            )
            for path, line in _find_defers_followed_by(context, match_next=is_non_return)
        ]


class DeferBeforeRaise(Rule):
    """Flag ``event.defer()`` immediately followed by ``raise``.

    An uncaught exception during a hook aborts the framework commit, so
    the ``defer()`` never persists — the event will not be re-emitted.
    Either raise without deferring (if the failure should propagate) or
    defer and return (if the event should be retried).
    """

    category = "CORRECTNESS"
    number = 2
    name = "defer-before-raise"
    description = "event.defer() immediately followed by raise"
    default_severity = models.Severity.WARNING

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        def is_raise(following: ast.stmt | None) -> bool:
            return isinstance(following, ast.Raise)

        return [
            self.diagnostic(
                "event.defer() is immediately followed by "
                "`raise` — the exception aborts the framework "
                "commit, so the defer never persists and the "
                "event will not be re-emitted",
                path=path,
                line=line,
                fix_hint=(
                    "Either drop the `event.defer()` (if the "
                    "failure should propagate) or replace the "
                    "`raise` with `return` (if the event "
                    "should be retried)"
                ),
            )
            for path, line in _find_defers_followed_by(context, match_next=is_raise)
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
    match_next: Callable[[ast.stmt | None], bool],
) -> list[tuple[str, int]]:
    """Find each ``event.defer()`` whose continuation matches ``match_next``.

    ``match_next`` receives the statement that executes immediately after
    the ``event.defer()`` — its next sibling in the same block, or, when the
    ``defer()`` is the last statement in its block, whatever runs once that
    block completes (``None`` if control then leaves the function/module).
    Returns ``(path, lineno)`` for each matching ``event.defer()``.
    """
    return [
        (str(module.file), statement.lineno)
        for module in context.charm_sources()
        for statement, following in _ast.walk_statements(module.tree.body)
        if _is_event_defer(statement) and match_next(following)
    ]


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


# Annotation spellings that mark a value as unordered: the ``set`` and
# ``frozenset`` builtins and their ``typing``/``collections.abc`` spellings.
_SET_ANNOTATIONS = frozenset({"set", "frozenset", "Set", "FrozenSet", "MutableSet", "AbstractSet"})
_SET_CONSTRUCTORS = frozenset({"set", "frozenset"})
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


class UnsortedSetIterationFeedingOutput(Rule):
    """Flag iteration over a ``set`` or ``frozenset`` whose order reaches a written file.

    A set's iteration order depends on the process hash seed, which changes
    on every hook run. When such an iteration feeds a ``Container.push``, a
    file write (``write_text``, ``open(..., "w")``, ``json.dump``) or a
    template ``render(source, target, ...)`` call, the written content
    differs between hooks even though nothing changed, and a charm that
    restarts its workload when a rendered file changes restarts it for
    nothing.

    The unordered source is recognised from its spelling (``{...}``,
    ``set(...)``, ``frozenset(...)``) and from type annotations: a call to a
    function annotated ``-> Set[...]``, and an attribute assigned from a
    ``Set``-annotated parameter (``event.certificates``, say), count as
    unordered. Annotations and the written-output calls are matched by their
    usual names — aliases (``from typing import Set as S``) and string-quoted
    annotations are not resolved.

    Passed over: iteration wrapped in ``sorted(...)`` anywhere in the chain;
    iteration over ordered sources such as lists, tuples, strings and dicts
    (``.keys()`` and ``.values()`` follow the dict's insertion order); writes
    to relation data; results that only reach logging, a membership check or
    ``len()``; a write that follows an equality check on the iterated value
    with an early return (``if keys == current: return`` — the write then
    happens only on change); vendored libraries under ``lib/charms/<other>/``;
    and a value whose iteration and write happen in different functions —
    only iteration and write in the same function, nested functions
    included, are matched.
    """

    category = "CORRECTNESS"
    number = 10
    name = "unsorted-set-iteration-feeding-output"
    description = "Set or frozenset iteration whose order reaches a file or container write"
    default_severity = models.Severity.WARNING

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
            "set depends on the process hash seed, which changes every hook run, "
            "so the output changes even when nothing else did"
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
    rebound to anything else is clean again. A name compared for equality
    with an early return behind it is let go too: the writes that follow
    run only on change, which is what the check was for.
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
    elif isinstance(statement, ast.If):
        for name in _change_guarded_names(statement, taints, unordered):
            taints.discard(name)


def _change_guarded_names(statement: ast.If, taints: set[str], unordered: _Unordered) -> set[str]:
    """Return the tainted names *statement*'s equality check puts beyond doubt.

    ``if keys == current: return`` makes the write that follows run only
    when the set's content actually changed, so its order cannot flap
    between hooks. charmlint cannot tell whether the other operand holds
    what the write would overwrite, so any comparison for equality whose
    branch leaves early is taken as that check, and the tainted names it
    compares are let go.
    """
    if not _ends_in_early_exit(statement.body):
        return set()
    guarded: set[str] = set()
    for node in ast.walk(statement.test):
        if not (isinstance(node, ast.Compare) and any(isinstance(op, ast.Eq) for op in node.ops)):
            continue
        operands = [node.left, *node.comparators]
        if not any(_taints(operand, taints, unordered) for operand in operands):
            continue
        for operand in operands:
            if isinstance(operand, ast.Name):
                guarded.add(operand.id)
            elif isinstance(operand, ast.Attribute):
                dotted = _ast.dotted_name(operand)
                if dotted is not None:
                    guarded.add(dotted)
    return guarded & taints


def _ends_in_early_exit(body: Sequence[ast.stmt]) -> bool:
    """Return whether the last statement of *body* leaves the function or loop early."""
    return isinstance(body[-1], ast.Return | ast.Raise | ast.Break | ast.Continue)


def _sink_lines(statement: ast.stmt, taints: set[str], unordered: _Unordered) -> list[int]:
    """Return the lines of the output writes in *statement* that a tainted value reaches."""
    return [
        expr.lineno
        for expr in _iter_exprs(statement)
        if isinstance(expr, ast.Call) and _is_sink(expr, taints, unordered)
    ]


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

    A set display or constructor, a call to a function the charm tree
    annotates as set-returning, or an attribute it builds as a set.
    """
    if isinstance(expr, ast.Set):
        return True
    if isinstance(expr, ast.Call):
        name = _call_name(expr)
        return name in unordered.calls or name in _SET_CONSTRUCTORS
    if isinstance(expr, ast.Attribute):
        return expr.attr in unordered.attributes
    return False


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
