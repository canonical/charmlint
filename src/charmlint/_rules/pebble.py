"""Pebble rules — layer definitions built in the charm's Python source."""

import ast
import dataclasses
from collections.abc import Iterator

from .. import _ast, _yaml
from .. import _models as models
from ._base import Rule

# Keys that only a Pebble service dict carries. A layer's services are
# often built a step at a time — the service dict assigned to a local
# and then dropped into ``{"services": {name: <local>}}`` — so a service
# is also recognised on its own, away from the layer that will hold it.
#
# ``command`` also matches the inner dict of an exec check, which is
# deliberate: a check's ``environment`` is the same ``map[string]string``
# as a service's, so the same coercion trap applies to it.
_SERVICE_MARKERS = frozenset({"override", "command"})

# The consequence every PEBBLE-005 message ends with, whatever the value.
_PLAN_MISMATCH = (
    "the layer will not match the plan Pebble returns, so comparing them always differs"
)


def _environment_dicts(module: models.Module) -> list[ast.Dict]:
    """Return every ``environment`` dict literal of a Pebble service or check.

    Layers are ordinary dict literals in charm source — passed to
    ``ops.pebble.Layer(...)``, to ``container.add_layer(...)``, or
    returned from a ``_pebble_layer`` property — so match on the shape
    rather than on the call that consumes it: a service nested under a
    ``services`` mapping, or a dict that carries a Pebble service key
    alongside its ``environment``. Anything built dynamically (an
    environment assembled from variables, or read from YAML) has no dict
    literal to walk and is silently skipped.
    """
    found: list[ast.Dict] = []
    seen: set[int] = set()

    def add(service: ast.expr | None) -> None:
        if not isinstance(service, ast.Dict):
            return
        environment = _ast.dict_get(service, "environment")
        if isinstance(environment, ast.Dict) and id(environment) not in seen:
            seen.add(id(environment))
            found.append(environment)

    for node in module.walk(ast.Dict):
        services = _ast.dict_get(node, "services")
        if isinstance(services, ast.Dict):
            for service in services.values:
                add(service)
        if _SERVICE_MARKERS.intersection(_ast.dict_keys(node)):
            add(node)
    return found


class PebbleEnvNonString(Rule):
    """Detect non-string literals in a Pebble layer's service ``environment``.

    Pebble accepts non-string values (``None`` becomes ``""``, ``True`` becomes
    ``"true"``), but ``ops.pebble.Layer`` keeps the Python value, so the layer
    never equals the plan Pebble returns and a charm that compares them
    replans on every hook. ``None`` is a warning rather than info: the
    variable ends up set but empty rather than absent, so a workload that
    checks whether it is set, or falls back to a default when it isn't,
    behaves differently from what the charm meant.

    Only constant values are flagged. A value built by ``str(...)``, an
    f-string, or any other expression is left alone: the rule can't tell
    what it evaluates to, and the common cases are already strings.
    """

    category = "PEBBLE"
    number = 5
    name = "pebble-env-non-string"
    description = "Pebble layer environment value is not a string"
    default_severity = models.Severity.INFO
    reference_url = "https://ubuntu.com/docs/pebble/reference/layer-specification/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            for environment in _environment_dicts(module):
                diagnostics.extend(self._check_environment(environment, module.path))
        return diagnostics

    def _check_environment(self, environment: ast.Dict, path: str) -> list[models.Diagnostic]:
        """Report every non-string constant value in one ``environment`` dict."""
        diagnostics: list[models.Diagnostic] = []
        for key, value in zip(environment.keys, environment.values, strict=True):
            if not isinstance(value, ast.Constant) or isinstance(value.value, str):
                continue
            name = _ast.dict_key(key)
            described = f"'{name}'" if name is not None else "an environment variable"
            severity: models.Severity | None = None
            if value.value is None:
                message = (
                    f"Pebble layer environment value for {described} is None "
                    f"— Pebble turns it into '', so the variable is set but empty "
                    f"rather than absent, and {_PLAN_MISMATCH}"
                )
                severity = models.Severity.WARNING
                fix_hint = (
                    "Omit the variable if it should be unset, "
                    "or use '' if the workload should see it set and empty"
                )
            elif isinstance(value.value, bool):
                # bool is a subclass of int, so it has to be tested first.
                literal = str(value.value)
                message = (
                    f"Pebble layer environment value for {described} is a bool "
                    f"— Pebble turns it into '{literal.lower()}', though some workloads "
                    f"expect '{int(value.value)}', and {_PLAN_MISMATCH}"
                )
                fix_hint = (
                    f"Write the value the workload expects, "
                    f"e.g. '{literal.lower()}' or '{int(value.value)}'"
                )
            else:
                message = (
                    f"Pebble layer environment value for {described} is not a string "
                    f"— Pebble converts it, but {_PLAN_MISMATCH}"
                )
                fix_hint = f"Use a string literal, e.g. '{value.value}'"
            diagnostics.append(
                self.diagnostic(
                    message,
                    severity=severity,
                    path=path,
                    line=value.lineno,
                    fix_hint=fix_hint,
                )
            )
        return diagnostics


