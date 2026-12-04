"""Performance rules — avoidable runtime cost in a charm's Python source."""

import ast
import dataclasses
from collections.abc import Iterator, Sequence

from .. import _ast
from .. import _models as models
from ._base import Rule

# Method names that emit a log record on a standard-library logger.
_LOG_METHODS = frozenset({
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "critical",
    "fatal",
    "exception",
    "log",
})

# Receiver names that, by convention, hold a logger. Compared after
# lower-casing and stripping underscores, so ``LOGGER`` and ``_logger`` match.
_LOGGER_NAMES = frozenset({"logger", "log", "logging"})

_FOR_LOOPS = (ast.For, ast.AsyncFor)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

# The ``ops.Container`` methods that read Pebble state. Each asks Pebble
# afresh, so a second identical call in the same function is a second round
# trip, and it gets the same answer unless something changed in between.
_PLAN_READS = frozenset({"get_plan"})
_SERVICE_READS = frozenset({"get_services", "get_service"})
_CHECK_READS = frozenset({"get_checks", "get_check"})
_READS = _PLAN_READS | _SERVICE_READS | _CHECK_READS

# The plan only changes when a layer is added. Service and check status is
# live: a service can exit and a check can start failing with no call from
# the charm, so a second look after waiting is polling, not waste.
_LIVE_READS = _SERVICE_READS | _CHECK_READS

# Each read's signature on ``ops.Container``: how many arguments it takes
# (``None`` for any number of positional ones), and the keyword names it
# accepts. A call that doesn't fit is some other object's method of the
# same name.
_SIGNATURES: dict[str, tuple[int | None, frozenset[str]]] = {
    "get_plan": (0, frozenset()),
    "get_services": (None, frozenset()),
    "get_service": (1, frozenset({"service_name"})),
    "get_checks": (None, frozenset({"level"})),
    "get_check": (1, frozenset({"check_name"})),
}

# Container methods that change what a read would return, mapped to the
# reads they make stale. A read after one of these is re-reading what was
# just written, which is correct rather than wasteful, so a mutation ends
# the run of reads it sits in.
#
# ``add_layer`` changes the plan, and with it the services and checks the
# plan describes. ``replan`` and the start/stop family act on services the
# plan already has, so they leave ``get_plan`` alone. ``replan`` also
# starts and stops checks, as do ``start_checks`` and ``stop_checks``.
_INVALIDATES: dict[str, frozenset[str]] = {
    "add_layer": _READS,
    "replan": _LIVE_READS,
    "autostart": _SERVICE_READS,
    "start": _SERVICE_READS,
    "stop": _SERVICE_READS,
    "restart": _SERVICE_READS,
    "send_signal": _SERVICE_READS,
    "start_checks": _CHECK_READS,
    "stop_checks": _CHECK_READS,
}

# charmlint has no type inference, so a Pebble container is recognised by
# what the variable holding it is called, the same heuristic that
# ``_ast.receiver`` documents. ``get_service`` in particular is a common
# method name on unrelated API clients.
_CONTAINER_HINTS = ("container", "workload")

# Statement fields holding a nested statement list. Walked by the traversal
# rather than by the expression scan, so a call is attributed to the
# statement that actually contains it. Wider than ``_ast._BODY_FIELDS``
# because the expression scan has to skip every nested list, including the
# ``except`` handlers and ``match`` cases that ``_ast`` reaches separately.
_BODY_FIELDS = frozenset({"body", "orelse", "finalbody", "handlers", "cases"})

# What a read looked up: the method, and its arguments as the source spells
# them, such as ``("get_service", ("'app'",))``.
_Key = tuple[str, tuple[str, ...]]

# The chain of conditional branches a statement sits in: one
# ``(id of the if or match, arm number)`` pair per level.
_Branch = tuple[tuple[int, int], ...]


