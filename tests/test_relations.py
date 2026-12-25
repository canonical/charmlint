"""Tests for RELATIONS-### rules."""

import pathlib
import textwrap

from charmlint._linter import lint
from charmlint._models import Severity
from tests.conftest import write_charm_source, write_charmcraft_yaml

RULE = "RELATIONS-001"


def _lint_source(charm_dir: pathlib.Path, source: str, filename: str = "charm.py"):
    """Lint a charm whose only content is *source*, returning RELATIONS-001 findings."""
    write_charmcraft_yaml(charm_dir, {"name": "test"})
    write_charm_source(charm_dir, textwrap.dedent(source), filename=filename)
    return [d for d in lint(charm_dir) if d.rule_id == RULE]


class TestUnsortedIterationFeedingOutput:
    """RELATIONS-001 — unordered iteration reaching relation data or a written file."""

    def test_set_iteration_feeding_relation_data(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                endpoints = {1, 2}
                for endpoint in endpoints:
                    relation.data[app]["endpoints"] = str(endpoint)
            """,
        )
        assert len(found) == 1
        assert found[0].severity == Severity.WARNING
        assert found[0].line == 4
        assert "_on_changed" in found[0].message

    def test_keys_iteration_feeding_container_push(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for name in ports.keys():
                    container.push(f"/etc/{name}.conf", name)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3

    def test_values_iteration_feeding_relation_data(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for value in config.values():
                    relation.data[app]["value"] = value
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3

    def test_annotated_set_returning_call_feeding_file_write(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def get_all_certs() -> set[str]:
                return set()

            def _on_changed(event):
                ca_certs = get_all_certs()
                for index, cert in enumerate(ca_certs):
                    Path(f"/etc/certs/{index}.crt").write_text(cert)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 7

    def test_frozenset_comprehension_feeding_write_text(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                names = frozenset({"a", "b"})
                content = "\\n".join(f"[{name}]" for name in names)
                Path("/etc/app.conf").write_text(content)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 4

    def test_keys_iteration_feeding_open_and_json_dump(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for key in dashboards.keys():
                    with open(f"out/{key}.json", "w") as dashboard_file:
                        json.dump(dashboard, dashboard_file, indent=4)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3

    def test_set_iteration_feeding_json_dump(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                endpoints = {1, 2}
                with open("endpoints.json", "w") as f:
                    json.dump(endpoints, f)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 4

    def test_set_typed_event_attribute_feeding_write_text(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            class CertificatesAvailableEvent:
                def __init__(self, handle, certificates: Set[str]):
                    self.certificates = certificates

            def _on_certificates_available(event: CertificatesAvailableEvent):
                certs = "\\n\\n".join(event.certificates)
                Path("/usr/local/share/ca-certificates/ca.crt").write_text(certs)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 7

    def test_event_attribute_assigned_with_fallback_feeding_write_text(
        self, tmp_charm: pathlib.Path
    ):
        found = _lint_source(
            tmp_charm,
            """\
            class CertificatesAvailableEvent:
                def __init__(self, handle, certificates: Set[str]):
                    self.certificates: Set[str] = certificates or set()

            def _on_certificates_available(event: CertificatesAvailableEvent):
                certs = "\\n\\n".join(event.certificates)
                Path("/usr/local/share/ca-certificates/ca.crt").write_text(certs)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 7

    def test_keys_iteration_feeding_template_render(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            class Charm:
                RESTART_MAP = {"ganesha.conf": ["ganesha"]}

                def _render_configs(self):
                    for config_file in self.RESTART_MAP.keys():
                        templating.render(
                            os.path.basename(config_file), config_file, self.adapters)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 6

    def test_keys_iteration_feeding_relation_data_key(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for key in config.keys():
                    relation.data[app][key] = "static"
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3

    def test_self_attribute_assigned_set_feeding_file_write(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            class Charm:
                def _on_changed(self, event):
                    self.endpoints = {1, 2}
                    for endpoint in self.endpoints:
                        Path("/etc/app.conf").write_text(str(endpoint))
            """,
        )
        assert len(found) == 1
        assert found[0].line == 5

    def test_dict_comprehension_feeding_relation_data(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                roles = {"a", "b"}
                relation.data[app] = {role: config[role] for role in roles}
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3

    def test_no_sink_only_logging(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for endpoint in {1, 2}:
                    logger.info("endpoint %s", endpoint)
            """,
        )
        assert not found

    def test_no_sink_only_membership_and_len(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                endpoints = {1, 2}
                for endpoint in endpoints:
                    if endpoint in allowed and len(allowed) > 1:
                        logger.info("endpoint %s", endpoint)
            """,
        )
        assert not found

    def test_sorted_iteration_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                endpoints = {1, 2}
                for endpoint in sorted(endpoints):
                    relation.data[app]["endpoints"] = str(endpoint)
            """,
        )
        assert not found

    def test_sorted_between_comprehension_and_sink_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                names = {"a", "b"}
                content = "\\n".join(f"[{name}]" for name in sorted(names))
                Path("/etc/app.conf").write_text(content)
            """,
        )
        assert not found

    def test_list_iteration_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for endpoint in ["a", "b"]:
                    relation.data[app]["endpoints"] = endpoint
            """,
        )
        assert not found

    def test_tuple_iteration_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for endpoint in ("a", "b"):
                    relation.data[app]["endpoints"] = endpoint
            """,
        )
        assert not found

    def test_str_iteration_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for endpoint in "ab":
                    relation.data[app]["endpoints"] = endpoint
            """,
        )
        assert not found

    def test_dict_display_view_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for name in {"a": 1, "b": 2}.keys():
                    relation.data[app]["name"] = name
            """,
        )
        assert not found

    def test_items_iteration_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for key, value in config.items():
                    relation.data[app][key] = value
            """,
        )
        assert not found

    def test_reassignment_to_constant_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                names = {1, 2}
                names = ["a", "b"]
                for name in names:
                    Path("/etc/app.conf").write_text(name)
            """,
        )
        assert not found

    def test_read_mode_open_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                for name in {1, 2}:
                    with open(f"out/{name}.json") as f:
                        content = f.read()
            """,
        )
        assert not found

    def test_jinja_render_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _on_changed(event):
                names = {1, 2}
                content = template.render(names=names)
                Path("/etc/app.conf").write_text(content)
            """,
        )
        assert not found

    def test_vendored_library_not_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        vendored = tmp_charm / "lib" / "charms" / "other" / "v0"
        vendored.mkdir(parents=True)
        (vendored / "other.py").write_text(
            textwrap.dedent(
                """\
                def render_configs():
                    for config_file in RESTART_MAP.keys():
                        Path(config_file).write_text(config_file)
                """
            )
        )
        report = lint(tmp_charm)
        assert RULE not in {d.rule_id for d in report}

    def test_sink_in_another_function_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def _collect_names():
                for name in {1, 2}:
                    names.append(name)

            def _write_config():
                Path("/etc/app.conf").write_text(",".join(names))
            """,
        )
        assert not found