class PebbleCheckLevelAlive(Rule):
    """Detect a Pebble check with ``level: alive`` in a layer built in charm source.

    Juju points the sidecar container's Kubernetes liveness probe at
    Pebble's ``/v1/health?level=alive``, so once an ``alive`` check is down
    Kubernetes restarts the whole container, rather than Pebble or the
    charm restarting the service. A workload that is slow to start, or
    briefly unhealthy during an upgrade, ends up in a restart loop. Use a
    check with no ``level`` and ``on-check-failure`` on the service instead.

    A check is recognised by its shape: a dict literal, or a call such as
    ``CheckDict(...)`` or ``dict(...)`` with keyword arguments, that has a
    ``level`` of ``"alive"`` (or ``ops.pebble.CheckLevel.ALIVE``) alongside
    an ``http``, ``tcp`` or ``exec`` key, or a check under ``checks`` in a
    layer written as a YAML string passed to ``ops.pebble.Layer`` or
    ``add_layer``. A level computed at runtime is left alone, as is a
    layer read from a YAML file. A fast-starting
    workload whose author really does want Kubernetes to restart the
    container can suppress the rule on that line.
    """

    category = "PEBBLE"
    number = 6
    name = "pebble-check-level-alive"
    description = "Pebble check uses level 'alive', which drives the Kubernetes liveness probe"
    default_severity = models.Severity.INFO
    reference_url = "https://canonical.com/juju/docs/ops/latest/howto/manage-containers/manage-pebble-health-checks/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            imports = _ast.Imports.of(module)
            lines = [level.lineno for level in _check_levels(module) if _is_alive(level, imports)]
            lines.extend(_yaml_alive_lines(module, imports))
            for line in sorted(lines):
                diagnostics.append(
                    self.diagnostic(
                        "Pebble check has level 'alive', so Kubernetes restarts the "
                        "whole container when the check is down",
                        path=module.path,
                        line=line,
                        fix_hint=(
                            "Drop the level and set `on-check-failure` on the service, "
                            "so Pebble restarts the service instead"
                        ),
                    )
                )
        return diagnostics


class MissingPebbleChecks(Rule):
    """Detect a Pebble layer whose services have no health checks.

    Pebble only knows that a service's process is running. A health check
    tells it, and through it Juju and the charm, whether the workload is
    actually serving, so a Kubernetes charm that defines services should
    define a check for them too.

    The rule looks at layers the charm writes out in its own source, as a
    dict literal, as ``LayerDict(...)`` keyword arguments, or as a YAML
    string, and reports once per charm, on the first layer with services.
    It stays quiet wherever the charm might have checks that charmlint
    cannot see:

    * No layer with services is written out in the charm's source: the
      plan comes from the rock, or from a library installed as a
      dependency.
    * Any layer in the charm's source has a ``checks`` section, even one
      whose contents are computed.
    * The charm calls ``get_check``, ``get_checks``, ``start_checks`` or
      ``stop_checks`` on a container, observes
      ``<container>_pebble_check_failed``, or passes a keyword argument
      naming Pebble or readiness checks to a helper.
    """

    category = "PEBBLE"
    number = 7
    name = "missing-pebble-checks"
    description = "Pebble layer defines services but no health checks"
    default_severity = models.Severity.INFO
    reference_url = "https://ubuntu.com/docs/pebble/reference/health-checks/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        if not context.metadata.get("containers"):
            return []
        layers = _sites(context, _SERVICES)
        if not layers:
            return []
        if _mentions_checks(context) or _watches_checks(context):
            return []
        if _observes_check_failed(context):
            return []
        layer = layers[0]
        return [
            self.diagnostic(
                "Pebble layer defines services but no `checks:` — Juju has nothing to "
                "report the workload's health from, so a container whose process is "
                "running but not serving looks healthy",
                path=layer.path,
                line=layer.line,
                fix_hint=(
                    "Add a `checks:` section to the layer, with an `http`, `tcp` or "
                    "`exec` check per service"
                ),
            )
        ]


