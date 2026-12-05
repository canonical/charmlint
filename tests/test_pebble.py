"""Tests for PEBBLE-### rules."""

import pathlib
import textwrap
from typing import Any

import pytest

from charmlint._linter import lint
from charmlint._models import Severity
from tests.conftest import write_charm_source, write_charmcraft_yaml


def _lint_source(charm_dir: pathlib.Path, source: str):
    """Lint a charm whose src/charm.py is *source*, returning PEBBLE-005 findings."""
    write_charmcraft_yaml(charm_dir, {"name": "test"})
    write_charm_source(charm_dir, textwrap.dedent(source))
    report = lint(charm_dir)
    return [d for d in report if d.rule_id == "PEBBLE-005"]


def _layer(environment: str) -> str:
    """A charm source defining a Pebble layer with the given environment body.

    *environment* is the dict body alone, written without indentation; it
    is indented here to the depth the layer needs.
    """
    body = textwrap.indent(textwrap.dedent(environment), " " * 24)
    return f"""\
        import ops

        class C(ops.CharmBase):
            @property
            def _pebble_layer(self):
                return ops.pebble.Layer({{
                    "summary": "workload",
                    "services": {{
                        "workload": {{
                            "override": "replace",
                            "command": "/bin/workload",
                            "environment": {{
{body}
                            }},
                        }},
                    }},
                }})
    """


class TestPebbleEnvNonString:
    """PEBBLE-005 — environment values in a Pebble layer must be strings."""

    def test_none_value_flagged_as_warning(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _layer('"PROXY": None,'))
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert "set but empty rather than absent" in findings[0].message
        assert "will not match the plan Pebble returns" in findings[0].message
        assert "PROXY" in findings[0].message
        assert findings[0].path is not None
        assert findings[0].line is not None

    def test_bool_value_flagged_as_info(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _layer('"DEBUG": True,'))
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        assert "DEBUG" in findings[0].message
        assert "'true'" in findings[0].message
        assert "some workloads expect '1'" in findings[0].message
        assert "will not match the plan Pebble returns" in findings[0].message

    def test_int_value_flagged_as_info(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _layer('"PORT": 8080,'))
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        assert "PORT" in findings[0].message
        assert "will not match the plan Pebble returns" in findings[0].message

    def test_float_value_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _layer('"RATIO": 0.5,'))
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO

    def test_string_values_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _layer('"PORT": "8080",\n"DEBUG": "true",\n"EMPTY": "",'),
        )
        assert findings == []

    def test_computed_values_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _layer(
                '"PORT": str(self.config["port"]),\n'
                '"URL": f"http://{self.hostname}",\n'
                '"MODE": MODE,\n'
                '"OPT": self.config.get("opt"),'
            ),
        )
        assert findings == []

    def test_dict_unpacking_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _layer("**self._base_env,"))
        assert findings == []

    def test_multiple_values_each_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _layer('"PROXY": None,\n"DEBUG": False,\n"OK": "yes",'),
        )
        assert len(findings) == 2
        assert {d.severity for d in findings} == {Severity.WARNING, Severity.INFO}
        assert findings[0].line != findings[1].line

    def test_add_layer_call_form_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _reconcile(self, container):
                        container.add_layer(
                            "workload",
                            {
                                "services": {
                                    "workload": {
                                        "command": "/bin/workload",
                                        "environment": {"PROXY": None},
                                    },
                                },
                            },
                            combine=True,
                        )
            """,
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING

    def test_service_dict_built_separately_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        service = {
                            "override": "replace",
                            "command": "/bin/workload",
                            "environment": {"TRACING_ENABLED": False},
                        }
                        return ops.pebble.Layer({"services": {"workload": service}})
            """,
        )
        assert len(findings) == 1
        assert "TRACING_ENABLED" in findings[0].message

    def test_service_reported_once_when_nested_and_marked(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _layer('"PROXY": None,'))
        assert len(findings) == 1

    def test_exec_check_environment_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.Layer({
                            "checks": {
                                "up": {
                                    "override": "replace",
                                    "exec": {
                                        "command": "/bin/check",
                                        "environment": {"VERBOSE": True},
                                    },
                                },
                            },
                        })
            """,
        )
        assert len(findings) == 1
        assert "VERBOSE" in findings[0].message
        assert findings[0].severity == Severity.INFO

    def test_environment_outside_a_layer_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _run(self):
                        return subprocess.run(["x"], environment={"DEBUG": True})
            """,
        )
        assert findings == []

    def test_non_string_service_environment_key_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _layer("VAR_NAME: 1,"),
        )
        assert len(findings) == 1
        assert "an environment variable" in findings[0].message

    def test_vendored_lib_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        lib_dir = tmp_charm / "lib" / "charms" / "someone" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                LAYER = {
                    "services": {
                        "workload": {"environment": {"PROXY": None}},
                    },
                }
            """)
        )
        report = lint(tmp_charm)
        assert "PEBBLE-005" not in {d.rule_id for d in report}

    def test_own_published_lib_checked(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "my-charm"})
        lib_dir = tmp_charm / "lib" / "charms" / "my_charm" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                LAYER = {
                    "services": {
                        "workload": {"environment": {"PROXY": None}},
                    },
                }
            """)
        )
        report = lint(tmp_charm)
        findings = [d for d in report if d.rule_id == "PEBBLE-005"]
        assert len(findings) == 1
        assert findings[0].path == "lib/charms/my_charm/v0/helper.py"

    def test_syntax_error_is_fatal(self, tmp_charm: pathlib.Path):
        """A source that does not parse is reported by the core, not skipped here."""
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "def broken(:\n")
        assert [d.rule_id for d in lint(tmp_charm)] == ["FATAL"]


