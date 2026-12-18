"""Core data models for charmlint."""

import ast
import contextlib
import dataclasses
import enum
import pathlib
from collections.abc import Iterable, Iterator
from typing import Any


@dataclasses.dataclass(frozen=True)
class Yaml:
    """A value read from one of a charm's YAML files, with its provenance.

    A charm's metadata is spread over up to four files
    (``charmcraft.yaml``, ``metadata.yaml``, ``actions.yaml``,
    ``config.yaml``), and a split-metadata charm can declare one
    top-level key in one file and the next key in another. A rule that
    reports a finding needs to know *which* file the value it is
    complaining about came from, and *which line* in that file, so the
    diagnostic points at the right place and ``# noqa`` on that line
    can silence it.

    Carrying that on the value itself means a rule writes::

        self.diagnostic(..., path=option.source, line=option.line)

    instead of consulting a side table of line numbers keyed by name,
    per section, that the linter core had to populate in advance.

    ``value`` is the plain Python value PyYAML would have constructed;
    ``source`` is the *file name* the value was read from (relative to
    the charm directory, e.g. ``"metadata.yaml"``); ``line`` is the
    1-based line of the key that introduced the value, or ``None`` for
    a value with no line of its own.

    Nested mappings are wrapped too, so ``.get()`` chains keep
    provenance::

        context.metadata.get("links").get("issues").source

    So are sequences, whose elements are reached through
    :attr:`elements` rather than through the mapping lookups: a list
    written one item per line gives each element its own line, so a
    finding about one URL in a list anchors to that URL::

        for element in node.elements or ():
            ...  # element.value, element.line

    The mapping lookups stay mapping-only on purpose. ``items()`` being
    empty for a sequence is what lets a rule treat a section written as
    a list as malformed and yield nothing, rather than reporting on
    list indices as though they were names.

    ``bool(node)`` is the truthiness of the underlying value, so a
    missing key, an explicit ``null``, and an empty string are all
    falsy — which is what "empty or missing" rules want. Use
    :attr:`present` when the distinction matters (an explicit
    ``default: ""`` is a default; an explicit
    ``additionalProperties: false`` is a choice).
    """

    value: Any = None
    source: str = ""
    line: int | None = None
    # False only for a node returned by ``get()`` for a key that is not
    # in the mapping. A key present with a ``null`` value is ``present``
    # with a ``value`` of ``None``.
    present: bool = True
    # Wrapped children, for a mapping node. Excluded from ``repr`` so
    # printing a node in a traceback doesn't dump the whole document.
    children: "dict[Any, Yaml] | None" = dataclasses.field(default=None, repr=False)
    # Wrapped elements, for a sequence node. Kept apart from ``children``
    # so the mapping lookups stay mapping-only; excluded from ``repr``
    # for the same reason.
    elements: "list[Yaml] | None" = dataclasses.field(default=None, repr=False)

    @classmethod
    def absent(cls, source: str) -> "Yaml":
        """Return a node standing for a value that is not there.

        It keeps *source* so a rule reporting the absence still names a
        file, but has no line: there is no key to point at.
        """
        return cls(value=None, source=source, line=None, present=False)

    def __bool__(self) -> bool:
        return bool(self.value)

    def __contains__(self, key: object) -> bool:
        return key in (self.children or {})

    def __iter__(self) -> "Iterator[Any]":
        """Iterate the keys of a mapping node (nothing, for a non-mapping)."""
        return iter(self.children or {})

    def __getitem__(self, key: object) -> "Yaml":
        return (self.children or {})[key]

    def get(self, key: object) -> "Yaml":
        """Return the child node for *key*, or an absent node.

        Never raises and always returns a ``Yaml``, so lookups chain
        through missing and non-mapping values alike.
        """
        child = (self.children or {}).get(key)
        if child is None:
            return Yaml.absent(self.source)
        return child

    def items(self) -> "Iterable[tuple[Any, Yaml]]":
        """Iterate ``(key, node)`` pairs of a mapping node.

        Empty for a non-mapping, which is what the rules want: a
        malformed section yields no findings rather than a crash, the
        same as the ``isinstance(..., dict)`` guards this replaces.

        Keys are whatever YAML constructed, which is not always a
        string — an unquoted ``on:`` key is the boolean ``True`` under
        YAML 1.1. Rules that put a key in a message must cope with that.
        """
        return (self.children or {}).items()