class UnhandledPebbleCheckFailure(Rule):
    """Detect Pebble checks that nothing responds to when they fail.

    A check that fails does nothing by itself. Either the charm observes
    ``<container>_pebble_check_failed`` and reports or repairs the
    problem, or a service names the check under ``on-check-failure`` so
    that Pebble restarts it. With neither, the unit's status goes on
    saying the workload is fine. A check with a ``level`` also feeds the
    container's Kubernetes probes, which the charm does not hear about
    either.

    The rule looks at checks the charm writes out in its own source and
    reports once per charm, on the first of them. It stays quiet when:

    * The charm observes ``<container>_pebble_check_failed``, or might do
      so somewhere charmlint cannot see: an observe call that could not
      be read statically, or a charm class built on a framework base
      rather than directly on ``ops.CharmBase``.
    * Any service in the charm's source sets ``on-check-failure``.
    * The charm calls ``get_check``, ``get_checks``, ``start_checks`` or
      ``stop_checks`` on a container, or passes a keyword argument naming
      Pebble or readiness checks to a helper, such as
      ``block_if_pebble_checks_failing``.
    """

    category = "PEBBLE"
    number = 8
    name = "unhandled-pebble-check-failure"
    description = "Pebble check is defined but its failure is never handled"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/reference/ops/#ops.PebbleCheckFailedEvent"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        if not context.metadata.get("containers"):
            return []
        checks = _sites(context, _CHECKS)
        if not checks:
            return []
        if _observes_check_failed(context) or _may_observe_unseen(context):
            return []
        if _sets_on_check_failure(context) or _watches_checks(context):
            return []
        check = checks[0]
        return [
            self.diagnostic(
                "Pebble check is defined but the charm never observes "
                "`<container>_pebble_check_failed` and no service sets "
                "`on-check-failure` — when the check fails the charm is not told and "
                "Pebble restarts nothing, so the unit's status goes on saying the "
                "workload is fine",
                path=check.path,
                line=check.line,
                fix_hint=(
                    "Observe `self.on['<container>'].pebble_check_failed` and set a "
                    "status there, or give the service an `on-check-failure` entry so "
                    "Pebble restarts it"
                ),
            )
        ]


# Keys only a Pebble check carries: the three kinds of check.
_CHECK_MARKERS = frozenset({"http", "tcp", "exec"})


def _check_levels(module: models.Module) -> list[ast.expr]:
    """Return the ``level`` of every dict literal or keyword call shaped like a Pebble check.

    As with services, a check is often built a step at a time, with the
    kind added later or arriving through ``**``, so a dict nested under a
    ``checks`` mapping counts as a check even without ``http``, ``tcp`` or
    ``exec``. So does a dict on its own that carries one of those, or that
    has both ``override`` and ``level``, which only a check does.
    """
    levels: list[ast.expr] = []
    seen: set[int] = set()

    def add(check: ast.expr) -> None:
        if not isinstance(check, ast.Dict) or id(check) in seen:
            return
        seen.add(id(check))
        level = _ast.dict_get(check, "level")
        if level is not None:
            levels.append(level)

    for node in module.walk(ast.Dict, ast.Call):
        if isinstance(node, ast.Dict):
            checks = _ast.dict_get(node, "checks")
            if isinstance(checks, ast.Dict):
                for check in checks.values:
                    add(check)
            keys = _ast.dict_keys(node)
            if _CHECK_MARKERS & keys or {"override", "level"} <= keys:
                add(node)
            continue
        keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
        if _CHECK_MARKERS & keywords.keys() and "level" in keywords:
            levels.append(keywords["level"])
    return levels


