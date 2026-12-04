"""Features rules — capabilities a charm is expected to have.

Some of these rules are about what the charm tells Juju it needs, and
some about what its Python does at runtime; what they have in common is
a capability an operator expects to be there and has no way to add from
outside the charm.
"""

import ast
import dataclasses

from .. import _ast
from .. import _models as models
from ._base import Rule

_UPGRADE_CHARM = "upgrade_charm"


class NoUpgradeCharmObserver(Rule):
    """Flag a charm that sets up on ``install`` and never handles ``upgrade-charm``.

    Juju emits ``install`` once in a unit's life, and not again when the
    charm is refreshed. A charm that installs packages, writes a systemd
    unit, or lays out directories in its ``install`` handler, and nowhere
    else, keeps doing that the way the revision that was first deployed
    did it: a later revision that adds a package or changes the layout
    never applies the change to units that already exist.

    ``upgrade-charm`` is the event for redoing that work, but it is not
    the only way to get it redone, and the rule stays quiet when the charm
    has one of the others or has nothing to redo:

    * The ``install`` handler also observes ``config-changed``, ``start``
      or a ``pebble-ready`` event. Juju emits those after ``upgrade-charm``,
      so the handler runs again on a refresh anyway.
    * The ``install`` handler only sets a status.
    * The charm declares ``containers``. Its unit is a new pod after a
      refresh, with nothing of the previous revision's on disk, and its
      workload is set up on ``pebble-ready``.
    * The charm does not observe ``install`` at all.

    It also stays quiet in the places FEATURES-007 does, where the charm
    might be handling the event somewhere charmlint cannot see: the
    charm's own source names ``upgrade-charm`` anywhere, an observe call
    could not be read, the charm class is built on a framework base class
    or a mixin, or the charm reconciles in ``__init__`` or hands a callback
    to a collaborator. Only the charm's own code counts: a vendored library
    that observes ``upgrade-charm`` refreshes its own concern, not the
    charm's workload.

    Informational, because the gap only bites once a revision changes what
    ``install`` does, and a handler for another event may already repeat
    the work by calling the same code. A charm in that position should
    suppress the rule where it observes ``install``.
    """

    category = "FEATURES"
    number = 1
    name = "no-upgrade-charm-observer"
    description = "Charm sets up on install but never handles upgrade-charm"
    default_severity = models.Severity.INFO
    reference_url = "https://canonical.com/juju/docs/juju-cli/latest/reference/hook/#upgrade-charm"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        if context.metadata.get("containers"):
            return []
        charm_classes = 0
        installs: list[tuple[models.Module, _ast.Observer]] = []
        rerun: set[tuple[str, str]] = set()
        for module in context.charm_sources():
            if _mentions_event(module, _UPGRADE_CHARM) or _has_opaque_observe(module):
                return []
            classes = _classes(module)
            if classes.framework or classes.holistic:
                return []
            charm_classes += classes.plain
            for observer in _ast.observers(module):
                if observer.event is None or observer.event == _UPGRADE_CHARM:
                    return []
                if observer.event == "install":
                    installs.append((module, observer))
                elif _follows_upgrade_charm(observer.event) and observer.handler:
                    rerun.add((module.path, observer.handler))
        stale = [
            (module, observer)
            for module, observer in installs
            # A handler that isn't one of the charm's own methods can't be
            # followed, so say nothing about it.
            if observer.handler is not None
            and (module.path, observer.handler) not in rerun
            and not _only_sets_status(module, observer.handler)
        ]
        if not charm_classes or not stale:
            return []
        module, observer = stale[0]
        return [
            self.diagnostic(
                "Charm sets up the unit on 'install' but never handles 'upgrade-charm', "
                "so a refreshed unit keeps the set-up of the revision it was deployed with",
                path=module.path,
                line=observer.call.lineno,
                fix_hint=(
                    "Observe `self.on.upgrade_charm` with a handler that redoes the set-up, "
                    "or move the set-up into a handler that also observes `config_changed`, "
                    "which Juju emits after both `install` and `upgrade-charm`"
                ),
            )
        ]


