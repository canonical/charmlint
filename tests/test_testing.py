"""Tests for TESTING-### rules."""

import pathlib
import textwrap

import pytest

from charmlint._linter import lint
from charmlint._models import Severity
from tests.conftest import write_charmcraft_yaml

_RULE = "TESTING-003"


def _write(charm_dir: pathlib.Path, relative: str, source: str) -> pathlib.Path:
    """Write *source* to *relative* inside the charm, creating parents."""
    path = charm_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source))
    return path


def _lint_unit_test(charm_dir: pathlib.Path, source: str):
    """Lint a charm whose tests/unit/test_charm.py is *source*."""
    write_charmcraft_yaml(charm_dir, {"name": "test-charm"})
    _write(charm_dir, "tests/unit/test_charm.py", source)
    report = lint(charm_dir)
    return [d for d in report if d.rule_id == _RULE]


_HARNESS_TEST = """\
    import ops.testing

    def test_charm():
        harness = ops.testing.Harness(MyCharm)
        harness.begin()
"""


def _day_two_findings(charm_dir: pathlib.Path, files: dict[str, str]):
    """Lint a charm made of *files*, returning its TESTING-005 findings."""
    write_charmcraft_yaml(charm_dir, {"name": "test-charm"})
    for relative, source in files.items():
        _write(charm_dir, relative, source)
    return [d for d in lint(charm_dir) if d.rule_id == "TESTING-005"]