def _yaml_alive_lines(module: models.Module, imports: _ast.Imports) -> list[int]:
    """Return the source line of each ``level: alive`` in a layer written as a YAML string.

    The string is the first argument to ``ops.pebble.Layer(...)``, or the
    second to ``<anything>.add_layer(label, ...)``, either positional or as
    the ``raw``/``layer`` keyword. A line in the string is offset from the
    line the string starts on, so a ``# noqa`` on the ``level`` line works.
    """
    lines: list[int] = []
    for call in module.walk(ast.Call):
        if _ast.call_target(call, imports) == "ops.pebble.Layer":
            raw = call.args[0] if call.args else _ast.keyword(call, "raw")
        elif isinstance(call.func, ast.Attribute) and call.func.attr == "add_layer":
            raw = call.args[1] if len(call.args) > 1 else _ast.keyword(call, "layer")
        else:
            continue
        if not isinstance(raw, ast.Constant) or not isinstance(raw.value, str):
            continue
        layer = _yaml.loads(raw.value, module.path)
        if layer is None:
            continue
        for _, check in layer.get("checks").items():
            level = check.get("level")
            if level.value == "alive" and level.line is not None:
                lines.append(raw.lineno + level.line - 1)
    return lines


def _is_alive(level: ast.expr, imports: _ast.Imports) -> bool:
    """Whether *level* is the ``alive`` check level, as a string or the enum."""
    if isinstance(level, ast.Constant):
        return level.value == "alive"
    # ``CheckLevel("alive")`` is the enum built from its value.
    if isinstance(level, ast.Call) and _ast.call_target(level, imports) == "ops.pebble.CheckLevel":
        arg = level.args[0] if level.args else _ast.keyword(level, "value")
        return isinstance(arg, ast.Constant) and arg.value == "alive"
    # ``CheckLevel.ALIVE.value`` is the same thing spelled the long way.
    if isinstance(level, ast.Attribute) and level.attr == "value":
        level = level.value
    return imports.resolve(level) == "ops.pebble.CheckLevel.ALIVE"


# A Pebble layer is a mapping with ``services`` in it, and a charm writes
# one two ways: as a dict literal (``{"services": ...}``, passed to
# ``ops.pebble.Layer`` or ``container.add_layer``) or as keyword
# arguments (``ops.pebble.LayerDict(services=..., checks=...)``). The
# same two spellings carry ``checks``, so both sections are read the same
# way, from the mapping keys and from the call keywords.
_SERVICES = "services"
_CHECKS = "checks"

# Keys that mark a mapping as a Pebble layer. A mapping is only taken for
# a layer on the strength of a marker *other than* the section being read:
# ``services`` on its own is what a Kubernetes Service spec has too, and
# ``checks`` is far too common a word to mean Pebble's by itself.
_LAYER_MARKERS = frozenset({_SERVICES, _CHECKS, "summary", "description"})

# Keys that only a Pebble service carries, for a layer that has nothing but
# ``services`` in it. A Kubernetes port spec (``port``, ``targetPort``)
# has none of them.
_SERVICE_ONLY_KEYS = frozenset({
    "override",
    "command",
    "startup",
    "after",
    "before",
    "requires",
    "environment",
})

# Keys that only a Pebble check carries. They identify checks written
# away from the layer that will hold them — added to a container on their
# own, or built up in a local before the layer is assembled.
_CHECK_ONLY_KEYS = frozenset({
    "override",
    "level",
    "period",
    "timeout",
    "threshold",
    "http",
    "tcp",
    "exec",
})

# The typed-dict constructor whose keywords are a layer.
_LAYER_DICT = "ops.pebble.LayerDict"

# The Container methods that only make sense on a workload with checks.
# A charm that reads or drives its checks at runtime plainly has them,
# wherever they were defined.
_CHECK_METHODS = frozenset({"get_check", "get_checks", "start_checks", "stop_checks"})

# A keyword argument whose name mentions Pebble or readiness checks hands
# them to a helper that defines or watches them on the charm's behalf.
# Matched as substrings, so that cosl's ``block_if_pebble_checks_failing``
# and coordinated-workers' ``readiness_check_endpoint`` both count.
_CHECK_KEYWORDS = ("pebble_check", "readiness_check")

# The event ops emits when a Pebble check crosses its failure threshold,
# spelled ``<container>_pebble_check_failed``.
_CHECK_FAILED_SUFFIX = "_pebble_check_failed"