# `assumes` entries nest: a group is a single-key mapping whose value is
# the list of nested entries. Both quantifiers are valid at any depth.
_GROUP_KEYS = ("any-of", "all-of")


def _is_juju_entry(entry: models.Yaml) -> bool:
    """Report whether *entry* is a `juju` feature expression.

    Both structures mean the same thing to Juju: the flat string form
    (``juju >= 3.6``) and the mapping form (``{juju: ">= 3.6"}``). In
    either form, a bare ``juju`` with nothing after it is not a version
    constraint, so it does not count.
    """
    value = entry.value
    if isinstance(value, str):
        head, _, rest = value.strip().partition(" ")
        return head.lower() == "juju" and bool(rest.strip())
    if isinstance(value, dict):
        return any(
            isinstance(key, str)
            and key.strip().lower() == "juju"
            and isinstance(val, str)
            and bool(val.strip())
            for key, val in value.items()
        )
    return False


def _has_juju_constraint(assumes: models.Yaml) -> bool:
    """Report whether *assumes* declares a Juju version anywhere inside it.

    A charm may put the constraint inside an ``any-of`` / ``all-of``
    group rather than at the top level. Either way the charm has thought
    about the version, which is all this rule asks for.
    """
    for entry in assumes.elements or ():
        if _is_juju_entry(entry):
            return True
        for key in _GROUP_KEYS:
            if key in entry and _has_juju_constraint(entry.get(key)):
                return True
    return False


class NoAssumesJujuVersion(Rule):
    """Check that the charm declares the oldest Juju it supports.

    ``assumes`` is how a charm tells a controller what it needs. With a
    ``juju >= x.y`` entry, a controller too old to run the charm
    refuses the deploy and says so; without one, the charm deploys and
    then fails at whichever hook first reaches the feature it assumed,
    which is a much longer walk back to the cause.

    The constraint counts wherever it appears — nested inside an
    ``any-of`` or ``all-of`` group as readily as at the top level — and
    in either spelling Juju accepts, the flat ``juju >= 3.6`` and the
    mapping ``{juju: ">= 3.6"}``. A bare ``juju`` with no version after
    it constrains nothing and does not count.

    Only charms whose metadata lives in ``charmcraft.yaml`` are
    checked: one still declaring ``name`` in ``metadata.yaml`` predates
    the unified file, and may predate ``assumes`` (Juju 2.9.23)
    altogether. Bundles are skipped, having no ``assumes`` to declare.
    """

    category = "FEATURES"
    number = 4
    name = "no-assumes-juju-version"
    description = "No `assumes:` entry declaring a minimum Juju version"
    default_severity = models.Severity.INFO
    reference_url = "https://canonical.com/juju/docs/charmcraft/stable/reference/files/charmcraft-yaml-file/#charmcraft-yaml-key-assumes"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        # A bundle has no `assumes`; the key is charm metadata only.
        if context.metadata.get("type").value == "bundle":
            return []
        name = context.metadata.get("name")
        # Only charms that keep their metadata in charmcraft.yaml. A charm
        # still declaring `name` in metadata.yaml predates the unified
        # file, and possibly predates `assumes` (Juju 2.9.23) as well.
        if not name.present or name.source != "charmcraft.yaml":
            return []
        assumes = context.metadata.get("assumes")
        if _has_juju_constraint(assumes):
            return []
        return [
            self.diagnostic(
                "No `assumes:` entry declaring a minimum Juju version — Juju cannot "
                "refuse to deploy the charm onto a controller too old for it",
                # An `assumes` block that exists but says nothing about the
                # Juju version is worth pointing at; an absent one has no
                # line to anchor to.
                path=assumes.source if assumes.present else context.metadata.source,
                line=assumes.line,
                fix_hint=(
                    "Add `assumes: [juju >= 3.6]`, naming the oldest Juju the charm supports"
                ),
            )
        ]