def _lint_check_level(charm_dir: pathlib.Path, source: str, filename: str = "charm.py"):
    """Lint a charm with *source* in src/, returning PEBBLE-006 findings."""
    write_charmcraft_yaml(charm_dir, {"name": "test"})
    write_charm_source(charm_dir, textwrap.dedent(source), filename)
    report = lint(charm_dir)
    return [d for d in report if d.rule_id == "PEBBLE-006"]


def _check_layer(check: str, imports: str = "import ops") -> str:
    """A charm source defining a Pebble layer with one check, *check* being its body."""
    body = textwrap.indent(textwrap.dedent(check), " " * 28)
    return f"""\
        {imports}

        class C(ops.CharmBase):
            @property
            def _pebble_layer(self):
                return ops.pebble.Layer({{
                    "checks": {{
                        "up": {{
{body}
                        }},
                    }},
                }})
    """


class TestPebbleCheckLevelAlive:
    """PEBBLE-006 — a Pebble check with level 'alive'."""

    def test_alive_string_flagged(self, tmp_charm: pathlib.Path):
        source = _check_layer(
            '"override": "replace",\n"level": "alive",\n"http": {"url": "http://localhost:8080/"},'
        )
        findings = _lint_check_level(tmp_charm, source)
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        assert findings[0].path == "src/charm.py"
        level_line = next(i for i, line in enumerate(source.splitlines(), 1) if '"level"' in line)
        assert findings[0].line == level_line

    def test_check_level_enum_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": ops.pebble.CheckLevel.ALIVE,\n"tcp": {"port": 8080},'),
        )
        assert len(findings) == 1

    def test_check_level_enum_imported_from_pebble_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer(
                '"level": CheckLevel.ALIVE.value,\n"exec": {"command": "/bin/check"},',
                imports="import ops\n        from ops.pebble import CheckLevel",
            ),
        )
        assert len(findings) == 1

    def test_check_level_enum_via_pebble_module_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer(
                '"level": pebble.CheckLevel.ALIVE,\n"tcp": {"port": 8080},',
                imports="import ops\n        from ops import pebble",
            ),
        )
        assert len(findings) == 1

    def test_check_level_constructor_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": ops.pebble.CheckLevel("alive"),\n"tcp": {"port": 8080},'),
        )
        assert len(findings) == 1

    def test_check_level_constructor_ready_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": ops.pebble.CheckLevel("ready"),\n"tcp": {"port": 8080},'),
        )
        assert findings == []

    def test_unimported_check_level_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": CheckLevel.ALIVE,\n"tcp": {"port": 8080},'),
        )
        assert findings == []

    def test_other_check_level_enum_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer(
                '"level": CheckLevel.ALIVE,\n"tcp": {"port": 8080},',
                imports="import ops\n        from monitoring import CheckLevel",
            ),
        )
        assert findings == []

    def test_check_dict_keywords_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops
                from ops.pebble import CheckDict, HttpDict

                class C(ops.CharmBase):
                    def _checks(self):
                        return {
                            "up": CheckDict(
                                override="replace",
                                level="alive",
                                http=HttpDict(url="http://localhost:8080/"),
                            ),
                        }
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 9

    def test_dict_call_keywords_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                CHECK = dict(level=ops.pebble.CheckLevel.ALIVE, exec={"command": "/bin/check"})
            """,
        )
        assert len(findings) == 1

    def test_check_dict_keywords_without_level_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                from ops.pebble import CheckDict

                CHECK = CheckDict(override="replace", tcp={"port": 8080})
            """,
        )
        assert findings == []

    def test_check_built_separately_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        check = {"level": "alive", "http": {"url": "http://localhost/"}}
                        return ops.pebble.Layer({"checks": {"up": check}})
            """,
        )
        assert len(findings) == 1

    def test_module_beside_charm_py_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            'CHECKS = {"up": {"level": "alive", "tcp": {"port": 80}}}\n',
            filename="services.py",
        )
        assert len(findings) == 1
        assert findings[0].path == "src/services.py"

    def test_ready_level_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": "ready",\n"http": {"url": "http://localhost:8080/"},'),
        )
        assert findings == []

    def test_no_level_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"override": "replace",\n"http": {"url": "http://localhost:8080/"},'),
        )
        assert findings == []

    def test_computed_level_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": self._level,\n"http": {"url": "http://localhost:8080/"},'),
        )
        assert findings == []

    def test_check_kind_unpacked_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.Layer({
                            "checks": {
                                "up": {"override": "replace", "level": "alive", **self._probe()},
                            },
                        })
            """,
        )
        assert len(findings) == 1

    def test_check_kind_added_later_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        check = {"override": "replace", "level": "alive"}
                        check["http"] = {"url": "http://localhost/"}
                        return ops.pebble.Layer({"checks": {"up": check}})
            """,
        )
        assert len(findings) == 1

    def test_check_under_checks_with_kind_reported_once(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            _check_layer('"level": "alive",\n"tcp": {"port": 8080},'),
        )
        assert len(findings) == 1

    def test_yaml_string_layer_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                LAYER = ops.pebble.Layer(\"\"\"
                checks:
                  up:
                    override: replace
                    level: alive
                    tcp:
                      port: 80
                \"\"\")

                class C(ops.CharmBase):
                    pass
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 7

    def test_yaml_string_add_layer_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _on_start(self, event):
                        container = self.unit.get_container("web")
                        container.add_layer("web", layer=\"\"\"
                services:
                  web:
                    command: /bin/web
                checks:
                  up:
                    level: alive
                    http:
                      url: http://localhost/
                \"\"\", combine=True)
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 12

    def test_yaml_string_ready_level_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                LAYER = ops.pebble.Layer(\"\"\"
                checks:
                  up:
                    level: ready
                    tcp:
                      port: 80
                \"\"\")

                class C(ops.CharmBase):
                    pass
            """,
        )
        assert findings == []

    def test_yaml_string_unparseable_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                LAYER = ops.pebble.Layer("checks: [unterminated")

                class C(ops.CharmBase):
                    pass
            """,
        )
        assert findings == []

    def test_level_outside_a_check_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                STATES = {"level": "alive", "message": "ok"}

                class C(ops.CharmBase):
                    pass
            """,
        )
        assert findings == []

    def test_querying_alive_checks_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_check_level(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _healthy(self, container):
                        checks = container.get_checks(level=ops.pebble.CheckLevel.ALIVE)
                        return all(c.status == "up" for c in checks.values())
            """,
        )
        assert findings == []

    def test_layer_in_tests_not_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n")
        (tmp_charm / "tests" / "unit").mkdir(parents=True)
        (tmp_charm / "tests" / "unit" / "test_charm.py").write_text(
            textwrap.dedent(_check_layer('"level": "alive",\n"http": {"url": "http://x/"},'))
        )
        assert [d for d in lint(tmp_charm) if d.rule_id == "PEBBLE-006"] == []


_CONTAINERS: dict[str, Any] = {"workload": {"resource": "workload-image"}}
_PEBBLE_RULES = frozenset({"PEBBLE-007", "PEBBLE-008"})


def _lint_pebble(charm_dir: pathlib.Path, source: str, *, containers: bool = True):
    """Lint a charm whose src/charm.py is *source*, returning the Pebble findings."""
    metadata: dict[str, Any] = {"name": "test"}
    if containers:
        metadata["containers"] = _CONTAINERS
    write_charmcraft_yaml(charm_dir, metadata)
    write_charm_source(charm_dir, textwrap.dedent(source))
    report = lint(charm_dir)
    # FEATURES-004 fires on every charm here — none of them declare
    # `assumes` — so the Pebble rules are picked out by ID.
    return [d for d in report if d.rule_id in _PEBBLE_RULES]


_LAYER_NO_CHECKS = """\
    import ops

    class C(ops.CharmBase):
        @property
        def _pebble_layer(self):
            return ops.pebble.Layer({
                "summary": "workload",
                "services": {
                    "workload": {"override": "replace", "command": "/bin/workload"},
                },
            })
"""

_LAYER_CHECKS = """\
    import ops

    class C(ops.CharmBase):
        @property
        def _pebble_layer(self):
            return ops.pebble.Layer({
                "summary": "workload",
                "services": {
                    "workload": {"override": "replace", "command": "/bin/workload"},
                },
                "checks": {
                    "up": {
                        "override": "replace",
                        "level": "alive",
                        "http": {"url": "http://localhost:8080/health"},
                    },
                },
            })
"""


class TestMissingPebbleChecks:
    """PEBBLE-007 — a charm with containers should define Pebble checks."""

    def test_containers_without_checks_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(tmp_charm, _LAYER_NO_CHECKS)
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]
        assert findings[0].severity == Severity.INFO
        assert findings[0].path == "src/charm.py"
        assert findings[0].line is not None

    def test_checks_defined_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(tmp_charm, _LAYER_CHECKS)
        assert "PEBBLE-007" not in {d.rule_id for d in findings}

    def test_no_containers_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(tmp_charm, _LAYER_NO_CHECKS, containers=False)
        assert findings == []

    def test_check_api_call_suppresses(self, tmp_charm: pathlib.Path):
        """A charm driving checks at runtime has them, wherever they came from."""
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _healthy(self, container):
                        return all(
                            c.status == ops.pebble.CheckStatus.UP
                            for c in container.get_checks().values()
                        )
            """,
        )
        assert findings == []

    def test_check_api_on_other_receiver_does_not_suppress(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_NO_CHECKS
            + "\n        def _registered(self):\n"
            + "            return self._registry.get_checks()\n",
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]

    def test_check_api_on_unreadable_receiver_suppresses(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_NO_CHECKS
            + "\n        def _checks(self):\n"
            + "            return self.unit.get_container('workload').get_checks()\n",
        )
        assert findings == []

    def test_services_only_mapping_from_elsewhere_not_flagged(self, tmp_charm: pathlib.Path):
        """With nothing but ``services``, a value that can't be read isn't a layer."""
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _spec(self):
                        return {"services": self._services()}
            """,
        )
        assert findings == []

    def test_kubernetes_service_spec_not_flagged(self, tmp_charm: pathlib.Path):
        """A Kubernetes Service spec has ``services`` too, but no Pebble service keys."""
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _on_start(self, event):
                        self.unit.get_container("workload").replan()

                    def _service_patch(self):
                        return {"services": {"web": {"port": 8080, "targetPort": 8080}}}
            """,
        )
        assert findings == []

    def test_services_only_layer_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return {"services": {"web": {"override": "replace", "command": "web"}}}
            """,
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]

    def test_yaml_layer_anchored_on_services_key(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            '''\
                import ops

                LAYER = """
                summary: workload
                services:
                  workload:
                    override: replace
                    command: /bin/workload
                """
            ''',
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]
        assert findings[0].line == 5

    def test_yaml_layer_checks_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            '''\
                import ops

                LAYER = """
                summary: workload
                services:
                  workload:
                    override: replace
                    command: /bin/workload
                checks:
                  up:
                    override: replace
                    http:
                      url: http://localhost:8080/health
                """

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.Layer(LAYER)
            ''',
        )
        assert "PEBBLE-007" not in {d.rule_id for d in findings}

    def test_fstring_yaml_layer_checks_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            '''\
                import ops

                class C(ops.CharmBase):
                    def _layer(self, port):
                        return ops.pebble.Layer(f"""
                summary: workload
                services:
                  workload:
                    override: replace
                    command: /bin/workload
                checks:
                  up:
                    override: replace
                    http:
                      url: http://localhost:{port}/health
                """)
            ''',
        )
        assert "PEBBLE-007" not in {d.rule_id for d in findings}

    def test_empty_checks_mapping_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.Layer({
                            "services": {"workload": {"command": "/bin/workload"}},
                            "checks": {},
                        })
            """,
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]

    def test_unrelated_checks_key_does_not_suppress(self, tmp_charm: pathlib.Path):
        """A dict that merely has a ``checks`` key is not a Pebble layer."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_NO_CHECKS
            + """\

    def _report(self):
        return [
            {"checks": {"tls": True, "dns": False}},
            {"checks": self._results()},
        ]