# The layer key that hands the failure to Pebble instead: a service that
# names a check under ``on-check-failure`` is restarted by Pebble when
# the check fails, which is a real response to the failure.
_ON_CHECK_FAILURE = "on-check-failure"

# Stands in for an interpolated expression when reading an f-string layer
# as YAML. It can collide with a real scalar, which is harmless only while
# nothing here reads values out of a YAML layer: the rules look at its
# shape, never its scalars, and that has to stay true. An interpolation
# inside a key can still break the parse, which loses that layer.
_PLACEHOLDER = "placeholder"


@dataclasses.dataclass(frozen=True)
class _Site:
    """Where a layer or a check was found, for the diagnostic to point at."""

    path: str
    line: int


def _sites(context: models.CharmContext, section: str) -> list[_Site]:
    """Return every place the charm spells out a layer *section* this module can read.

    Only a mapping written out in the source counts. A layer whose
    services come from somewhere else is a layer whose checks could come
    from there too, and checks that can't be read can't be reported on.
    """
    return [
        site
        for site, value in _sections(context, section)
        if value is None or isinstance(value, ast.Dict)
    ]


def _sections(
    context: models.CharmContext, section: str
) -> Iterator[tuple[_Site, ast.expr | None]]:
    """Yield every place the charm's own source fills in a layer *section*.

    Layers reach Pebble as a dict literal, as keyword arguments to the
    ``LayerDict`` constructor, or as a YAML document in a string, so all
    three spellings are read. One assembled dynamically has no literal to
    inspect and is invisible here, which is a false negative rather than
    a false positive.

    The value is the expression the section was given, or ``None`` where
    it came from a YAML document and there is no expression to hand back.
    """
    for module in context.charm_sources():
        imports = _ast.Imports.of(module)
        for node in module.walk(ast.Dict):
            value = _ast.dict_get(node, section)
            if _is_populated(value) and _is_section(section, _ast.dict_keys(node), value, imports):
                yield _Site(module.path, node.lineno), value
        for call in module.walk(ast.Call):
            value = _ast.keyword(call, section)
            keys = {kw.arg for kw in call.keywords if kw.arg}
            if _is_populated(value) and (
                _ast.call_target(call, imports) == _LAYER_DICT
                or _is_section(section, keys, value, imports)
            ):
                yield _Site(module.path, call.lineno), value
        for node in module.walk(ast.Constant, ast.JoinedStr):
            layer = _yaml_layer(node, section, module.path)
            entry = layer.get(section) if layer else None
            if entry and isinstance(entry.value, dict) and entry.value:
                yield _Site(module.path, node.lineno + (entry.line or 1) - 1), None


def _is_populated(node: ast.expr | None) -> bool:
    """Whether a layer section holds anything.

    An empty dict literal and an explicit ``None`` are sections the charm
    declared and left empty. Anything else — a populated literal, a
    method call, a name bound elsewhere — is a section with content this
    module cannot see all of, which is not the same as an empty one.
    """
    if node is None:
        return False
    if isinstance(node, ast.Dict):
        return bool(node.keys)
    return not (isinstance(node, ast.Constant) and node.value is None)


def _is_section(
    section: str, keys: set[str], value: ast.expr | None, imports: _ast.Imports
) -> bool:
    """Whether *value*, found under *section* beside *keys*, is a layer's section.

    Where no other key marks the surrounding mapping as a layer, the
    entries have to give it away: each is a check or a service only if it
    carries one of that thing's own keys, or is built by its typed-dict
    constructor.
    """
    if _LAYER_MARKERS.intersection(keys - {section}):
        return True
    if not isinstance(value, ast.Dict):
        return False
    markers, constructor = (
        (_CHECK_ONLY_KEYS, "ops.pebble.CheckDict")
        if section == _CHECKS
        else (_SERVICE_ONLY_KEYS, "ops.pebble.ServiceDict")
    )
    return any(
        (isinstance(entry, ast.Dict) and markers.intersection(_ast.dict_keys(entry)))
        or (isinstance(entry, ast.Call) and _ast.call_target(entry, imports) == constructor)
        for entry in value.values
    )