# The two ways a charm reports a workload version, one per framework:
# ``ops.Unit.set_workload_version`` and, for a reactive charm built on
# charmhelpers, ``hookenv.application_version_set``. They set the same Juju
# field, so either satisfies this rule — a reactive charm that already
# reports its version is not missing anything, and flagging it because it
# reports it through the other framework's API would be a false positive.
#
# Both are matched on the called name alone rather than on the receiver.
# ``set_workload_version`` is reached as ``self.unit.…``, as
# ``self.model.unit.…`` and through a local the charm bound earlier
# (``unit = self.unit``); ``application_version_set`` is reached as
# ``hookenv.…`` and, imported directly, as a bare name. This is the same
# reasoning ``_ast.observers`` applies to ``framework.observe``: the names
# are specific enough that a same-named method on an unrelated object is
# not a realistic worry, and matching loosely errs towards silence.
_VERSION_CALLS = frozenset({"set_workload_version", "application_version_set"})

# Third-party helpers that drive the workload themselves and set its version
# as part of doing so. They arrive as pip dependencies rather than as files in
# the charm tree, so there is no call for the check above to find; importing
# one is the evidence that the version does get set.
#
# Two entries are for the COS worker module, whose ``Worker`` calls
# ``unit.set_workload_version(...)`` on every reconcile, under both the
# spelling it has now and the ``cosl`` one it shipped under before it moved
# to its own distribution. Each is deliberately the module rather than the
# class, so that both constructing a ``Worker`` and subclassing one count —
# the COS worker charms do one each. ``coordinated_workers.coordinator`` is
# *not* listed: ``Coordinator`` does not set a version, and the coordinator
# charms are real findings.
#
# ``charms_openstack.charm`` is the base-class module for the OpenStack
# charms: ``OpenStackCharm._assess_status()``, which ``assess_status()``
# defers to the end of every hook, calls ``hookenv.application_version_set``.
# No charms in the corpus use ``from charms_openstack import charm``, so we
# only match ``charms_openstack.charm``. There's no need to consider
# ``ops_sunbeam`` or ``charm_refresh`` here, as neither sets a version.
_WORKLOAD_VERSION_SETTERS = frozenset({
    "coordinated_workers.worker",
    "cosl.coordinated_workers.worker",
    "charms_openstack.charm",
})

# Charm-name suffixes that say the charm has no workload of its own. By
# Canonical's naming guidelines an integrator hands another charm the
# details of an external service, a configurator writes a fragment of
# another charm's configuration, and an interface repository carries a
# library with a sample charm attached: in each case there is nothing
# running whose version could be read. Of the 30 such charms in the hyrum
# cache, none declares a non-empty ``containers:``, drives a Pebble layer,
# or installs a snap or deb, so the suffix is taken as the charm saying so
# in place of the ``file-ignore`` it would otherwise have to write.
#
# The name comes from the metadata rather than from the directory or the
# repository: a charm need not sit at the root of a repository, need not
# be in one at all, and a monorepo holds several under one repository name.
_NO_WORKLOAD_SUFFIXES = ("-integrator", "-configurator", "-interface")


def _called_name(func: ast.expr) -> str | None:
    """The bare name a call expression invokes, ignoring any receiver."""
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _sets_workload_version(module: models.Module) -> bool:
    """Whether *module* reports a workload version, directly or by delegation."""
    for call in module.walk(ast.Call):
        if _called_name(call.func) in _VERSION_CALLS:
            return True
    imports = _ast.Imports.of(module)
    return any(imports.imports_module(name) for name in _WORKLOAD_VERSION_SETTERS)