class Severity(enum.StrEnum):
    """Diagnostic severity level."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclasses.dataclass(frozen=True)
class Diagnostic:
    """A single lint finding."""

    rule_id: str
    severity: Severity
    message: str
    path: str | None = None
    line: int | None = None
    fix_hint: str | None = None
    reference_url: str | None = None

    def format_text(self, charm_dir: pathlib.Path | None = None) -> str:
        """Format as a ruff-style single-line diagnostic."""
        location = self.path or ""
        if charm_dir and self.path:
            with contextlib.suppress(ValueError):
                location = str(pathlib.Path(self.path).relative_to(charm_dir))
        if self.line is not None:
            location = f"{location}:{self.line}"
        prefix = f"{location}: " if location else ""
        return f"{prefix}{self.rule_id} {self.message}"

    def to_dict(self) -> dict[str, Any]:
        """Serialise to a JSON-friendly dict."""
        result: dict[str, Any] = {
            "rule_id": self.rule_id,
            "severity": self.severity.value,
            "message": self.message,
        }
        if self.path is not None:
            result["path"] = self.path
        if self.line is not None:
            result["line"] = self.line
        if self.fix_hint is not None:
            result["fix_hint"] = self.fix_hint
        if self.reference_url is not None:
            result["reference_url"] = self.reference_url
        return result


class Scope(enum.StrEnum):
    """Which part of the charm tree a module lives in.

    Rules are almost always interested in exactly one of these. ``SRC`` is
    the charm's own code and ``OWNED_LIB`` the libraries it publishes: both
    are maintained by the charm author. ``VENDORED_LIB`` is a
    ``charmcraft fetch-lib`` copy of *someone else's* library, which the
    author does not maintain and should not be linted for style or
    correctness — deleting it is the only fix they can make.

    The scopes are disjoint: a module has exactly one. ``TESTS_OTHER``
    covers test code that is neither ``tests/unit`` nor
    ``tests/integration`` — shared fixtures in ``tests/conftest.py``, and
    suites a charm organises its own way, such as ``tests/scenario`` or
    ``tests/spread``. A rule that means every test file asks for all three.
    """

    SRC = "src"
    OWNED_LIB = "owned-lib"
    VENDORED_LIB = "vendored-lib"
    TESTS_OTHER = "tests"
    TESTS_UNIT = "tests/unit"
    TESTS_INTEGRATION = "tests/integration"
    OTHER = "other"


@dataclasses.dataclass(frozen=True)
class Module:
    """One parsed Python file, with the provenance a diagnostic needs.

    ``path`` is charm-relative and POSIX-formatted — the form a diagnostic
    should report, matching how YAML rules report ``charmcraft.yaml``. Use
    ``file`` when an absolute path is genuinely needed (a permission check,
    say); everything user-facing wants ``path``.
    """

    path: str
    file: pathlib.Path
    text: str
    tree: ast.Module
    scope: Scope

    def walk(self, *types: type[ast.AST]) -> Iterator[Any]:
        """Yield every node of the given types, anywhere in the module.

        With no types given, yields every node.
        """
        for node in ast.walk(self.tree):
            if not types or isinstance(node, types):
                yield node

    def functions(self) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
        """Yield every function and method defined anywhere in the module."""
        yield from self.walk(ast.FunctionDef, ast.AsyncFunctionDef)


@dataclasses.dataclass(frozen=True)
class TerraformBlock:
    """A block in a Terraform file, such as ``output "provides" { ... }``.

    ``type`` is ``output`` and ``labels`` is ``("provides",)``. ``arguments`` is
    a mapping of the ``name = value`` lines directly inside the block, and
    each value has its own file and line, down to the keys of a nested object::

        output.arguments.get("value").items()

    A value that Terraform has to work out is the text of the expression in
    ``${...}``, so ``value = juju_application.app`` is
    ``"${juju_application.app}"``. ``source`` is the file's path relative to the
    charm, and ``line`` is the line the block starts on.
    """

    type: str
    labels: tuple[str, ...]
    arguments: Yaml
    blocks: "tuple[TerraformBlock, ...]"
    source: str
    line: int | None


@dataclasses.dataclass(frozen=True)
class TerraformModule:
    """A directory with a ``main.tf``, and the blocks in all of its ``.tf`` files.

    ``path`` is the directory, relative to the charm. ``.tf.json`` files aren't
    read, and the blocks in an override file are listed as they are, rather than
    merged into the blocks that they override.
    """

    path: str
    blocks: tuple[TerraformBlock, ...]

    def find(self, block_type: str, *labels: str) -> Iterator[TerraformBlock]:
        """Yield the top-level blocks of a type whose labels start with *labels*.

        For example, ``find("resource", "juju_secret")`` yields every
        ``juju_secret`` resource.
        """
        for block in self.blocks:
            if block.type == block_type and block.labels[: len(labels)] == labels:
                yield block

    @property
    def is_charm_module(self) -> bool:
        """Whether this module deploys a charm, rather than a whole product.

        A charm module has a ``juju_application`` resource, and no ``juju_model``
        resource or ``module`` block. It isn't necessarily for the charm being
        linted: a product module may keep modules for other charms beside it.
        """
        return (
            any(self.find("resource", "juju_application"))
            and not any(self.find("resource", "juju_model"))
            and not any(self.find("module"))
        )


@dataclasses.dataclass
class CharmContext:
    """All the data a rule needs, loaded once by the linter engine."""

    charm_dir: pathlib.Path
    # The charm's metadata, merged from charmcraft.yaml and metadata.yaml.
    # ``metadata.source`` names the file the charm's metadata primarily
    # comes from; each child node names the file that key came from, which
    # for a split-metadata charm need not be the same one.
    metadata: Yaml = dataclasses.field(default_factory=lambda: Yaml.absent("charmcraft.yaml"))
    # Declared actions, from charmcraft.yaml or legacy actions.yaml.
    actions: Yaml = dataclasses.field(default_factory=lambda: Yaml.absent("charmcraft.yaml"))
    # Declared config options, from charmcraft.yaml or legacy config.yaml.
    config_options: Yaml = dataclasses.field(
        default_factory=lambda: Yaml.absent("charmcraft.yaml")
    )
    # The mapping the options were read from: charmcraft.yaml's ``config``
    # section, or the whole of config.yaml. Juju expects the options one
    # level down, under ``options``, but ``config_options`` is filled in
    # from this section when that key is missing, so that the other config
    # rules still have options to check.
    config_section: Yaml = dataclasses.field(
        default_factory=lambda: Yaml.absent("charmcraft.yaml")
    )
    # The charm's parsed pyproject.toml, or None when it has none. Plain
    # dicts rather than Yaml nodes: tomllib discards positions, so there
    # is no line to carry (see charmlint._toml).
    pyproject: dict[str, Any] | None = None
    python_files: list[pathlib.Path] = dataclasses.field(default_factory=list)
    python_sources: dict[pathlib.Path, str] = dataclasses.field(default_factory=dict)
    # Every collected source, parsed once by the linter core. Rules should
    # reach these through ``charm_sources()`` or ``modules()``, which select
    # by scope.
    python_modules: list[Module] = dataclasses.field(default_factory=list)
    readme_content: str = ""
    has_tests_unit: bool = False
    has_tests_integration: bool = False
    # The charm's Terraform modules. Only loaded for rules in the TERRAFORM
    # category, so a rule in another category always sees an empty list.
    terraform_modules: list[TerraformModule] = dataclasses.field(default_factory=list)

    def modules(self, *scopes: Scope) -> Iterator[Module]:
        """Yield the parsed modules, restricted to *scopes*.

        With no scopes given, yields every module the linter collected.
        """
        for module in self.python_modules:
            if not scopes or module.scope in scopes:
                yield module

    def charm_sources(self) -> Iterator[Module]:
        """Yield the modules the charm's author maintains.

        The default iterator for a rule that checks charm code: ``src/``
        plus any library this charm publishes. Someone else's vendored
        library is their problem, and tests are a different question from
        the charm they exercise.
        """
        return self.modules(Scope.SRC, Scope.OWNED_LIB)


@dataclasses.dataclass
class LintReport:
    """Aggregated lint results, bucketed by severity for O(1) counts."""

    charm_dir: pathlib.Path
    by_severity: dict[Severity, list[Diagnostic]] = dataclasses.field(
        default_factory=lambda: {s: [] for s in Severity}
    )
    # The IDs of the enabled rules that didn't run because there are Terraform
    # modules to check but the ``terraform`` extra isn't installed.
    skipped_terraform: list[str] = dataclasses.field(default_factory=list)

    @classmethod
    def from_diagnostics(
        cls,
        charm_dir: pathlib.Path,
        diagnostics: list[Diagnostic],
        skipped_terraform: list[str] | None = None,
    ) -> "LintReport":
        """Build a report from a flat list of diagnostics."""
        report = cls(charm_dir=charm_dir, skipped_terraform=skipped_terraform or [])
        for d in diagnostics:
            report.by_severity[d.severity].append(d)
        return report

    def __iter__(self):
        """Yield every diagnostic in severity order (error, warning, info)."""
        for severity in Severity:
            yield from self.by_severity[severity]

    def __len__(self) -> int:
        return sum(len(bucket) for bucket in self.by_severity.values())

    @property
    def error_count(self) -> int:
        """Number of error-severity diagnostics."""
        return len(self.by_severity[Severity.ERROR])

    @property
    def warning_count(self) -> int:
        """Number of warning-severity diagnostics."""
        return len(self.by_severity[Severity.WARNING])

    @property
    def info_count(self) -> int:
        """Number of info-severity diagnostics."""
        return len(self.by_severity[Severity.INFO])

    def to_dict(self) -> dict[str, Any]:
        """Serialise the full report to a JSON-friendly dict."""
        return {
            "charm_dir": str(self.charm_dir),
            "total": len(self),
            "errors": self.error_count,
            "warnings": self.warning_count,
            "info": self.info_count,
            "diagnostics": [d.to_dict() for d in self],
        }
