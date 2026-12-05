"""Testing rules — test presence and framework usage."""

import ast
import pathlib
import re
from collections.abc import Iterator
from typing import Any

from .. import _ast, _dependencies, _toml, _yaml
from .. import _models as models
from ._base import Rule


class NoUnitTests(Rule):
    """Check for the presence of unit tests."""

    category = "TESTING"
    number = 1
    name = "no-unit-tests"
    description = "No unit tests found in tests/unit/ or unit_tests/"
    default_severity = models.Severity.WARNING
    example = {
        "charmcraft.yaml": """
            name: web-frontend
            type: charm
            containers:
              frontend:
                resource: frontend-image
        """,
        "src/charm.py": """
            import ops


            class WebFrontendCharm(ops.CharmBase):
                def __init__(self, framework: ops.Framework):
                    super().__init__(framework)
                    framework.observe(self.on.frontend_pebble_ready, self._on_pebble_ready)

                def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
                    self.unit.status = ops.ActiveStatus()


            if __name__ == "__main__":
                ops.main(WebFrontendCharm)
        """,
    }
    fix = {
        "tests/unit/test_charm.py": """
            import ops.testing

            from charm import WebFrontendCharm


            def test_pebble_ready_starts_service():
                ctx = ops.testing.Context(WebFrontendCharm)
                container = ops.testing.Container("frontend", can_connect=True)
                state_in = ops.testing.State(containers={container})
                state_out = ctx.run(ctx.on.pebble_ready(container), state_in)
                assert state_out.unit_status == ops.ActiveStatus()
        """,
    }

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        # has_tests_unit is populated by _linter._check_tests.
        if not context.has_tests_unit:
            return [self.diagnostic(self.description, path="tests/unit/")]
        return []


class UsesHarness(Rule):
    """Detect unit tests written against the deprecated ``Harness``.

    ``tests/unit/`` and the rest of the test tree are examined, but not
    ``tests/integration/``: a charm with a flat ``tests/`` keeps its unit
    tests at the top level, and shared fixtures live in
    ``tests/conftest.py`` whichever layout is used. Integration tests
    drive a real deployment rather than either testing API, and a
    vendored library's own tests are its author's problem.

    One finding per test module, anchored at the first mention, rather
    than one per ``Harness(...)`` call: a suite that uses Harness uses it
    everywhere, and the migration is per-file work.
    """

    category = "TESTING"
    number = 3
    name = "uses-harness"
    description = "Unit tests use the deprecated ops.testing.Harness"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/howto/migrate/migrate-unit-tests-from-harness/"
    )
    example = {
        "charmcraft.yaml": """
            name: web-frontend
            type: charm
        """,
        "tests/unit/test_charm.py": """
            from ops.testing import Harness

            from charm import WebFrontendCharm


            def test_pebble_ready_starts_service():
                harness = Harness(WebFrontendCharm)
                harness.begin_with_initial_hooks()
                harness.container_pebble_ready("frontend")
                assert harness.model.unit.status.name == "active"
        """,
    }
    fix = {
        "tests/unit/test_charm.py": """
            import ops
            from ops import testing

            from charm import WebFrontendCharm


            def test_pebble_ready_starts_service():
                ctx = testing.Context(WebFrontendCharm)
                container = testing.Container("frontend", can_connect=True)
                state_in = testing.State(containers={container})
                state_out = ctx.run(ctx.on.pebble_ready(container), state_in)
                assert state_out.unit_status == ops.ActiveStatus()
        """,
    }

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics: list[models.Diagnostic] = []
        for module in context.modules(models.Scope.TESTS_UNIT, models.Scope.TESTS_OTHER):
            line = _harness_line(module)
            if line is None:
                continue
            diagnostics.append(
                self.diagnostic(
                    "Unit tests use ops.testing.Harness, which is deprecated "
                    "— use the ops.testing state-transition API instead",
                    path=module.path,
                    line=line,
                    fix_hint="Rewrite the test with ops.testing.Context and ops.testing.State",
                )
            )
        return diagnostics