class NoSetWorkloadVersion(Rule):
    """Flag a charm that never reports its workload's version.

    A charm's workload is rarely the charm's own code: it is an OCI image,
    a snap from a channel, a deb, or a set of manifests applied to a
    cluster. Which version of it is actually running is therefore not
    something the reader of ``juju status`` can infer. There is a column
    for exactly that, and unless the charm calls
    ``self.unit.set_workload_version(...)`` — normally once the workload
    is up and can be asked — the column stays empty, and the only way to
    find out is to get a shell on the unit.

    Charms with no workload to version — integrators, configurators,
    proxies, interface placeholders — are the real exception, and the
    rule detects only the ones that say so in their name, through the
    suffixes in :data:`_NO_WORKLOAD_SUFFIXES`. Nothing else in the
    metadata declares "I have a workload" outside of ``containers:``, and
    every code-side proxy measured against the corpus
    (``operator_libs_linux``, snap, apt, systemd, ``subprocess``) fires at
    the population's base rate, so it separates nothing. Rather than guess
    at the rest, the rule asks such a charm to say so once::

        # charmlint: file-ignore[FEATURES-005]

    That leaves the charms whose name gives nothing away — the OpenStack
    storage-backend subordinates, the dashboard and plugin subordinates,
    the library repositories whose sample charm gets enumerated — to the
    comment.

    The call is looked for across the charm's own source (``src/`` and any
    library the charm publishes), matched on the called name alone so that
    every receiver spelling counts: ``self.unit``, ``self.model.unit``, and
    a local the charm bound earlier all resolve. A reactive charm that
    reports its version through charmhelpers' ``application_version_set``
    satisfies the rule too: it is the same Juju field by the other
    framework's name. Charms that delegate the
    workload to a framework which sets the version for them are recognised
    by the import, since the framework is a pip dependency with no source
    in the tree.

    Three routes are still not resolved, each of which would make this a
    false positive: a ``getattr(self.unit, ...)`` lookup, a call made by a
    *vendored* library on the charm's behalf, and any framework not in
    :data:`_WORKLOAD_VERSION_SETTERS`. A charm with no reachable source of
    its own is left alone entirely.
    """

    category = "FEATURES"
    number = 5
    name = "no-set-workload-version"
    description = "Charm never calls set_workload_version()"
    default_severity = models.Severity.INFO
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/reference/ops/#ops.Unit.set_workload_version"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        name = context.metadata.get("name").value
        if isinstance(name, str) and name.endswith(_NO_WORKLOAD_SUFFIXES):
            return []
        sources = list(context.charm_sources())
        # No source to read is not evidence of a missing call.
        if not sources:
            return []
        if any(_sets_workload_version(module) for module in sources):
            return []
        # ``containers:`` is the most specific thing to point at when
        # the charm has one. For everything else an absent node carries the
        # metadata file with no line, which is what a whole-charm finding
        # wants — and what a ``file-ignore`` needs in order to reach it.
        anchor = context.metadata.get("containers")
        return [
            self.diagnostic(
                "Charm never calls `set_workload_version()` — the workload "
                "version column in `juju status` stays empty",
                path=anchor.source,
                line=anchor.line,
                fix_hint=(
                    "Once the workload is running, ask it its version and call "
                    "`self.unit.set_workload_version(version)`; if this charm has no "
                    "workload to report a version for, silence the rule with "
                    "`# charmlint: file-ignore[FEATURES-005]`"
                ),
            )
        ]


# Strings that report *no* version rather than a wrong one. A charm passes
# one of these to clear the field on teardown, to reset it before a
# reinstall, or as the fallback in its own version helper when the workload
# cannot be asked — 21 of the 24 charms in the hyrum cache that pass a
# placeholder also have a real dynamic call elsewhere, and the three that do
# not are configuration charms with no workload, for which ``n/a`` is an
# honest answer rather than a defect. None of that is what this rule is
# about, so a placeholder is left alone.
_VERSION_PLACEHOLDERS = frozenset({"", "n/a", "none", "unknown"})


def _literal_names(module: models.Module) -> dict[str, str]:
    """Names bound to a string literal and to nothing else, mapped to that literal.

    A name assigned a literal in one branch and a real lookup in another is
    not a hardcoded version, so a name is only treated as constant when
    *every* assignment to it in the file is a string literal. The value is
    carried along because it, not the name, is what decides whether the
    version is a placeholder and what the diagnostic should quote.

    A name assigned a literal more than once keeps the last one, which is
    what the module ends up holding.
    """
    literal: dict[str, str] = {}
    dynamic: set[str] = set()
    for assign in module.walk(ast.Assign):
        constant = isinstance(assign.value, ast.Constant) and isinstance(assign.value.value, str)
        for target in assign.targets:
            if not isinstance(target, ast.Name):
                continue
            if constant:
                literal[target.id] = assign.value.value
            else:
                dynamic.add(target.id)
    return {name: value for name, value in literal.items() if name not in dynamic}