""",
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]

    def test_observed_check_failed_suppresses(self, tmp_charm: pathlib.Path):
        """A charm handling check failures has checks, wherever they are defined."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_NO_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        self.framework.observe(
            self.on.workload_pebble_check_failed, self._on_check_failed
        )

    def _on_check_failed(self, event):
        pass
""",
        )
        assert findings == []

    def test_no_layer_in_charm_source_not_flagged(self, tmp_charm: pathlib.Path):
        """A workload whose plan comes from the rock has checks we cannot see."""
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _reconcile(self, container):
                        container.replan()
            """,
        )
        assert findings == []

    def test_readiness_check_handed_to_a_helper_suppresses(self, tmp_charm: pathlib.Path):
        """A helper given a readiness check endpoint adds the check itself."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_NO_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        self.worker = Worker(
            charm=self,
            pebble_layer=self._pebble_layer,
            readiness_check_endpoint="http://localhost:8080/ready",
        )
""",
        )
        assert findings == []

    @pytest.mark.parametrize(
        ("import_line", "constructor"),
        [
            ("import ops", "ops.pebble.CheckDict"),
            ("from ops import pebble", "pebble.CheckDict"),
            ("from ops.pebble import CheckDict", "CheckDict"),
        ],
    )
    def test_check_dict_constructor_marks_checks(
        self, tmp_charm: pathlib.Path, import_line: str, constructor: str
    ):
        """Checks built by the typed-dict constructor are checks, however it is imported."""
        findings = _lint_pebble(
            tmp_charm,
            f"""\
                import ops
                {import_line}

                class C(ops.CharmBase):
                    def _layer(self):
                        return {{"services": {{"workload": {{"command": "/bin/workload"}}}}}}

                    def _checks(self):
                        return {{"checks": {{"up": {constructor}(override="replace")}}}}
            """,
        )
        assert "PEBBLE-007" not in {d.rule_id for d in findings}

    @pytest.mark.parametrize(
        ("import_line", "constructor"),
        [
            ("import ops", "ops.pebble.LayerDict"),
            ("from ops import pebble", "pebble.LayerDict"),
            ("from ops.pebble import LayerDict", "LayerDict"),
        ],
    )
    def test_layer_dict_constructor_is_a_layer(
        self, tmp_charm: pathlib.Path, import_line: str, constructor: str
    ):
        """``LayerDict(services=...)`` is a layer with nothing else to mark it as one."""
        findings = _lint_pebble(
            tmp_charm,
            f"""\
                import ops
                {import_line}

                class C(ops.CharmBase):
                    def _layer(self):
                        return {constructor}(services=self._services(), checks=self._checks())
            """,
        )
        assert findings == []
        findings = _lint_pebble(
            tmp_charm,
            f"""\
                import ops
                {import_line}

                class C(ops.CharmBase):
                    def _layer(self):
                        return {constructor}(services={{"workload": {{"image": "x"}}}})
            """,
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]

    def test_layer_dict_keyword_form_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.LayerDict(
                            summary="workload",
                            services={
                                "workload": {
                                    "override": "replace",
                                    "command": "/bin/workload",
                                },
                            },
                        )
            """,
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-007"]

    def test_checks_keyword_form_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.LayerDict(
                            services={
                                "workload": {
                                    "override": "replace",
                                    "command": "/bin/workload",
                                },
                            },
                            checks=self._checks(),
                        )
            """,
        )
        assert findings == []

    def test_vendored_lib_checks_do_not_count(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_LAYER_NO_CHECKS))
        lib_dir = tmp_charm / "lib" / "charms" / "someone" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                LAYER = {
                    "services": {"workload": {"command": "/bin/workload"}},
                    "checks": {"up": {"override": "replace", "tcp": {"port": 8080}}},
                }
            """)
        )
        report = lint(tmp_charm)
        assert "PEBBLE-007" in {d.rule_id for d in report}

    def test_own_published_lib_checks_count(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "my-charm", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_LAYER_NO_CHECKS))
        lib_dir = tmp_charm / "lib" / "charms" / "my_charm" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                LAYER = {
                    "services": {"workload": {"command": "/bin/workload"}},
                    "checks": {"up": {"override": "replace", "tcp": {"port": 8080}}},
                }
            """)
        )
        report = lint(tmp_charm)
        findings = [d for d in report if d.rule_id in _PEBBLE_RULES]
        assert [d.rule_id for d in findings] == ["PEBBLE-008"]
        assert findings[0].path == "lib/charms/my_charm/v0/helper.py"