class TestUsesHarness:
    """TESTING-003 — unit tests must not use the deprecated Harness."""

    def test_attribute_spelling_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(tmp_charm, _HARNESS_TEST)
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert findings[0].path == "tests/unit/test_charm.py"
        assert findings[0].line == 4
        assert "Harness" in findings[0].message

    def test_from_import_spelling_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            from ops.testing import Harness

            def test_charm():
                harness = Harness(MyCharm)
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 4

    def test_aliased_import_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            from ops.testing import Harness as H

            def test_charm():
                harness = H(MyCharm)
            """,
        )
        assert len(findings) == 1

    def test_module_alias_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            from ops import testing

            def test_charm():
                harness = testing.Harness(MyCharm)
            """,
        )
        assert len(findings) == 1

    def test_annotation_only_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            from ops.testing import Harness

            def test_charm(harness: Harness):
                assert harness
            """,
        )
        assert len(findings) == 1

    def test_scenario_api_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            import ops.testing

            def test_charm():
                ctx = ops.testing.Context(MyCharm)
                ctx.run(ctx.on.start(), ops.testing.State())
            """,
        )
        assert not findings

    def test_unrelated_local_harness_class_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            class Harness:
                pass

            def test_charm():
                assert Harness()
            """,
        )
        assert not findings

    def test_no_unit_tests_no_diagnostic(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        report = lint(tmp_charm)
        assert _RULE not in {d.rule_id for d in report}

    def test_one_finding_per_module(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        _write(tmp_charm, "tests/unit/test_charm.py", _HARNESS_TEST)
        _write(tmp_charm, "tests/unit/test_workload.py", _HARNESS_TEST)
        report = lint(tmp_charm)
        findings = [d for d in report if d.rule_id == _RULE]
        assert {d.path for d in findings} == {
            "tests/unit/test_charm.py",
            "tests/unit/test_workload.py",
        }

    def test_repeated_use_in_one_module_reported_once(self, tmp_charm: pathlib.Path):
        findings = _lint_unit_test(
            tmp_charm,
            """\
            from ops.testing import Harness

            def test_one():
                Harness(MyCharm).begin()

            def test_two():
                Harness(MyCharm).begin()
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 4

    def test_flat_test_layout_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        _write(tmp_charm, "tests/test_charm.py", _HARNESS_TEST)
        report = lint(tmp_charm)
        findings = [d for d in report if d.rule_id == _RULE]
        assert len(findings) == 1
        assert findings[0].path == "tests/test_charm.py"

    def test_shared_conftest_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        _write(tmp_charm, "tests/conftest.py", _HARNESS_TEST)
        report = lint(tmp_charm)
        findings = [d for d in report if d.rule_id == _RULE]
        assert len(findings) == 1
        assert findings[0].path == "tests/conftest.py"

    def test_charm_source_not_scanned(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        _write(tmp_charm, "src/charm.py", _HARNESS_TEST)
        report = lint(tmp_charm)
        assert _RULE not in {d.rule_id for d in report}

    def test_vendored_library_not_scanned(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        _write(tmp_charm, "lib/charms/other/v0/thing.py", _HARNESS_TEST)
        report = lint(tmp_charm)
        assert _RULE not in {d.rule_id for d in report}

    def test_integration_tests_not_scanned(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
        _write(tmp_charm, "tests/integration/test_charm.py", _HARNESS_TEST)
        report = lint(tmp_charm)
        assert _RULE not in {d.rule_id for d in report}


def _ops_scenario_findings(charm_dir: pathlib.Path, files: dict[str, str]):
    """Lint a charm made of *files*, returning its TESTING-004 findings."""
    write_charmcraft_yaml(charm_dir, {"name": "test-charm"})
    for relative, source in files.items():
        _write(charm_dir, relative, source)
    return [d for d in lint(charm_dir) if d.rule_id == "TESTING-004"]


class TestUsesOpsScenario:
    """TESTING-004 — tests depend on ops[testing], not ops-scenario."""

    def test_import_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tests/unit/test_charm.py": """\
                import pytest
                import scenario

                def test_charm():
                    scenario.Context(MyCharm)
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert findings[0].path == "tests/unit/test_charm.py"
        assert findings[0].line == 2
        assert "ops.testing" in findings[0].message

    def test_from_submodule_import_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {"tests/unit/test_charm.py": "from scenario.state import State\n"},
        )
        assert len(findings) == 1
        assert findings[0].line == 1

    def test_function_level_import_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tests/unit/test_charm.py": """\
                def test_charm():
                    from scenario import Context
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].line == 2

    def test_one_finding_per_module_at_first_import(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tests/unit/test_charm.py": """\
                from scenario import Context

                from scenario.errors import UncaughtCharmError
                """,
                "tests/scenario/test_relations.py": "import scenario\n",
            },
        )
        assert {(d.path, d.line) for d in findings} == {
            ("tests/unit/test_charm.py", 1),
            ("tests/scenario/test_relations.py", 1),
        }

    def test_ops_testing_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tests/unit/test_charm.py": """\
                import ops.testing
                from ops import testing
                from ops.testing import Context, State
                """
            },
        )
        assert not findings

    def test_similarly_named_module_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tests/unit/test_charm.py": """\
                import scenarios
                from my_scenario import thing
                from . import scenario
                from .scenario import helper
                """
            },
        )
        assert not findings

    def test_charm_source_and_integration_tests_not_scanned(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "src/charm.py": "import scenario\n",
                "tests/integration/test_charm.py": "import scenario\n",
            },
        )
        assert not findings

    def test_pyproject_declarations_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "pyproject.toml": """\
                [project]
                dependencies = ["ops>=2.17"]

                [project.optional-dependencies]
                dev = ["pytest", "ops-scenario>=7"]

                [dependency-groups]
                unit = ["Ops_Scenario"]
                lint = ["ops[testing]"]
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].path == "pyproject.toml"
        assert findings[0].line is None
        assert "`project.optional-dependencies.dev`" in findings[0].message
        assert "`dependency-groups.unit`" in findings[0].message
        assert "lint" not in findings[0].message

    def test_poetry_declaration_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "pyproject.toml": """\
                [tool.poetry.group.unit.dependencies]
                ops-scenario = "^7.0"
                """
            },
        )
        assert len(findings) == 1
        assert "`tool.poetry.group.unit.dependencies`" in findings[0].message

    @pytest.mark.parametrize(
        ("pyproject", "section"),
        [
            ('[project]\ndependencies = ["ops-scenario"]\n', "project.dependencies"),
            (
                '[tool.poetry.dev-dependencies]\nops_scenario = "*"\n',
                "tool.poetry.dev-dependencies",
            ),
            (
                '[tool.poetry.dependencies]\n"Ops.Scenario" = "^7"\n',
                "tool.poetry.dependencies",
            ),
        ],
    )
    def test_pyproject_layout_flagged(self, tmp_charm: pathlib.Path, pyproject: str, section: str):
        findings = _ops_scenario_findings(tmp_charm, {"pyproject.toml": pyproject})
        assert len(findings) == 1
        assert f"`{section}`" in findings[0].message

    def test_pyproject_without_it_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "pyproject.toml": """\
                [project]
                dependencies = ["ops>=2.17", "ops-scenario-helpers"]

                [dependency-groups]
                unit = ["ops[testing]>=2.17", {include-group = "lint"}]
                lint = ["pytest-scenario"]

                [tool.poetry.group.unit.dependencies]
                ops = {version = "^2.17", extras = ["testing"]}
                """
            },
        )
        assert not findings

    def test_requirements_file_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-dev.txt": """\
                # unit test dependencies
                pytest
                ops-scenario==6.1.7  # for the state-transition tests
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].path == "requirements-dev.txt"
        assert findings[0].line == 3

    def test_requirements_in_file_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm, {"test-requirements.in": "pytest\nops-scenario\n"}
        )
        assert [(d.path, d.line) for d in findings] == [("test-requirements.in", 2)]

    def test_tests_requirements_file_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements.txt": "ops\n",
                "tests/requirements.txt": "pytest\nops-scenario\n",
            },
        )
        assert [(d.path, d.line) for d in findings] == [("tests/requirements.txt", 2)]

    def test_compiled_requirements_file_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-unit.txt": """\
                # This file was autogenerated by uv via the following command:
                #    uv pip compile pyproject.toml --group=unit
                ops==2.17.0
                    # via ops-scenario
                ops-scenario==7.0.5
                    # via ops
                """
            },
        )
        assert not findings

    def test_requirements_include_followed(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-dev.txt": "-r test-deps/unit.txt\n",
                "test-deps/unit.txt": "pytest\nops-scenario\n",
            },
        )
        assert [(d.path, d.line) for d in findings] == [("test-deps/unit.txt", 2)]

    def test_compiled_include_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-dev.txt": "-r locks/unit.txt\n",
                "locks/unit.txt": """\
                # This file was autogenerated by uv via the following command:
                #    uv pip compile pyproject.toml --group=unit
                ops-scenario==7.0.5
                """,
            },
        )
        assert not findings

    @pytest.mark.parametrize(
        "text",
        [
            "pytest\nops-scenario \\\n    ==7.0.5\n",
            "pytest\n-e git+https://github.com/canonical/ops-scenario#egg=ops-scenario\n",
        ],
    )
    def test_requirements_continuation_and_editable_flagged(
        self, tmp_charm: pathlib.Path, text: str
    ):
        findings = _ops_scenario_findings(tmp_charm, {"requirements-dev.txt": text})
        assert [(d.path, d.line) for d in findings] == [("requirements-dev.txt", 2)]

    def test_globbed_and_included_file_reported_once(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-dev.txt": "-r tests/requirements.txt\n",
                "tests/requirements.txt": "ops-scenario\n",
            },
        )
        assert [(d.path, d.line) for d in findings] == [("tests/requirements.txt", 1)]

    def test_including_file_that_also_declares_is_reported(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-dev.txt": "-r tests/requirements.txt\nops-scenario<8\n",
                "tests/requirements.txt": "ops-scenario\n",
            },
        )
        assert [(d.path, d.line) for d in findings] == [
            ("tests/requirements.txt", 1),
            ("requirements-dev.txt", 2),
        ]

    def test_tox_ini_deps_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tox.ini": """\
                [testenv:lint]
                ; ops-scenario
                commands = pip install ops-scenario

                [testenv:unit]
                deps =
                    pytest
                    # ops-scenario
                    unit: ops-scenario==7.0  # factor-conditional
                commands = pytest
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].path == "tox.ini"
        assert findings[0].line == 9

    def test_tox_ini_single_line_deps_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {"tox.ini": "[testenv:unit]\ndeps = ops-scenario\n"},
        )
        assert [d.line for d in findings] == [2]

    def test_tox_ini_colon_delimited_deps_flagged(self, tmp_charm: pathlib.Path):
        # configparser takes ``:`` as a key delimiter as well as ``=``.
        findings = _ops_scenario_findings(
            tmp_charm,
            {"tox.ini": "[testenv:unit]\ndeps:\n    pytest\n    ops-scenario\n"},
        )
        assert [d.line for d in findings] == [4]

    def test_tox_ini_colon_delimited_single_line_deps_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {"tox.ini": "[testenv:unit]\ndeps: unit: ops-scenario\n"},
        )
        assert [d.line for d in findings] == [2]

    def test_tox_ini_other_keys_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {"tox.ini": "[testenv:unit]\nsetenv =\n    ops-scenario=1\ndeps = pytest\n"},
        )
        assert not findings

    def test_tox_ini_colon_without_space_is_not_a_factor(self, tmp_charm: pathlib.Path):
        # tox passes ``unit:ops-scenario`` to the installer whole, so the
        # requirement it names is ``unit``, not ``ops-scenario``.
        findings = _ops_scenario_findings(
            tmp_charm, {"tox.ini": "[testenv:unit]\ndeps = unit:ops-scenario\n"}
        )
        assert not findings

    def test_tox_toml_deps_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "tox.toml": """\
                [env_run_base]
                deps = ["pytest"]

                [env.unit]
                deps = ["pytest", "ops-scenario==8.8.0", "-r requirements.txt"]
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].path == "tox.toml"
        assert "`env.unit.deps`" in findings[0].message

    def test_tox_toml_env_run_base_flagged(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm, {"tox.toml": '[env_run_base]\ndeps = ["ops-scenario"]\n'}
        )
        assert len(findings) == 1
        assert "`env_run_base.deps`" in findings[0].message

    def test_tox_in_pyproject_flagged(self, tmp_charm: pathlib.Path):
        # tox reads [tool.tox] in pyproject.toml the same way as tox.toml.
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "pyproject.toml": """\
                [project]
                name = "my-charm"
                dependencies = ["ops"]

                [tool.tox.env.unit]
                deps = ["pytest", "ops-scenario"]
                """
            },
        )
        assert len(findings) == 1
        assert findings[0].path == "pyproject.toml"
        assert "`tool.tox.env.unit.deps`" in findings[0].message

    def test_broken_tox_toml_reported(self, tmp_charm: pathlib.Path):
        # Saying nothing would look like a tox.toml that was checked and
        # found clean.
        findings = _ops_scenario_findings(tmp_charm, {"tox.toml": "[env.unit\n"})
        assert len(findings) == 1
        assert findings[0].path == "tox.toml"
        assert "not checked" in findings[0].message

    def test_declaration_and_import_both_reported(self, tmp_charm: pathlib.Path):
        findings = _ops_scenario_findings(
            tmp_charm,
            {
                "requirements-dev.txt": "ops-scenario\n",
                "tests/unit/test_charm.py": "import scenario\n",
            },
        )
        assert {d.path for d in findings} == {"requirements-dev.txt", "tests/unit/test_charm.py"}


_JUBILANT_DEPLOY_ONLY = """\
import jubilant