def _hardcoded_version(arg: ast.expr, literal_names: dict[str, str]) -> str | None:
    """The hardcoded version *arg* passes, or ``None`` if it is computed.

    The version is the string that reaches Juju, whether it was written at
    the call or bound to a name first, so a name resolves to its value
    before the placeholder test rather than being tested as a word.
    """
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        value = arg.value
    elif isinstance(arg, ast.Name) and arg.id in literal_names:
        value = literal_names[arg.id]
    else:
        return None
    return None if value.strip().lower() in _VERSION_PLACEHOLDERS else value


class HardcodedWorkloadVersion(Rule):
    """Flag a workload version reported as a constant rather than read.

    The point of the workload version is to say which version is *running*.
    A charm that passes a literal is instead saying which version it was
    written against, and the two part company the first time the image,
    snap or package is bumped without the charm being touched. Nothing
    fails when they do: ``juju status`` keeps reporting the stale number,
    which is worse than the empty column FEATURES-005 is about, because it
    looks like an answer.

    The version should come from the workload: ``pebble exec`` or
    ``subprocess`` asking the binary, a version file the image ships, or
    an API the service exposes — whatever can be read at runtime rather
    than written down.

    A name counts as a constant only when every assignment to it in the
    same file is a string literal, so a charm that seeds a variable with
    a placeholder and then overwrites it with a real lookup is not
    flagged. Neither is the ``self._version() or ""`` fallback idiom, nor
    a placeholder passed on its own: see :data:`_VERSION_PLACEHOLDERS`.
    A constant defined in another module is not followed, which is a
    deliberate gap — it would add false-positive risk for no finding the
    corpus can show.
    """

    category = "FEATURES"
    number = 6
    name = "hardcoded-workload-version"
    description = "Workload version is a hardcoded constant, not read from the workload"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/reference/ops/#ops.Unit.set_workload_version"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.charm_sources():
            literal_names = _literal_names(module)
            for call in module.walk(ast.Call):
                if _called_name(call.func) not in _VERSION_CALLS or not call.args:
                    continue
                version = _hardcoded_version(call.args[0], literal_names)
                if version is None:
                    continue
                diagnostics.append(
                    self.diagnostic(
                        f"Workload version is hardcoded as `{version}` — it will keep "
                        "being reported after the workload is upgraded",
                        path=module.path,
                        line=call.lineno,
                        fix_hint=(
                            "Read the version from the running workload (ask the binary, "
                            "read a version file the image ships, or query the service) "
                            "rather than writing it into the charm"
                        ),
                    )
                )
        return diagnostics


_CONFIG_CHANGED = "config_changed"


class NoConfigChangedObserver(Rule):
    """Flag a charm that declares config options but never observes ``config-changed``.

    ``config-changed`` is the event Juju emits when an operator runs
    ``juju config``. A charm that declares options and never handles it
    picks the new values up at whatever event happens to fire next, which
    may be much later or never. From the Juju user's perspective, the
    setting was silently ignored.

    Handling it does not have to mean observing it, and the rule stays
    quiet wherever the charm might be dealing with configuration
    somewhere charmlint cannot see:

    * The charm's own source names ``<...>.on.config_changed`` anywhere:
      observed under an alias, listed for a holistic reconciler, or handed
      to a library as a refresh event.
    * An observe call could not be read statically, such as an event held
      in a variable or a helper that observes a list of events. It may be
      observing ``config-changed``.
    * No plain ``ops.CharmBase`` subclass was found in the charm's own
      source. The charm is either not an ops charm, built on a framework
      base class that observes on its behalf, or assembled somewhere the
      scan does not reach.
    * The charm reconciles unconditionally in ``__init__``, so it runs on
      every event including this one, or hands a callback to a
      collaborator that observes on its behalf.
    * The charm's source wires up no observers at all, which means
      something outside it does.
    * The charm's source never reads its own configuration, so the
      options belong to a library that reads (and observes) them.

    Two kinds of charm should suppress the rule with a ``file-ignore``
    comment in the file that declares their options: one whose options
    are only read when an action runs, so a change rightly waits for the
    next run, and one that applies its configuration outside ops
    altogether, such as in the entry point before it calls ``ops.main``.
    """

    category = "FEATURES"
    number = 7
    name = "no-config-changed-observer"
    description = "Charm declares config options but does not observe config-changed"
    default_severity = models.Severity.WARNING
    reference_url = "https://canonical.com/juju/docs/ops/latest/howto/manage-configuration/"

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        if not context.config_options:
            return []
        charm_classes = 0
        observer_count = 0
        reads_config = False
        for module in context.charm_sources():
            if _mentions_event(module, _CONFIG_CHANGED) or _has_opaque_observe(module):
                return []
            classes = _classes(module)
            if classes.framework or classes.holistic:
                return []
            charm_classes += classes.plain
            reads_config = reads_config or _reads_config(module)
            for observer in _ast.observers(module):
                observer_count += 1
                if not observer.resolved or observer.event == _CONFIG_CHANGED:
                    return []
        if not charm_classes or not observer_count or not reads_config:
            return []
        return [
            self.diagnostic(
                "Charm declares config options but never handles 'config-changed', "
                "so operator configuration changes are silently ignored",
                path=context.config_options.source,
                line=context.config_options.line,
                fix_hint=(
                    "Add `framework.observe(self.on.config_changed, self._on_config_changed)` "
                    "in __init__ and a handler that reconciles the workload with the new "
                    "configuration"
                ),
            )
        ]