@dataclasses.dataclass(frozen=True)
class _Read:
    """One Pebble read: which container, what was asked, and where.

    ``names`` holds the receiver and every argument that is a name, so a
    later write to any of them can be matched against this read. ``branch``
    tells two calls that both run from two that are alternatives.
    """

    receiver: str
    key: _Key
    names: tuple[str, ...]
    branch: _Branch
    node: ast.Call

    def describe(self) -> str:
        """Spell the call the way the source did."""
        method, arguments = self.key
        return f"{self.receiver}.{method}({', '.join(arguments)})"

    def excludes(self, other: "_Read") -> bool:
        """Whether this read and *other* never both run in one pass.

        Two calls in different arms of the same ``if``, or in different
        cases of the same ``match``, are alternatives, so repeating a call
        across them costs nothing. Anything else (a ``try`` body and its
        handler, two separate ``if`` statements) is treated as reachable
        together.
        """
        return any(
            mine[0] == theirs[0] and mine[1] != theirs[1]
            for mine, theirs in zip(self.branch, other.branch, strict=False)
        )


@dataclasses.dataclass(frozen=True)
class _Stale:
    """Something after which an earlier read may no longer hold.

    ``invalidates`` names the read methods affected. ``names`` limits it
    to reads that mention one of those names (a mutating method on one
    container, a reassigned variable), and is ``None`` when it applies
    to every container.
    """

    names: tuple[str, ...] | None
    invalidates: frozenset[str]
    node: ast.stmt | ast.expr

    def applies_to(self, read: _Read) -> bool:
        """Whether *read* has to be made again after this."""
        if read.key[0] not in self.invalidates:
            return False
        if self.names is None:
            return True
        return any(
            spelling == name or spelling.startswith(f"{name}.")
            for name in self.names
            for spelling in read.names
        )


class LoggingInLoop(Rule):
    """Check for logging calls inside a loop over relations or units.

    Under Juju, ops sends each log record to the controller by running the
    ``juju-log`` hook tool, which is a subprocess. A loop that logs on every
    iteration therefore starts a process per iteration. That's cheap for a
    handful of items, but a loop over relations or units grows with the
    deployment, and a charm at the centre of a large one (an aggregator
    with hundreds of relations, say) can spend most of a hook in
    ``juju-log``.

    The rule looks at ``for`` loops whose iterable names a relation or
    units (``self.model.relations[...]``, ``relation.units``,
    ``self._peer_relations()``, ``relation_ids``, ...). Loops over other
    collections, ``while`` loops, and retry loops usually run a few times,
    so they aren't reported. It reports once per outermost such loop, at
    the first logging call in its body, and says how many calls there are.
    It recognises calls on a receiver named like a logger (``logger``,
    ``log``, ``logging``, ``self._logger``, ...) using the standard level
    methods; a call on an inline ``logging.getLogger(...)`` isn't
    recognised. Calls in a nested function, class or lambda defined in the
    loop are not counted, because they don't necessarily run once per
    iteration, and nor are calls in an ``except`` handler, since logging a
    failure for one relation is the unusual path. A comprehension isn't
    treated as a loop, so one over relations isn't reported on its own, and
    the ``else`` clause of a loop isn't examined.

    Move the logging out of the loop (log a summary afterwards), or limit it
    to the exceptional case.
    """

    category = "PERFORMANCE"
    number = 1
    name = "logging-in-loop"
    description = (
        "Logging inside a loop over relations or units runs juju-log at least once per iteration"
    )
    default_severity = models.Severity.INFO
    reference_url = "https://canonical.com/juju/docs/juju-cli/latest/reference/hook-command/list-of-hook-commands/juju-log/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            for loop in _outermost_relation_loops(module.tree):
                calls = _logging_calls(loop)
                if not calls:
                    continue
                count = len(calls)
                noun = "call" if count == 1 else "calls"
                diagnostics.append(
                    self.diagnostic(
                        f"{count} logging {noun} inside a loop over relations or units; each "
                        "one runs juju-log as a subprocess at least once per iteration",
                        path=module.path,
                        line=calls[0].lineno,
                        fix_hint="Log once before or after the loop, or only on the unusual path",
                    )
                )
        return diagnostics