class UsesOpsScenario(Rule):
    """Detect tests that depend on ``ops-scenario`` rather than ``ops[testing]``.

    ``ops-scenario`` is the package that implements ``ops.testing``, and
    ops pins the matching version as its ``testing`` extra. The ops docs
    ask charms to depend on ``ops[testing]`` rather than ``ops-scenario``,
    so that the installed framework matches the installed ops, and to
    import ``ops.testing`` rather than ``scenario``. Two things are
    reported, each where it would be fixed:

    * a declaration of ``ops-scenario`` in ``pyproject.toml``, in a
      requirements file at the top of the charm or in ``tests/``, or in
      the ``deps`` of a
      tox env in ``tox.ini``, ``tox.toml`` or ``[tool.tox]``;
    * a test module that imports ``scenario``, once per module, anchored
      at the first import. The test tree is examined as for TESTING-003,
      ``tests/integration/`` excepted.

    ``ops[testing]`` is what to use instead, so it never matches, and
    nor does a package whose name only contains "scenario". A requirements
    file generated by ``pip-compile`` or ``uv pip compile`` is skipped:
    it lists ``ops-scenario`` because ``ops[testing]`` pulls it in, and
    the declaration to change is in the file it was compiled from.
    """

    category = "TESTING"
    number = 4
    name = "uses-ops-scenario"
    description = "Tests depend on ops-scenario instead of ops[testing]"
    default_severity = models.Severity.WARNING
    reference_url = (
        "https://canonical.com/juju/docs/ops/latest/explanation/state-transition-testing/"
    )
    example = {
        "charmcraft.yaml": """
            name: web-frontend
            type: charm
        """,
        "pyproject.toml": """
            [project]
            name = "web-frontend"
            version = "0.1.0"
            dependencies = ["ops>=3,<4"]

            [dependency-groups]
            unit = ["ops-scenario>=8,<9", "pytest>=8,<9"]
        """,
    }
    fix = {
        "pyproject.toml": """
            [project]
            name = "web-frontend"
            version = "0.1.0"
            dependencies = ["ops>=3,<4"]

            [dependency-groups]
            unit = ["ops[testing]>=3,<4", "pytest>=8,<9"]
        """,
    }

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        diagnostics = [
            self._declared(path, line, where)
            for path, line, where in _scenario_declarations(context)
        ]
        try:
            sections = _tox_toml_sections(context.charm_dir / "tox.toml")
        except _yaml.FileLoadError as exc:
            # Saying nothing would read as "tox.toml declares no
            # ops-scenario" when it was never checked.
            diagnostics.append(
                self.diagnostic(
                    f"tox.toml was not checked for ops-scenario: {exc.reason}",
                    path="tox.toml",
                )
            )
        else:
            if sections:
                diagnostics.append(self._declared("tox.toml", None, _where(sections)))
        for module in context.modules(models.Scope.TESTS_UNIT, models.Scope.TESTS_OTHER):
            line = _scenario_import_line(module)
            if line is None:
                continue
            diagnostics.append(
                self.diagnostic(
                    "Tests import scenario directly — the supported import is ops.testing",
                    path=module.path,
                    line=line,
                    fix_hint="Import from ops.testing instead, for example, `from ops import testing`",
                )
            )
        return diagnostics

    def _declared(self, path: str, line: int | None, where: str) -> models.Diagnostic:
        """Report a declaration of ``ops-scenario`` in *path*."""
        return self.diagnostic(
            f"ops-scenario is declared{where} — depend on ops[testing], "
            "which installs the version that matches ops",
            path=path,
            line=line,
            fix_hint="Depend on ops[testing] instead",
        )


# The deprecated class, spelled canonically. Every spelling a charm might
# use — ``ops.testing.Harness``, ``from ops.testing import Harness``,
# ``from ops import testing`` then ``testing.Harness`` — resolves to this
# through the module's import table, so the rule matches meaning rather
# than text.
_HARNESS = "ops.testing.Harness"


def _harness_line(module: models.Module) -> int | None:
    """Return the first line of *module* that refers to ``Harness``.

    ``None`` when the module does not use it. Both name chains and bare
    names are resolved through the import table, so a local class that
    happens to be called ``Harness`` does not match: without an import
    binding the name, it resolves to itself.
    """
    imports = _ast.Imports.of(module)
    lines = [
        node.lineno
        for node in module.walk(ast.Name, ast.Attribute)
        if imports.resolve(node) == _HARNESS
    ]
    return min(lines) if lines else None


# PEP 503 normalised, so ``ops_scenario`` and ``Ops.Scenario`` match too.
_OPS_SCENARIO = "ops-scenario"


def _scenario_declarations(
    context: models.CharmContext,
) -> Iterator[tuple[str, int | None, str]]:
    """Yield ``(path, line, where)`` for each file that declares ``ops-scenario``.

    One finding per file, anchored at the first declaring line. For the
    TOML files ``tomllib`` keeps no positions, so the finding anchors to
    the file and *where* names the sections instead; it is empty
    otherwise.
    """
    if context.pyproject is not None:
        sections = _pyproject_sections(context.pyproject)
        if sections:
            yield "pyproject.toml", None, _where(sections)
    requirements = {
        path
        for directory in (context.charm_dir, context.charm_dir / "tests")
        for pattern in ("*requirements*.txt", "*requirements*.in")
        for path in directory.glob(pattern)
    }
    for path in sorted(requirements):
        line = _requirements_line(path)
        if line is not None:
            yield path.relative_to(context.charm_dir).as_posix(), line, ""
    line = _tox_ini_line(context.charm_dir / "tox.ini")
    if line is not None:
        yield "tox.ini", line, ""