class CharmObservesNoEvents(Rule):
    """Flag a charm class that never observes an event.

    Juju runs a hook for every event, but a charm only reacts to the ones
    it observes. A charm whose class never calls ``framework.observe``
    deploys cleanly, runs every hook, does nothing, and leaves the unit at
    ``unknown`` status with no error to explain why. No real charm should
    observe nothing.

    The rule stays quiet wherever something charmlint cannot see might be
    observing on the charm's behalf:

    * An observe call could not be read statically, such as a helper that
      observes a list of events.
    * A charm class is built on a framework base class or a mixin, or no
      plain ``ops.CharmBase`` subclass was found in the charm's own source.
    * ``ops.main()`` is handed a charm class that isn't a plain one defined
      in the charm's own source, such as one imported from a shared package.
    * A charm class hands ``self`` to a collaborator in ``__init__``
      (a charm library, say), which can observe the charm's events itself,
      or reconciles unconditionally in ``__init__``.
    """

    category = "FEATURES"
    number = 8
    name = "charm-observes-no-events"
    description = "Charm class never observes any event"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/reference/ops/#ops.Framework.observe"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        first_path: str | None = None
        first_line: int | None = None
        plain_names: set[str] = set()
        entry_points: set[str] = set()
        for module in context.charm_sources():
            if _ast.observers(module) or _has_opaque_observe(module):
                return []
            classes = _classes(module)
            if classes.framework or classes.holistic or classes.delegating:
                return []
            if classes.first_line is not None and first_path is None:
                first_path, first_line = module.path, classes.first_line
            plain_names |= classes.plain_names
            entry_points |= {name.rpartition(".")[2] for name in classes.entry_points}
        # A charm handed to ops.main() that isn't one of the plain classes,
        # such as one imported from a shared package, is the real charm, and
        # charmlint can't see what it observes.
        if first_path is None or entry_points - plain_names:
            return []
        return [
            self.diagnostic(
                "Charm class never observes any event, so no hook will do anything",
                path=first_path,
                line=first_line,
                fix_hint=(
                    "Add `framework.observe(self.on.<event>, self._on_<event>)` calls in "
                    "__init__ and matching handlers"
                ),
            )
        ]


def _passes_self(node: ast.ClassDef) -> bool:
    """Whether *node*'s ``__init__`` passes ``self`` to anything but ``super()``.

    ``TracingEndpointRequirer(self)`` and friends observe the charm's
    events from inside the library, so the charm's own source can look
    observer-free and still be wired up.
    """
    for function in node.body:
        if not isinstance(function, ast.FunctionDef) or function.name != "__init__":
            continue
        for call in ast.walk(function):
            if not isinstance(call, ast.Call):
                continue
            # Neither ``super().__init__(...)`` nor the ``super(C, self)``
            # inside the two-argument form hands the charm to anyone.
            if _called_name(call.func) == "super" or (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Call)
                and _called_name(call.func.value.func) == "super"
            ):
                continue
            arguments = [*call.args, *(kw.value for kw in call.keywords)]
            if any(isinstance(a, ast.Name) and a.id == "self" for a in arguments):
                return True
    return False