class RepeatedPebbleState(Rule):
    """Detect the same Pebble state read made twice in one function.

    ``container.get_plan()``, ``get_services()``, ``get_service(name)``,
    ``get_checks()`` and ``get_check(name)`` each make a request to Pebble
    over the workload's Unix socket and wait for the reply; ops caches
    none of them. Making the same call twice in a function does the round
    trip twice, usually for the same answer. Storing the result in a local
    is faster and easier to read.

    A repeat is not reported when the second call may not be redundant:

    * Something between the two changes what is read: ``add_layer`` for
      the plan, that plus ``replan`` and the start/stop family for
      services, and ``replan`` and ``start_checks``/``stop_checks`` for
      checks.
    * The code sleeps between two reads of services or checks. Their
      status changes on its own, so that is polling.
    * The receiver or an argument is rebound between them, by any form of
      assignment.
    * A call between them might change the container where the rule can't
      see: one that is handed the container, or a method call on ``self``
      when the container is reached through ``self`` (``self._container``,
      or a local assigned from an expression on ``self``).
    * Only one of the two calls runs: they sit in alternative branches of
      the same ``if`` or ``match``, or the first is in a branch that ends
      with ``return``, ``raise``, ``continue`` or ``break``.

    The container is recognised by what it is called (a name containing
    ``container`` or ``workload``), so a repeat on a variable with another
    name is left alone. ``get_service`` is a common method name elsewhere,
    and with no type information the name is all there is to go on. The
    rule looks at one function at a time: the same read made in two
    helpers that one handler calls isn't reported, and nor is a single
    call inside a loop.
    """

    category = "PERFORMANCE"
    number = 2
    name = "repeated-pebble-state"
    description = "The same Pebble state read is made more than once in one function"
    default_severity = models.Severity.INFO
    reference_url = "https://canonical.com/juju/docs/ops/latest/reference/pebble/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            for function in module.functions():
                diagnostics.extend(self._check_function(function, module.path))
        return diagnostics

    def _check_function(
        self, function: ast.FunctionDef | ast.AsyncFunctionDef, path: str
    ) -> list[models.Diagnostic]:
        """Report each read in *function* that repeats one still standing."""
        diagnostics: list[models.Diagnostic] = []
        standing: list[_Read] = []
        for event in _events(function):
            if isinstance(event, _Stale):
                standing = [read for read in standing if not event.applies_to(read)]
                continue
            earlier = next(
                (
                    read
                    for read in standing
                    if (read.receiver, read.key) == (event.receiver, event.key)
                    and not read.excludes(event)
                ),
                None,
            )
            if earlier is not None:
                diagnostics.append(
                    self.diagnostic(
                        f"{event.describe()} is called again in '{function.name}' "
                        f"(first at line {earlier.node.lineno}); each call is a "
                        "round trip to Pebble",
                        path=path,
                        line=event.node.lineno,
                        fix_hint=(
                            "Store the result in a local variable and reuse it, or "
                            "re-read it only after changing the container"
                        ),
                    )
                )
            standing.append(event)
        return diagnostics


def _outermost_relation_loops(tree: ast.AST) -> list[ast.For | ast.AsyncFor]:
    """Return the loops over relations or units not nested in another such loop.

    A loop inside a function that is itself inside a loop counts as
    outermost: the function body does not necessarily run per iteration.
    """
    found: list[ast.For | ast.AsyncFor] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _FOR_LOOPS) and _iterates_relations(child.iter):
                found.append(child)
                # Loops nested inside a function defined in this loop start fresh.
                for inner in _nested_scopes(child):
                    visit(inner)
            else:
                visit(child)

    visit(tree)
    return found


def _iterates_relations(iterable: ast.expr) -> bool:
    """Whether *iterable* names relations or units, so grows with the deployment.

    A literal list or tuple is a fixed set of items, even when one of
    them is named after a relation (a list of reconcile steps, say). So
    are the charm's declared endpoints (``self.meta.relations``), read
    from its metadata, and an all-caps constant such as
    ``RELATION_NAMES``.
    """
    if isinstance(iterable, (ast.List, ast.Tuple, ast.Set)):
        return False
    if any(isinstance(node, ast.Attribute) and node.attr == "meta" for node in ast.walk(iterable)):
        return False
    for node in ast.walk(iterable):
        if isinstance(node, ast.Name):
            if node.id.isupper():
                continue
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        else:
            continue
        lowered = name.lower()
        if "relation" in lowered or lowered == "units" or lowered.endswith("_units"):
            return True
    return False


def _nested_scopes(loop: ast.For | ast.AsyncFor) -> list[ast.AST]:
    """Return the function, class and lambda nodes reachable from *loop*'s body."""
    scopes: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, _SCOPES):
            scopes.append(node)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in loop.body:
        visit(statement)
    return scopes