def _pyproject_sections(data: dict[str, Any]) -> list[str]:
    """Return the dotted names of the ``pyproject.toml`` sections declaring it.

    tox reads its own config from ``[tool.tox]`` as well as from
    ``tox.toml``, so a ``deps`` there counts too.
    """
    sections = [
        declaration.section
        for declaration in _dependencies.pyproject_declarations(data)
        if declaration.name == _OPS_SCENARIO
    ]
    tool = data.get("tool")
    if isinstance(tool, dict):
        sections.extend(f"tool.tox.{section}" for section in _tox_sections(tool.get("tox")))
    return list(dict.fromkeys(sections))


def _where(sections: list[str]) -> str:
    """Name the sections a declaration was found in, for a message."""
    return " in " + ", ".join(f"`{section}`" for section in sections)


def _requirements_line(path: pathlib.Path) -> int | None:
    """Return the line of a requirements file that declares ``ops-scenario``.

    ``None`` when no line does, or when the file was generated by
    ``pip-compile`` or ``uv pip compile``: both say ``autogenerated`` in
    the header, and both list every transitive dependency, so the file
    names ``ops-scenario`` whenever its source declares ``ops[testing]``.
    """
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return None
    header = text.splitlines()[:5]
    if any(line.startswith("#") and "autogenerated" in line.lower() for line in header):
        return None
    for lineno, requirement in _dependencies.requirement_lines(text):
        if _dependencies.requirement_name(requirement) == _OPS_SCENARIO:
            return lineno
    return None


# A tox.ini factor condition on a dependency, as in ``unit: ops-scenario``.
# tox only reads a colon as ending the condition when whitespace follows it.
_TOX_FACTOR = re.compile(r"^[A-Za-z0-9_.,!-]+:\s+")

# A tox.ini key and its delimiter. configparser accepts ``=`` or ``:`` and
# splits at whichever comes first, so ``deps: unit: ops-scenario`` is the
# key ``deps`` with a factor-conditional value.
_TOX_INI_KEY = re.compile(r"([^=:]*)[=:]")


def _tox_ini_line(path: pathlib.Path) -> int | None:
    """Return the first line of a ``tox.ini`` ``deps`` value that is ``ops-scenario``.

    ``deps`` holds one requirement per line, on the key's own line or
    indented below it. Anything outside a ``deps`` value, such as a
    ``commands`` line or a comment, is ignored.
    """
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    in_deps = False
    for lineno, raw in enumerate(lines, start=1):
        value = raw.strip()
        if not value or value[0] in "#;":
            continue
        if value.startswith("["):
            in_deps = False
            continue
        if raw[0] not in " \t":
            key = _TOX_INI_KEY.match(raw)
            in_deps = key is not None and key[1].strip() == "deps"
            value = raw[key.end() :] if key else ""
        if not in_deps:
            continue
        requirement = _TOX_FACTOR.sub("", value.split(" #", 1)[0].strip())
        if requirement and _dependencies.requirement_name(requirement) == _OPS_SCENARIO:
            return lineno
    return None


def _tox_toml_sections(path: pathlib.Path) -> list[str]:
    """Return the ``tox.toml`` tables whose ``deps`` declare ``ops-scenario``.

    Raises :class:`~charmlint._yaml.FileLoadError` when the file is present
    but cannot be read or parsed.
    """
    return _tox_sections(_toml.load(path))


def _tox_sections(data: Any) -> list[str]:
    """Return the tox env tables in *data* whose ``deps`` declare ``ops-scenario``.

    *data* is a ``tox.toml`` document, or the ``[tool.tox]`` table of a
    ``pyproject.toml``: tox reads the same shape from either.
    """
    if not isinstance(data, dict):
        return []
    tables: dict[str, Any] = {name: data.get(name) for name in ("env_run_base", "env_pkg_base")}
    envs = data.get("env")
    if isinstance(envs, dict):
        tables.update((f"env.{name}", env) for name, env in envs.items())
    return [
        f"{name}.deps"
        for name, table in tables.items()
        if isinstance(table, dict) and _declares(table.get("deps"))
    ]


def _declares(entries: Any) -> bool:
    """Whether a list of PEP 508 requirement strings includes ``ops-scenario``."""
    if not isinstance(entries, list):
        return False
    return any(
        isinstance(entry, str) and _dependencies.requirement_name(entry) == _OPS_SCENARIO
        for entry in entries
    )


def _scenario_import_line(module: models.Module) -> int | None:
    """Return the first line of *module* that imports ``scenario``, or ``None``.

    A submodule counts (``from scenario.state import State``). A relative
    import never does: ``from . import scenario`` is the charm's own
    module.
    """
    lines: list[int] = []
    for node in module.walk(ast.Import, ast.ImportFrom):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        if any(name.partition(".")[0] == "scenario" for name in names):
            lines.append(node.lineno)
    return min(lines) if lines else None