def test_deploy(juju: jubilant.Juju, charm_path):
    juju.deploy(charm_path, app="test-charm")
    juju.wait(jubilant.all_active)
"""

_LIBJUJU_DEPLOY_ONLY = """\
import pytest


@pytest.mark.abort_on_fail
async def test_build_and_deploy(ops_test):
    charm = await ops_test.build_charm(".")
    await ops_test.model.deploy(charm, application_name="test-charm")
    await ops_test.model.wait_for_idle(apps=["test-charm"], status="active")
"""


class TestNoDayTwoIntegrationTests:
    """TESTING-005 — integration suites must exercise a day-two operation."""

    def test_jubilant_deploy_only_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm, {"tests/integration/test_charm.py": _JUBILANT_DEPLOY_ONLY}
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert findings[0].path == "tests/integration/test_charm.py"
        assert "day-two" in " ".join([findings[0].message, findings[0].fix_hint or ""])

    def test_relations_and_config_still_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": """\
                def test_relate(juju):
                    juju.integrate("test-charm", "database")
                    juju.config("test-charm", {"log-level": "debug"})
                """,
            },
        )
        assert len(findings) == 1
        assert "only deploy" not in findings[0].message

    def test_action_on_another_charm_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_ingress.py": """\
                import jubilant


                def test_ingress(juju: jubilant.Juju):
                    juju.run("traefik/0", "show-external-endpoints")
                """,
            },
        )
        assert not findings

    def test_libjuju_deploy_only_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm, {"tests/integration/test_charm.py": _LIBJUJU_DEPLOY_ONLY}
        )
        assert len(findings) == 1

    def test_helper_outside_integration_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": """\
                from tests.integration.helpers import scale_up


                def test_deploy_and_scale():
                    scale_up()
                """,
                "src/helpers.py": """\
                async def scale_up(ops_test):
                    await ops_test.model.applications["test-charm"].add_unit()
                """,
            },
        )
        assert len(findings) == 1

    def test_no_integration_tests_no_diagnostic(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm, {"tests/unit/test_charm.py": "def test_x(): pass\n"}
        )
        assert not findings

    def test_scale_up_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": _JUBILANT_DEPLOY_ONLY,
                "tests/integration/test_scale.py": """\
                def test_scale(juju):
                    juju.add_unit("test-charm")
                """,
            },
        )
        assert not findings

    def test_destroy_units_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_ha.py": """\
                async def test_ha(ops_test):
                    await ops_test.model.applications[APP].destroy_units("test-charm/1")
                """,
            },
        )
        assert not findings

    def test_remove_application_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_teardown.py": """\
                async def test_remove(ops_test):
                    await ops_test.model.remove_application("test-charm")
                """,
            },
        )
        assert not findings

    def test_refresh_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_upgrade.py": """\
                async def test_upgrade(ops_test):
                    await ops_test.model.applications[APP].refresh(charm_path)
                """,
            },
        )
        assert not findings

    def test_run_action_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_action.py": """\
                async def test_action(ops_test):
                    unit = ops_test.model.units["test-charm/0"]
                    action = await unit.run_action("snapshot")
                    await action.wait()
                """,
            },
        )
        assert not findings

    def test_jubilant_run_action_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_action.py": """\
                import jubilant


                def test_action(juju: jubilant.Juju):
                    juju.run("test-charm/0", "snapshot")
                """,
            },
        )
        assert not findings

    def test_helper_module_under_integration_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": """\
                import jubilant

                from integration.helpers import refresh


                def test_refresh(juju: jubilant.Juju, charm_path):
                    refresh(juju, charm_path)
                """,
                "tests/integration/helpers/helpers.py": """\
                def refresh(juju, charm_path):
                    juju.refresh("test-charm", path=charm_path)
                """,
            },
        )
        assert not findings

    def test_bare_run_without_jubilant_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": """\
                def test_run(client):
                    client.run("test-charm/0", "snapshot")
                """,
            },
        )
        assert len(findings) == 1

    @pytest.mark.parametrize(
        "call",
        [
            'await ops_test.juju("scale-application", "test-charm", 2)',
            'await ops_test.juju("remove-application", "test-charm")',
            'juju.cli("add-unit", "test-charm")',
            'juju.cli("run", "test-charm/0", "snapshot")',
            'await ops_test.juju("run-action", "test-charm/0", "snapshot")',
            'await ops_test.juju("upgrade-charm", "test-charm", "--path", charm)',
            'await ops_test.run("juju", "run", "test-charm/0", "snapshot")',
        ],
    )
    def test_cli_day_two_not_flagged(self, tmp_charm: pathlib.Path, call: str):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": f"async def test_it(ops_test, juju):\n    {call}\n"
            },
        )
        assert not findings

    def test_cli_other_command_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": """\
                async def test_status(ops_test):
                    await ops_test.juju("status", "--format", "json")
                """,
            },
        )
        assert len(findings) == 1

    def test_application_scale_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_scale.py": """\
                async def test_scale(ops_test):
                    await ops_test.model.applications[APP].scale(3)
                """,
            },
        )
        assert not findings

    @pytest.mark.parametrize(
        "call",
        [
            "await app.add_units(count=2)",
            'await app.destroy_unit("test-charm/1")',
            "await app.upgrade_charm(path=charm)",
            "await app.local_refresh(path=charm)",
        ],
    )
    def test_libjuju_spellings_not_flagged(self, tmp_charm: pathlib.Path, call: str):
        findings = _day_two_findings(
            tmp_charm,
            {"tests/integration/test_charm.py": f"async def test_it(app, charm):\n    {call}\n"},
        )
        assert not findings

    def test_jubilant_run_on_other_name_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_action.py": """\
                import jubilant


                def test_action(model: jubilant.Juju):
                    model.run("test-charm/0", "snapshot")
                """,
            },
        )
        assert not findings

    def test_single_argument_run_with_jubilant_flagged(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/test_charm.py": """\
                import subprocess

                import jubilant


                def test_deploy(juju: jubilant.Juju, charm_path):
                    juju.deploy(charm_path)
                    subprocess.run(["juju", "status"], check=True)
                """,
            },
        )
        assert len(findings) == 1

    def test_one_finding_per_suite_at_first_module(self, tmp_charm: pathlib.Path):
        findings = _day_two_findings(
            tmp_charm,
            {
                "tests/integration/conftest.py": "import pytest\n",
                "tests/integration/test_charm.py": _JUBILANT_DEPLOY_ONLY,
            },
        )
        assert [d.path for d in findings] == ["tests/integration/conftest.py"]