def _mentions_event(module: models.Module, event: str) -> bool:
    """Whether *module* names the ops event *event* at all.

    Charms reach an event by more routes than a literal
    ``framework.observe(self.on.<event>, ...)``: through a local alias for
    ``observe``, through a list of events fed to a holistic reconciler, or
    by handing ``self.on.<event>`` to a charm library as its
    ``refresh_event``. All of them write ``<...>.on.<event>``.

    Two more shapes name the event without going through ``.on``: passing
    the event class (``ops.UpgradeCharmEvent``) to a helper that does the
    observing, and comparing the hook name (``"upgrade-charm"``) against
    ``JUJU_HOOK_NAME`` in ``__init__`` rather than observing anything.

    *event* is the underscore spelling, ``config_changed``.
    """
    event_class = "".join(part.title() for part in event.split("_")) + "Event"
    hook_name = event.replace("_", "-")
    for node in module.walk(ast.Attribute, ast.Name, ast.Constant):
        if isinstance(node, ast.Attribute):
            if node.attr == event_class:
                return True
            if (
                node.attr == event
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "on"
            ):
                return True
        elif isinstance(node, ast.Name):
            if node.id == event_class:
                return True
        elif node.value == hook_name:
            return True
    return False


def _has_opaque_observe(module: models.Module) -> bool:
    """Whether *module* registers observers through something unreadable.

    ``observe_events(self, all_events, self._reconcile)``, a helper that
    loops over a list of events, registers ``config-changed`` without
    ever naming it. Any observe-shaped call that :func:`_ast.observers`
    could not decode is treated as possibly being one of those.
    """
    decoded = {id(observer.call) for observer in _ast.observers(module)}
    for call in module.walk(ast.Call):
        name = _called_name(call.func)
        if name is not None and name.startswith("observe") and id(call) not in decoded:
            return True
    return False


@dataclasses.dataclass
class _Classes:
    """What one module's class definitions say about the charm."""

    # Classes deriving straight from ``ops.CharmBase``: the ones whose
    # observers are all in the charm's own source.
    plain: int = 0
    # A charm class built on a framework base, or on a mixin alongside
    # ``ops.CharmBase``: it inherits observers charmlint cannot see.
    framework: bool = False
    # A charm class that reconciles unconditionally in ``__init__``, or
    # hands a callback to a collaborator that will observe for it.
    holistic: bool = False
    # A charm class whose ``__init__`` hands ``self`` to a collaborator,
    # which may observe the charm's events itself.
    delegating: bool = False
    # The line of the first plain charm class, if there is one.
    first_line: int | None = None
    # The names of the plain charm classes, and of everything handed to
    # ``ops.main()``.
    plain_names: set[str] = dataclasses.field(default_factory=set)
    entry_points: set[str] = dataclasses.field(default_factory=set)


def _classes(module: models.Module) -> _Classes:
    """Classify the charm classes *module* defines.

    Bases are resolved rather than pattern-matched, because a base named
    like ``ops.CharmBase`` may still observe on the charm's behalf
    (``single_kernel_kafka``'s ``ConnectCharmBase``, for one).
    """
    imports = _ast.Imports.of(module)
    entry_points = _main_arguments(module, imports)
    result = _Classes(entry_points=entry_points)
    for node in module.walk(ast.ClassDef):
        bases = {name for name in (imports.resolve(base) for base in node.bases) if name}
        ops_bases = bases & _ast.CHARM_BASES
        if ops_bases and not bases - ops_bases:
            result.plain += 1
            result.plain_names.add(node.name)
            if result.first_line is None:
                result.first_line = node.lineno
            result.holistic = (
                result.holistic or _reconciles_in_init(node) or _delegates_to_collaborator(node)
            )
            result.delegating = result.delegating or _passes_self(node)
        elif ops_bases or node.name in entry_points:
            # Either a mixin alongside ``ops.CharmBase``, or a charm class
            # whose base is something charmlint cannot see into.
            result.framework = True
    return result