class TestUnhandledPebbleCheckFailure:
    """PEBBLE-008 — a defined check needs something that responds to failure."""

    def test_checks_without_handler_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(tmp_charm, _LAYER_CHECKS)
        assert [d.rule_id for d in findings] == ["PEBBLE-008"]
        assert findings[0].severity == Severity.WARNING
        assert findings[0].path == "src/charm.py"
        assert findings[0].line is not None

    def test_no_checks_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(tmp_charm, _LAYER_NO_CHECKS)
        assert "PEBBLE-008" not in {d.rule_id for d in findings}

    def test_observer_suppresses(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        self.framework.observe(
            self.on.workload_pebble_check_failed, self._on_check_failed
        )

    def _on_check_failed(self, event):
        self.unit.status = ops.BlockedStatus("workload unhealthy")
""",
        )
        assert findings == []

    def test_subscript_observer_suppresses(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        self.framework.observe(
            self.on["workload"].pebble_check_failed, self._on_check_failed
        )

    def _on_check_failed(self, event):
        pass
""",
        )
        assert findings == []

    def test_unresolved_observer_suppresses(self, tmp_charm: pathlib.Path):
        """An observe call the matchers cannot read might be the one wanted."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        for name in self.meta.containers:
            self.framework.observe(self.on[name].pebble_check_failed, self._failed)

    def _failed(self, event):
        pass
""",
        )
        assert findings == []

    def test_opaque_observe_helper_suppresses(self, tmp_charm: pathlib.Path):
        """A helper that observes a list of events may be handed this one."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        observe_events(self, ALL_EVENTS, self._reconcile)

    def _reconcile(self, event):
        pass
""",
        )
        assert findings == []

    def test_framework_base_class_suppresses(self, tmp_charm: pathlib.Path):
        """A framework base class may observe the event on the charm's behalf."""
        source = textwrap.dedent(_LAYER_CHECKS).replace(
            "class C(ops.CharmBase):", "class C(framework_lib.BaseCharm):"
        )
        findings = _lint_pebble(tmp_charm, source + "\nops.main(C)\n")
        assert findings == []

    def test_check_recovered_observer_alone_does_not_suppress(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        self.framework.observe(
            self.on.workload_pebble_check_recovered, self._on_check_recovered
        )

    def _on_check_recovered(self, event):
        self.unit.status = ops.ActiveStatus()
""",
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-008"]

    def test_other_observers_do_not_suppress(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def __init__(self, framework):
        super().__init__(framework)
        self.framework.observe(self.on.config_changed, self._reconcile)
        self.framework.observe(self.on.workload_pebble_ready, self._reconcile)

    def _reconcile(self, event):
        pass
""",
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-008"]

    def test_on_check_failure_suppresses(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.Layer({
                            "services": {
                                "workload": {
                                    "override": "replace",
                                    "command": "/bin/workload",
                                    "on-check-failure": {"up": "restart"},
                                },
                            },
                            "checks": {
                                "up": {"override": "replace", "tcp": {"port": 8080}},
                            },
                        })
            """,
        )
        assert findings == []

    def test_yaml_on_check_failure_suppresses(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(
            tmp_charm,
            '''\
                import ops

                LAYER = """
                services:
                  workload:
                    override: replace
                    command: /bin/workload
                    on-check-failure:
                      up: restart
                checks:
                  up:
                    override: replace
                    tcp:
                      port: 8080
                """

                class C(ops.CharmBase):
                    def _layer(self):
                        return ops.pebble.Layer(LAYER)
            ''',
        )
        assert findings == []

    def test_check_api_call_suppresses(self, tmp_charm: pathlib.Path):
        """A charm reading its own checks is watching them."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def _healthy(self, container):
        return all(c.status == "up" for c in container.get_checks().values())
""",
        )
        assert findings == []

    def test_checks_handed_to_a_helper_suppresses(self, tmp_charm: pathlib.Path):
        """A keyword naming Pebble checks hands them to something watching them."""
        findings = _lint_pebble(
            tmp_charm,
            _LAYER_CHECKS
            + """\

    def _status(self, event):
        StatusManager(
            charm=self, block_if_pebble_checks_failing={"workload": ["up"]}
        ).collect_status(event)
""",
        )
        assert findings == []

    def test_checks_without_layer_markers_flagged(self, tmp_charm: pathlib.Path):
        """Checks added on their own are still checks."""
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def _add(self, container):
                        container.add_layer(
                            "checks",
                            {"checks": {"up": {"override": "replace", "level": "ready"}}},
                            combine=True,
                        )
            """,
        )
        assert [d.rule_id for d in findings] == ["PEBBLE-008"]

    def test_vendored_lib_observer_does_not_suppress(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_LAYER_CHECKS))
        lib_dir = tmp_charm / "lib" / "charms" / "someone" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                class Helper:
                    def __init__(self, charm):
                        charm.framework.observe(
                            charm.on.workload_pebble_check_failed, self._failed
                        )

                    def _failed(self, event):
                        pass
            """)
        )
        report = lint(tmp_charm)
        assert "PEBBLE-008" in {d.rule_id for d in report}

    def test_checks_in_tests_do_not_count(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_LAYER_NO_CHECKS))
        (tmp_charm / "tests" / "unit").mkdir(parents=True)
        (tmp_charm / "tests" / "unit" / "test_charm.py").write_text(
            textwrap.dedent("""\
                LAYER = {
                    "services": {"workload": {"command": "/bin/workload"}},
                    "checks": {"up": {"override": "replace", "tcp": {"port": 8080}}},
                }
            """)
        )
        report = lint(tmp_charm)
        ids = {d.rule_id for d in report}
        assert "PEBBLE-007" in ids
        assert "PEBBLE-008" not in ids

    def test_checks_keyword_on_a_library_not_flagged(self, tmp_charm: pathlib.Path):
        """A library's own ``checks=`` keyword isn't a Pebble layer."""
        findings = _lint_pebble(
            tmp_charm,
            """\
                import ops

                class C(ops.CharmBase):
                    def __init__(self, framework):
                        super().__init__(framework)
                        self.probes = HealthProbes(self, checks={"api": {"url": "/health"}})
            """,
        )
        assert findings == []

    def test_no_containers_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_pebble(tmp_charm, _LAYER_CHECKS, containers=False)
        assert findings == []