def _logging_calls(loop: ast.For | ast.AsyncFor) -> list[ast.Call]:
    """Return the logging calls that run on each iteration of *loop*."""
    calls: list[ast.Call] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            # A nested scope doesn't run per iteration, and an ``except``
            # handler is the unusual path, which is where logging belongs.
            if isinstance(child, (*_SCOPES, ast.ExceptHandler)):
                continue
            if isinstance(child, ast.Call) and _is_logging_call(child):
                calls.append(child)
            visit(child)

    # Only the body runs on every iteration: a ``for`` iterable is evaluated
    # once and an ``else`` clause runs at most once.
    for statement in loop.body:
        if not isinstance(statement, _SCOPES):
            visit(statement)
    return sorted(calls, key=lambda call: (call.lineno, call.col_offset))


def _is_logging_call(call: ast.Call) -> bool:
    if not isinstance(call.func, ast.Attribute) or call.func.attr not in _LOG_METHODS:
        return False
    name = _ast.receiver(call)
    return name is not None and name.replace("_", "").lower() in _LOGGER_NAMES


def _events(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[_Read | _Stale]:
    """Return every Pebble read in *function*, and all that makes one stale, in source order."""
    aliases = _self_aliases(function)
    found: list[_Read | _Stale] = []
    for statement, branch in _walk_body(function.body, ()):
        # A receiver that is reassigned may be a different container
        # afterwards, and a service name that is reassigned may name a
        # different service.
        found.extend(_Stale((name,), _READS, statement) for name in _rebinds(statement))
        for node in _expressions(statement):
            if not isinstance(node, ast.Call):
                continue
            if _is_sleep(node):
                found.append(_Stale(None, _LIVE_READS, node))
            hidden = _hidden_mutations(node)
            if "self" in hidden:
                hidden.update(aliases)
            if hidden:
                found.append(_Stale(tuple(sorted(hidden)), _READS, node))
            if not isinstance(node.func, ast.Attribute):
                continue
            receiver = _ast.dotted_name(node.func.value)
            if receiver is None or not _is_container(receiver):
                # An unreadable receiver (a call or a subscript in the chain)
                # gives nothing to compare two spellings by, and one that is
                # not named like a container is assumed not to be one.
                continue
            key = _read_key(node)
            if key is not None:
                found.append(
                    _Read(receiver, key, (receiver, *_argument_names(node)), branch, node)
                )
            elif node.func.attr in _INVALIDATES:
                found.append(_Stale((receiver,), _INVALIDATES[node.func.attr], node))
    found.sort(key=lambda event: (event.node.lineno, event.node.col_offset))
    return found


def _self_aliases(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Return the locals of *function* assigned from an expression on ``self``.

    ``container = self.unit.get_container("app")`` makes ``container`` the
    same object a method on ``self`` can reach, so such a method may change
    it out of sight just as it may change ``self._container``.
    """
    aliases: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            targets = [node.target]
        else:
            continue
        if node.value is None or not any(
            isinstance(part, ast.Name) and part.id == "self" for part in ast.walk(node.value)
        ):
            continue
        aliases.update(target.id for target in targets if isinstance(target, ast.Name))
    return aliases


def _walk_body(body: Sequence[ast.stmt], branch: _Branch) -> Iterator[tuple[ast.stmt, _Branch]]:
    """Yield each statement reachable in *body*, with its branch chain.

    Unlike :func:`_ast.walk_statements`, this stops at a nested function or
    class: those statements do not run in the enclosing function, and
    counting them there would report a call made once per call of the inner
    function as a repeat. Each nested definition is walked in its own right
    when the module's function list reaches it.
    """
    for statement in body:
        yield statement, branch
        if isinstance(statement, _SCOPES):
            continue
        if isinstance(statement, ast.If):
            # The arms of one ``if`` are alternatives; number them so a call
            # in each can be recognised as such.
            yield from _walk_body(statement.body, (*branch, (id(statement), 0)))
            yield from _walk_body(statement.orelse, (*branch, (id(statement), 1)))
            # When one arm leaves (a guard that returns, say), what follows
            # the ``if`` only runs with the other arm, so it is an
            # alternative to the arm that left.
            if _leaves(statement.body):
                branch = (*branch, (id(statement), 1))
            elif _leaves(statement.orelse):
                branch = (*branch, (id(statement), 0))
            continue
        if isinstance(statement, ast.Match):
            for index, case in enumerate(statement.cases):
                yield from _walk_body(case.body, (*branch, (id(statement), index)))
            continue
        for field in ("body", "orelse", "finalbody"):
            nested = getattr(statement, field, None)
            if isinstance(nested, list):
                yield from _walk_body(nested, branch)
        for handler in getattr(statement, "handlers", []):
            yield from _walk_body(handler.body, branch)


def _leaves(arm: Sequence[ast.stmt]) -> bool:
    """Whether *arm* ends by leaving the block it is in, rather than falling through."""
    return bool(arm) and _ast.is_terminal(arm[-1])


def _rebinds(statement: ast.stmt) -> set[str]:
    """Return the names *statement* assigns to.

    Every way of binding a name counts: ``=``, ``for`` targets,
    ``with ... as``, ``:=``, and tuple unpacking all store to it.
    """
    return {
        name
        for node in _expressions(statement)
        if isinstance(node, ast.Name | ast.Attribute) and isinstance(node.ctx, ast.Store)
        for name in (_ast.dotted_name(node),)
        if name is not None
    }


def _expressions(statement: ast.stmt) -> Iterator[ast.AST]:
    """Yield the expression nodes belonging to *statement* itself.

    Nested statement lists are skipped: they are reached by the traversal,
    so an ``if`` contributes its test here and its branches there.
    """
    for field, value in ast.iter_fields(statement):
        if field in _BODY_FIELDS:
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, ast.AST):
                yield from ast.walk(item)


def _is_sleep(call: ast.Call) -> bool:
    """Whether *call* is ``time.sleep(...)`` or anything else called ``sleep``."""
    function = call.func
    name = function.attr if isinstance(function, ast.Attribute) else _ast.dotted_name(function)
    return name == "sleep"


def _hidden_mutations(call: ast.Call) -> set[str]:
    """Return the names whose container *call* might change out of sight.

    The rule only looks inside one function, so a helper that pushes a
    layer is invisible: ``self._push_layer(container)`` between two
    ``container.get_plan()`` calls makes the second read necessary. With
    no way to look inside the helper, a call that is handed a container,
    or a method call on ``self`` (which can reach ``self._container``), is
    assumed to change it. That costs some true positives, which is the
    right trade for an informational rule.
    """
    names: set[str] = set()
    for name in _argument_names(call):
        if name == "self" or _is_container(name):
            names.add(name)
    if (
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "self"
    ):
        names.add("self")
    return names


def _argument_names(call: ast.Call) -> list[str]:
    """Return the dotted name of each argument of *call* that is one."""
    arguments = (*call.args, *(keyword.value for keyword in call.keywords))
    return [name for argument in arguments if (name := _ast.dotted_name(argument)) is not None]


def _is_container(receiver: str) -> bool:
    """Whether *receiver* names something that looks like a Pebble container."""
    trailing = receiver.rsplit(".", 1)[-1].lower()
    return any(hint in trailing for hint in _CONTAINER_HINTS)


def _read_key(call: ast.Call) -> _Key | None:
    """Return the read this call performs, or ``None`` if it is not a comparable one.

    A read with an argument that can't be compared yields ``None`` too, and
    so records no event. That is safe because a read never makes another
    read stale: only a mutation, a rebind, or an opaque call does.
    """
    method = call.func.attr if isinstance(call.func, ast.Attribute) else None
    if method not in _READS:
        return None
    count, keywords = _SIGNATURES[method]
    if any(keyword.arg not in keywords for keyword in call.keywords):
        return None
    if count is not None and len(call.args) + len(call.keywords) != count:
        return None
    spellings = [_spell(argument) for argument in call.args]
    spellings += [
        None if (value := _spell(keyword.value)) is None else f"{keyword.arg}={value}"
        for keyword in call.keywords
    ]
    if None in spellings:
        return None
    return (method, tuple(s for s in spellings if s is not None))


def _spell(argument: ast.expr) -> str | None:
    """Spell an argument the way the source did, or ``None`` if it can't be compared.

    A string literal is kept quoted and a name is not, so
    ``get_service(SERVICE)`` and ``get_service('SERVICE')`` stay distinct.
    Charms overwhelmingly name the service with a module constant or an
    enum member rather than a literal, so a rule that only understood
    literals would miss nearly every real case. Anything else, such as an
    f-string, a subscript, or a call, is not comparable.
    """
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return repr(argument.value)
    return _ast.dotted_name(argument)