def _main_arguments(module: models.Module, imports: _ast.Imports) -> set[str]:
    """Return the names handed to ``ops.main(...)`` in *module*."""
    names: set[str] = set()
    for call in module.walk(ast.Call):
        if _ast.call_target(call, imports) not in _ast.OPS_MAIN_TARGETS or not call.args:
            continue
        name = _ast.dotted_name(call.args[0])
        if name is not None:
            names.add(name)
    return names


def _reconciles_in_init(node: ast.ClassDef) -> bool:
    """Whether *node*'s ``__init__`` does work rather than only wiring up.

    A statement-level ``self._reconcile()`` in ``__init__`` runs on every
    event the charm is dispatched for, ``config-changed`` included, so the
    charm handles configuration changes without observing anything.

    Only a bare call *statement* counts. Calls that build the charm's
    collaborators are expressions inside an assignment, and reading a
    property is not a call at all.
    """
    for function in node.body:
        if not isinstance(function, ast.FunctionDef) or function.name != "__init__":
            continue
        for statement in function.body:
            if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                continue
            if _is_self_attribute(statement.value.func):
                return True
    return False


def _is_self_attribute(node: ast.expr) -> bool:
    """Whether *node* is ``self.<name>``, a method or property of the charm."""
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def _delegates_to_collaborator(node: ast.ClassDef) -> bool:
    """Whether *node*'s ``__init__`` hands one of its own methods to a helper.

    ``Reconciler(self, self.reconcile)``, the ``ops.manifests`` pattern
    the charmed-kubernetes charms are built on, passes the charm and a
    callback to an object that then observes the charm's events itself.
    Plenty of charm libraries take a bare ``self`` too, so only a call
    passing both the charm and a ``self.<name>`` reference counts.
    """
    for function in node.body:
        if not isinstance(function, ast.FunctionDef) or function.name != "__init__":
            continue
        for call in ast.walk(function):
            if not isinstance(call, ast.Call):
                continue
            arguments = [*call.args, *(kw.value for kw in call.keywords)]
            passes_self = any(isinstance(a, ast.Name) and a.id == "self" for a in arguments)
            if passes_self and any(_is_self_attribute(a) for a in arguments):
                return True
    return False


def _follows_upgrade_charm(event: str) -> bool:
    """Whether Juju emits *event* after ``upgrade-charm`` on a refresh.

    The documented sequence is ``upgrade-charm``, ``config-changed``,
    ``start`` and then, on Kubernetes, each ``pebble-ready``.
    """
    return event in {"config_changed", "start"} or event.endswith("_pebble_ready")


def _only_sets_status(module: models.Module, handler: str) -> bool:
    """Whether the method *handler* in *module* does nothing but set a status.

    ``self.unit.status = ops.WaitingStatus(...)`` as the whole of an
    ``install`` handler leaves nothing behind for a later revision to redo.
    """
    functions = [function for function in module.functions() if function.name == handler]
    return bool(functions) and all(
        _is_docstring(statement) or _assigns_status(statement)
        for function in functions
        for statement in function.body
    )


def _is_docstring(statement: ast.stmt) -> bool:
    """Whether *statement* is a bare string, as a docstring is."""
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _assigns_status(statement: ast.stmt) -> bool:
    """Whether *statement* is ``<...>.status = <value>``."""
    return isinstance(statement, ast.Assign) and all(
        isinstance(target, ast.Attribute) and target.attr == "status"
        for target in statement.targets
    )


def _reads_config(module: models.Module) -> bool:
    """Whether *module* reads the charm's configuration itself.

    ``self.config``, ``self.charm.config`` and ``charm.model.config`` are
    all an attribute named ``config``. A charm that declares options but
    never touches them in its own source has handed them to a library
    (``cosl``'s ``Worker`` reads a worker's ``role-*`` options, and
    observes ``config-changed`` to do it), and that library's own
    observers are not visible here.
    """
    return any(node.attr == "config" for node in module.walk(ast.Attribute))