def _yaml_layer(node: ast.Constant | ast.JoinedStr, section: str, path: str) -> models.Yaml | None:
    """Return a string literal parsed as a layer document, else ``None``.

    Only a string that names *section* is worth handing to the parser, and
    one that does not parse (a fragment, or a template whose placeholders
    broke the indentation) is not a layer that can be read. Line numbers
    in the result count from the start of the string, not of *path*.
    """
    text = _string_text(node)
    if text is None or f"{section}:" not in text:
        return None
    return _yaml.loads(text, path)


def _string_text(node: ast.Constant | ast.JoinedStr) -> str | None:
    """Return the source text of a string literal, f-strings included.

    Each interpolated expression becomes a placeholder scalar, so a layer
    built as an f-string still reads as the YAML document it will be at
    runtime. Anything that is not a string literal returns ``None``.
    """
    if not isinstance(node, ast.JoinedStr):
        return node.value if isinstance(node.value, str) else None
    parts: list[str] = []
    for value in node.values:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            parts.append(value.value)
        else:
            parts.append(_PLACEHOLDER)
    return "".join(parts)


def _mentions_checks(context: models.CharmContext) -> bool:
    """Whether anything in the charm's source fills in a layer's checks.

    Looser than :func:`_sites`: a ``checks`` section handed a
    method call or a name bound elsewhere counts here, because the charm
    plainly has checks even though this module cannot read them.
    """
    return any(True for _ in _sections(context, _CHECKS))


def _watches_checks(context: models.CharmContext) -> bool:
    """Whether the charm does anything with its Pebble checks at runtime.

    Two shapes count. The charm may drive the checks itself, through the
    ``Container`` methods that only exist for them. Or it may hand them
    to a helper that defines or watches them on its charm's behalf, which
    a keyword argument naming the checks gives away.

    Either way the charm has checks, and something is looking at them.
    """
    for module in context.charm_sources():
        for call in module.walk(ast.Call):
            if (
                isinstance(call.func, ast.Attribute)
                and call.func.attr in _CHECK_METHODS
                and _may_be_container(call)
            ):
                return True
            if any(kw.arg and hint in kw.arg for kw in call.keywords for hint in _CHECK_KEYWORDS):
                return True
    return False


def _may_be_container(call: ast.Call) -> bool:
    """Whether *call*'s receiver could be an ``ops.Container``.

    With no type information the receiver's name is all there is to go
    on. One that can't be read (``self.unit.get_container("web")``) may
    well be a container, and only suppresses a finding, so it counts.
    """
    name = _ast.receiver(call)
    if name is None:
        return True
    return any(hint in name.lower() for hint in ("container", "workload"))


def _observes_check_failed(context: models.CharmContext) -> bool:
    """Whether the charm observes ``<container>_pebble_check_failed``."""
    for module in context.charm_sources():
        for observer in _ast.observers(module):
            if observer.event is not None and observer.event.endswith(_CHECK_FAILED_SUFFIX):
                return True
    return False


def _may_observe_unseen(context: models.CharmContext) -> bool:
    """Whether the charm could observe an event somewhere this module can't read.

    A rule that reasons about an event *not* being observed has to treat
    an observe call it could not decode as possibly being that event, and
    a charm class built on a framework base as inheriting an observer for
    it, or it reports on charms it merely failed to understand.
    """
    for module in context.charm_sources():
        if _ast.has_opaque_observe(module) or _ast.charm_classes(module).framework:
            return True
        if any(not observer.resolved for observer in _ast.observers(module)):
            return True
    return False


def _sets_on_check_failure(context: models.CharmContext) -> bool:
    """Whether a service hands its check failures to Pebble to act on.

    Unlike ``services`` and ``checks``, this one has no keyword spelling:
    the hyphen in ``on-check-failure`` is not a Python identifier, so a
    service written as keyword arguments still spells it as a mapping key.
    """
    for module in context.charm_sources():
        for node in module.walk(ast.Dict):
            if _is_populated(_ast.dict_get(node, _ON_CHECK_FAILURE)):
                return True
        for node in module.walk(ast.Constant, ast.JoinedStr):
            layer = _yaml_layer(node, _ON_CHECK_FAILURE, module.path)
            if layer and any(
                service.get(_ON_CHECK_FAILURE).value for _, service in layer.get(_SERVICES).items()
            ):
                return True
    return False
