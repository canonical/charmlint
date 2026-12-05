"""Tests for FEATURES-### rules."""

import pathlib
import textwrap
from typing import Any

import pytest

from charmlint._linter import lint
from charmlint._models import Diagnostic, Severity
from tests.conftest import write_charm_source, write_charmcraft_yaml


def _upgrade_findings(charm_dir: pathlib.Path, source: str, name: str = "test"):
    """Lint a charm whose src/charm.py is *source*, returning FEATURES-001 findings."""
    write_charmcraft_yaml(charm_dir, {"name": name})
    write_charm_source(charm_dir, textwrap.dedent(source))
    report = lint(charm_dir)
    return [d for d in report if d.rule_id == "FEATURES-001"]


def _write_lib(charm_dir: pathlib.Path, owner: str, source: str) -> None:
    """Write a charm library under ``lib/charms/<owner>/v0/thing.py``."""
    directory = charm_dir / "lib" / "charms" / owner / "v0"
    directory.mkdir(parents=True)
    (directory / "thing.py").write_text(textwrap.dedent(source))


_UPGRADE_CHARM = """\
    import ops

    class Charm(ops.CharmBase):
        def __init__(self, framework):
            super().__init__(framework)
            self.framework.observe(self.on.install, self._on_install)
            self.framework.observe(self.on.update_status, self._on_event)
            {observe}

        def _on_install(self, event):
            {install}

        def _on_event(self, event):
            pass

    if __name__ == "__main__":
        ops.main(Charm)
"""


def _upgrade_charm(observe: str = "pass", install: str = "install_packages()") -> str:
    """A charm whose install handler runs *install*, plus *observe* in ``__init__``."""
    return _UPGRADE_CHARM.format(observe=observe, install=install)


class TestNoUpgradeCharmObserver:
    """FEATURES-001 — set-up done on install should be redone on upgrade-charm."""

    def test_no_observer_flagged(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(tmp_charm, _upgrade_charm())
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        assert "upgrade-charm" in findings[0].message
        # Anchored where install is observed, so an ignore there can suppress it.
        assert findings[0].path == "src/charm.py"
        assert findings[0].line == 6

    def test_other_observers_do_not_suppress(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("self.framework.observe(self.on.leader_elected, self._on_event)"),
        )
        assert len(findings) == 1

    def test_no_install_observer_not_flagged(self, tmp_charm: pathlib.Path):
        # Nothing is set up on install, so there is nothing to redo.
        findings = _upgrade_findings(
            tmp_charm,
            """\
            import ops

            class Charm(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.config_changed, self._on_event)

                def _on_event(self, event):
                    install_packages()
            """,
        )
        assert findings == []

    @pytest.mark.parametrize("event", ["config_changed", "start", "workload_pebble_ready"])
    def test_install_handler_that_runs_after_upgrade_not_flagged(
        self, tmp_charm: pathlib.Path, event: str
    ):
        # Juju emits these after upgrade-charm, so the handler runs again.
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm(f"self.framework.observe(self.on.{event}, self._on_install)"),
        )
        assert findings == []

    @pytest.mark.parametrize("event", ["config_changed", "start"])
    def test_separate_handler_after_upgrade_still_flagged(
        self, tmp_charm: pathlib.Path, event: str
    ):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm(f"self.framework.observe(self.on.{event}, self._on_event)"),
        )
        assert len(findings) == 1

    @pytest.mark.parametrize("event", ["update_status", "leader_elected", "pebble_ready_thing"])
    def test_install_handler_shared_with_an_unrelated_event_still_flagged(
        self, tmp_charm: pathlib.Path, event: str
    ):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm(f"self.framework.observe(self.on.{event}, self._on_install)"),
        )
        assert len(findings) == 1

    @pytest.mark.parametrize(
        "install",
        [
            'self.unit.status = ops.WaitingStatus("waiting for relation")',
            '"""Handle install."""; self.unit.status = self._status()',
        ],
    )
    def test_install_handler_that_only_sets_status_not_flagged(
        self, tmp_charm: pathlib.Path, install: str
    ):
        findings = _upgrade_findings(tmp_charm, _upgrade_charm(install=install))
        assert findings == []

    def test_install_handler_that_sets_status_and_works_flagged(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm(install="self.unit.status = ops.ActiveStatus(); install_packages()"),
        )
        assert len(findings) == 1

    def test_install_handler_not_a_charm_method_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            """\
            import ops

            class Charm(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self.workload = Workload()
                    framework.observe(self.on.install, self.workload.install)
            """,
        )
        assert findings == []

    def test_kubernetes_charm_not_flagged(self, tmp_charm: pathlib.Path):
        # The pod is new after a refresh, and pebble-ready sets the workload up.
        write_charmcraft_yaml(tmp_charm, {"name": "test", "containers": {"workload": {}}})
        write_charm_source(tmp_charm, textwrap.dedent(_upgrade_charm()))
        assert [d for d in lint(tmp_charm) if d.rule_id == "FEATURES-001"] == []

    def test_install_observed_in_another_module_flagged_there(self, tmp_charm: pathlib.Path):
        write_charm_source(
            tmp_charm,
            textwrap.dedent(
                """\
                import ops

                class Lifecycle(ops.Object):
                    def __init__(self, charm):
                        super().__init__(charm, "lifecycle")
                        charm.framework.observe(charm.on.install, self._on_install)

                    def _on_install(self, event):
                        install_packages()
                """
            ),
            filename="lifecycle.py",
        )
        findings = _upgrade_findings(
            tmp_charm,
            """\
            import ops
            from lifecycle import Lifecycle

            class Charm(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self.lifecycle = Lifecycle(self)
            """,
        )
        assert [(d.path, d.line) for d in findings] == [("src/lifecycle.py", 6)]

    def test_upgrade_charm_observer_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("self.framework.observe(self.on.upgrade_charm, self._on_event)"),
        )
        assert findings == []

    def test_bare_framework_observe_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("framework.observe(self.on.upgrade_charm, self._on_event)"),
        )
        assert findings == []

    def test_getattr_observer_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm('framework.observe(getattr(self.on, "upgrade_charm"), self._on_event)'),
        )
        assert findings == []

    def test_unresolved_observer_suppresses(self, tmp_charm: pathlib.Path):
        # The event can't be read statically, so it might be upgrade-charm.
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("framework.observe(getattr(self.on, EVENT), self._on_event)"),
        )
        assert findings == []

    def test_observer_in_another_src_module_suppresses(self, tmp_charm: pathlib.Path):
        write_charm_source(
            tmp_charm,
            "def wire(charm):\n"
            "    charm.framework.observe(charm.on.upgrade_charm, charm._on_event)\n",
            filename="wiring.py",
        )
        findings = _upgrade_findings(tmp_charm, _upgrade_charm())
        assert findings == []

    def test_observer_in_owned_lib_suppresses(self, tmp_charm: pathlib.Path):
        _write_lib(
            tmp_charm,
            "test_charm",
            """\
            import ops

            class Thing(ops.Object):
                def __init__(self, charm):
                    charm.framework.observe(charm.on.upgrade_charm, self._on_event)

                def _on_event(self, event):
                    pass
            """,
        )
        findings = _upgrade_findings(tmp_charm, _upgrade_charm(), name="test-charm")
        assert findings == []

    def test_observer_in_vendored_lib_does_not_suppress(self, tmp_charm: pathlib.Path):
        _write_lib(
            tmp_charm,
            "someone_else",
            """\
            import ops

            class Thing(ops.Object):
                def __init__(self, charm):
                    charm.framework.observe(charm.on.upgrade_charm, self._on_event)

                def _on_event(self, event):
                    pass
            """,
        )
        findings = _upgrade_findings(tmp_charm, _upgrade_charm(), name="test-charm")
        assert len(findings) == 1

    def test_observer_in_tests_does_not_suppress(self, tmp_charm: pathlib.Path):
        unit = tmp_charm / "tests" / "unit"
        unit.mkdir(parents=True)
        (unit / "test_charm.py").write_text(
            "def test_upgrade(harness):\n"
            "    harness.framework.observe(harness.on.upgrade_charm, None)\n"
        )
        findings = _upgrade_findings(tmp_charm, _upgrade_charm())
        assert len(findings) == 1

    def test_charmbase_recognised_by_bare_name(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            """\
            from ops import CharmBase

            class Charm(CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.install, self._on_install)

                def _on_install(self, event):
                    install_packages()
            """,
        )
        assert len(findings) == 1

    def test_charmbase_recognised_by_legacy_import(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            """\
            from ops.charm import CharmBase

            class Charm(CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.install, self._on_install)

                def _on_install(self, event):
                    install_packages()
            """,
        )
        assert len(findings) == 1

    def test_external_base_class_not_flagged(self, tmp_charm: pathlib.Path):
        # The base class is a pip dependency, so its observe calls are not
        # in the tree and the rule can't tell what it handles.
        findings = _upgrade_findings(
            tmp_charm,
            """\
            import ops
            import paas_charm.flask

            class Charm(paas_charm.flask.Charm):
                pass

            if __name__ == "__main__":
                ops.main(Charm)
            """,
        )
        assert findings == []

    def test_event_passed_to_a_library_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("Refresher(self, refresh_events=[self.on.upgrade_charm])"),
        )
        assert findings == []

    def test_event_class_passed_to_a_helper_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("observe_events(self, (ops.UpgradeCharmEvent,), self._on_event)"),
        )
        assert findings == []

    def test_event_class_imported_bare_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            "from ops import UpgradeCharmEvent\n"
            + textwrap.dedent(
                _upgrade_charm("observe_events(self, (UpgradeCharmEvent,), self._on_event)")
            ),
        )
        assert findings == []

    def test_observe_helper_suppresses(self, tmp_charm: pathlib.Path):
        # The helper registers a set of events named inside it, so the
        # charm's own source doesn't say what is observed.
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("observe_events(self, all_events, self._on_event)"),
        )
        assert findings == []

    def test_reconciler_object_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm, _upgrade_charm("Reconciler(self, self._reconcile)")
        )
        assert findings == []

    def test_charm_that_observes_nothing_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            """\
            import ops

            class Charm(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self.reconciler = Reconciler(self, self._reconcile)

                def _reconcile(self):
                    pass
            """,
        )
        assert findings == []

    def test_hook_name_dispatch_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm('if os.environ["JUJU_HOOK_NAME"] == "upgrade-charm": self._migrate()'),
        )
        assert findings == []

    def test_not_a_charm_not_flagged(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(tmp_charm, "VALUE = 1\n")
        assert findings == []

    def test_charm_only_in_vendored_lib_not_flagged(self, tmp_charm: pathlib.Path):
        _write_lib(
            tmp_charm,
            "someone_else",
            """\
            import ops

            class Base(ops.CharmBase):
                pass
            """,
        )
        findings = _upgrade_findings(tmp_charm, "VALUE = 1\n", name="test-charm")
        assert findings == []

    def test_file_ignore_suppresses(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            "# charmlint: file-ignore[FEATURES-001]\n" + textwrap.dedent(_upgrade_charm()),
        )
        assert findings == []

    def test_mixin_base_not_flagged(self, tmp_charm: pathlib.Path):
        # The mixin may observe upgrade-charm in its own __init__.
        findings = _upgrade_findings(
            tmp_charm,
            """\
            import ops
            from connect import ConnectCharmBase

            class Charm(ConnectCharmBase, ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.install, self._on_event)

                def _on_event(self, event):
                    pass
            """,
        )
        assert findings == []

    def test_reconcile_in_init_not_flagged(self, tmp_charm: pathlib.Path):
        # __init__ runs on every dispatch, upgrade-charm included.
        findings = _upgrade_findings(tmp_charm, _upgrade_charm("self._reconcile()"))
        assert findings == []

    def test_unrelated_upgrade_charm_name_still_flagged(self, tmp_charm: pathlib.Path):
        findings = _upgrade_findings(
            tmp_charm,
            _upgrade_charm("self._stored.upgrade_charm = False"),
        )
        assert len(findings) == 1


RULE_ID = "FEATURES-004"


def _hits(charm_dir: pathlib.Path):
    return [d for d in list(lint(charm_dir)) if d.rule_id == RULE_ID]


class TestNoAssumesJujuVersion:
    """Tests for FEATURES-004 — no `assumes:` Juju version constraint."""

    def test_no_assumes_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        hits = _hits(tmp_charm)
        assert len(hits) == 1
        assert hits[0].severity == Severity.INFO
        assert hits[0].path == "charmcraft.yaml"
        # There is no `assumes` key to anchor to.
        assert hits[0].line is None

    def test_empty_assumes_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": []})
        assert len(_hits(tmp_charm)) == 1

    def test_assumes_without_juju_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": ["k8s-api"]})
        hits = _hits(tmp_charm)
        assert len(hits) == 1
        # The `assumes` block exists, so the finding anchors to its key.
        assert hits[0].line is not None

    def test_string_form_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": ["juju >= 3.6"]})
        assert not _hits(tmp_charm)

    def test_mapping_form_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "x", "assumes": [{"juju": ">= 3.6"}, "k8s-api"]},
        )
        assert not _hits(tmp_charm)

    def test_upper_bound_only_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": ["juju < 4"]})
        assert not _hits(tmp_charm)

    def test_any_of_group_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "x", "assumes": [{"any-of": ["juju >= 2.9.44", "juju >= 3.1.6"]}]},
        )
        assert not _hits(tmp_charm)

    def test_nested_all_of_group_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "x",
                "assumes": [
                    "k8s-api",
                    {"any-of": [{"all-of": ["juju >= 3.1", "k8s-api"]}, "juju >= 2.9"]},
                ],
            },
        )
        assert not _hits(tmp_charm)

    def test_group_without_juju_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "x", "assumes": [{"any-of": ["k8s-api", "shared-fs"]}]},
        )
        assert len(_hits(tmp_charm)) == 1

    def test_bare_juju_without_version_flagged(self, tmp_charm: pathlib.Path):
        # `juju` on its own is not a version constraint.
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": ["juju"]})
        assert len(_hits(tmp_charm)) == 1

    def test_bare_juju_mapping_without_version_flagged(self, tmp_charm: pathlib.Path):
        # `- juju:` parses to `{"juju": None}` — the mapping-form
        # equivalent of a bare `juju`, and just as much not a constraint.
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": [{"juju": None}]})
        assert len(_hits(tmp_charm)) == 1

    def test_juju_prefixed_feature_does_not_suppress(self, tmp_charm: pathlib.Path):
        # A hypothetical feature whose name merely starts with "juju".
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": ["juju-secrets"]})
        assert len(_hits(tmp_charm)) == 1

    def test_split_metadata_charm_not_flagged(self, tmp_charm: pathlib.Path):
        # `name` still lives in metadata.yaml: a pre-unification layout,
        # which the rule leaves alone.
        (tmp_charm / "charmcraft.yaml").write_text("type: charm\n")
        (tmp_charm / "metadata.yaml").write_text("name: x\n")
        assert not _hits(tmp_charm)

    def test_metadata_yaml_only_charm_not_flagged(self, tmp_charm: pathlib.Path):
        (tmp_charm / "metadata.yaml").write_text("name: x\nsummary: s\n")
        assert not _hits(tmp_charm)

    def test_anchors_at_the_assumes_key(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text("name: x\nassumes:\n  - k8s-api\n")
        hits = _hits(tmp_charm)
        assert len(hits) == 1
        assert hits[0].path == "charmcraft.yaml"
        assert hits[0].line == 2

    def test_bundle_not_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"type": "bundle", "name": "x"})
        assert not _hits(tmp_charm)

    def test_malformed_assumes_flagged_not_crashed(self, tmp_charm: pathlib.Path):
        # A mapping where a list belongs: the charm declares nothing usable.
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": {"juju": ">= 3.6"}})
        assert len(_hits(tmp_charm)) == 1

    def test_non_scalar_assumes_entry_flagged(self, tmp_charm: pathlib.Path):
        # An entry that is neither a string nor a mapping can't name a
        # feature, so it neither satisfies nor crashes the rule.
        write_charmcraft_yaml(tmp_charm, {"name": "x", "assumes": [["juju >= 3.6"]]})
        assert len(_hits(tmp_charm)) == 1

    def test_charm_without_metadata_not_flagged(self, tmp_charm: pathlib.Path):
        # Nothing to read: METADATA-001 is the finding here, not this rule.
        assert not _hits(tmp_charm)

    def test_noqa_on_assumes_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: x\nassumes:  # noqa: FEATURES-004\n  - k8s-api\n"
        )
        assert not _hits(tmp_charm)


_CONTAINERS: dict[str, Any] = {"workload": {"resource": "workload-image"}}

_PLAIN_CHARM = """\
    import ops

    class C(ops.CharmBase):
        def _on_pebble_ready(self, event):
            event.workload.replan()
"""


def _lint(charm_dir: pathlib.Path, metadata: dict[str, Any], source: str | None = _PLAIN_CHARM):
    """Lint a charm with the given metadata and src/charm.py, returning FEATURES-005."""
    write_charmcraft_yaml(charm_dir, {"name": "test-charm", **metadata})
    if source is not None:
        write_charm_source(charm_dir, textwrap.dedent(source))
    report = lint(charm_dir)
    return [d for d in report if d.rule_id == "FEATURES-005"]


def _charm_calling(expression: str) -> str:
    """A charm source whose Pebble-ready handler makes the given call."""
    return f"""\
        import ops

        class C(ops.CharmBase):
            def _on_pebble_ready(self, event):
                {expression}
    """


class TestNoSetWorkloadVersion:
    """FEATURES-005 — a charm should report its workload's version."""

    def test_containers_without_call_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint(tmp_charm, {"containers": _CONTAINERS})
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        assert "set_workload_version" in findings[0].message
        assert findings[0].path == "charmcraft.yaml"
        assert findings[0].line is not None

    def test_charm_without_containers_flagged(self, tmp_charm: pathlib.Path):
        """The rule is not limited to Kubernetes charms."""
        findings = _lint(tmp_charm, {})
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        # Nothing as specific as a `containers:` key to point at, so the
        # finding anchors at the metadata file as a whole.
        assert findings[0].path == "charmcraft.yaml"
        assert findings[0].line is None

    def test_empty_containers_flagged(self, tmp_charm: pathlib.Path):
        assert len(_lint(tmp_charm, {"containers": {}})) == 1

    def test_machine_charm_with_call_not_flagged(self, tmp_charm: pathlib.Path):
        source = _charm_calling("self.unit.set_workload_version(self._snap_revision())")
        assert _lint(tmp_charm, {}, source) == []

    def test_integrator_name_suppresses(self, tmp_charm: pathlib.Path):
        """A name that says the charm has no workload stands in for the comment."""
        assert _lint(tmp_charm, {"name": "saml-integrator"}) == []

    def test_configurator_name_suppresses(self, tmp_charm: pathlib.Path):
        assert _lint(tmp_charm, {"name": "ingress-configurator"}) == []

    def test_interface_name_suppresses(self, tmp_charm: pathlib.Path):
        assert _lint(tmp_charm, {"name": "tls-certificates-interface"}) == []

    def test_suffix_matches_on_the_word_not_the_ending(self, tmp_charm: pathlib.Path):
        """A name merely ending in the letters is not a suffix: only `-word` is."""
        assert len(_lint(tmp_charm, {"name": "myintegrator"})) == 1

    def test_file_ignore_suppresses_a_workload_less_charm(self, tmp_charm: pathlib.Path):
        """The documented escape hatch for a charm with nothing to version."""
        (tmp_charm / "charmcraft.yaml").write_text(
            "# charmlint: file-ignore[FEATURES-005]\nname: test-charm\ntype: charm\n"
        )
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        assert [d for d in lint(tmp_charm) if d.rule_id == "FEATURES-005"] == []

    def test_self_unit_call_suppresses(self, tmp_charm: pathlib.Path):
        source = _charm_calling('self.unit.set_workload_version("1.2.3")')
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source) == []

    def test_self_model_unit_call_suppresses(self, tmp_charm: pathlib.Path):
        source = _charm_calling('self.model.unit.set_workload_version("1.2.3")')
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source) == []

    def test_call_through_a_local_suppresses(self, tmp_charm: pathlib.Path):
        source = """\
            import ops

            class C(ops.CharmBase):
                def _on_pebble_ready(self, event):
                    unit = self.unit
                    unit.set_workload_version(self._version())
        """
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source) == []

    def test_call_in_another_src_module_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        write_charm_source(
            tmp_charm,
            "def report(unit, version):\n    unit.set_workload_version(version)\n",
            filename="workload.py",
        )
        report = lint(tmp_charm)
        assert [d for d in report if d.rule_id == "FEATURES-005"] == []

    def test_call_in_an_owned_library_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        owned = tmp_charm / "lib" / "charms" / "test_charm" / "v0"
        owned.mkdir(parents=True)
        (owned / "helper.py").write_text(
            "def report(unit, version):\n    unit.set_workload_version(version)\n"
        )
        report = lint(tmp_charm)
        assert [d for d in report if d.rule_id == "FEATURES-005"] == []

    def test_call_in_a_vendored_library_does_not_suppress(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        vendored = tmp_charm / "lib" / "charms" / "other_charm" / "v0"
        vendored.mkdir(parents=True)
        (vendored / "helper.py").write_text(
            "def report(unit, version):\n    unit.set_workload_version(version)\n"
        )
        report = lint(tmp_charm)
        assert len([d for d in report if d.rule_id == "FEATURES-005"]) == 1

    def test_call_in_tests_does_not_suppress(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        unit_tests = tmp_charm / "tests" / "unit"
        unit_tests.mkdir(parents=True)
        (unit_tests / "test_charm.py").write_text(
            "def test_version(unit):\n    unit.set_workload_version('1')\n"
        )
        report = lint(tmp_charm)
        assert len([d for d in report if d.rule_id == "FEATURES-005"]) == 1

    def test_coordinated_workers_worker_suppresses(self, tmp_charm: pathlib.Path):
        source = """\
            from coordinated_workers.worker import Worker

            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self._worker = Worker(self, "workload", self._layer, {})
        """
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source) == []

    def test_coordinated_workers_worker_subclass_suppresses(self, tmp_charm: pathlib.Path):
        source = """\
            import coordinated_workers.worker

            class MyWorker(coordinated_workers.worker.Worker):
                pass
        """
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source) == []

    def test_coordinated_workers_coordinator_does_not_suppress(self, tmp_charm: pathlib.Path):
        source = """\
            from coordinated_workers.coordinator import Coordinator
            from coordinated_workers.worker_telemetry import WorkerTelemetryProxyConfig

            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self.coordinator = Coordinator(self)
        """
        assert len(_lint(tmp_charm, {"containers": _CONTAINERS}, source)) == 1

    @pytest.mark.parametrize(
        "source",
        [
            # The import alone is what counts, not subclassing.
            "import charms_openstack.charm\n",
            """\
            from charms_openstack.charm import OpenStackCharm

            class C(OpenStackCharm):
                pass
            """,
        ],
    )
    def test_charms_openstack_charm_suppresses(self, tmp_charm: pathlib.Path, source: str):
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source) == []

    @pytest.mark.parametrize(
        "source",
        [
            """\
            import ops_sunbeam.charm

            class C(ops_sunbeam.charm.OSBaseOperatorCharm):
                pass
            """,
            # Full of workload_version names, but never sets the version.
            "import charm_refresh\n",
        ],
    )
    def test_non_setting_framework_does_not_suppress(self, tmp_charm: pathlib.Path, source: str):
        assert len(_lint(tmp_charm, {"containers": _CONTAINERS}, source)) == 1

    def test_charm_with_no_source_not_flagged(self, tmp_charm: pathlib.Path):
        assert _lint(tmp_charm, {"containers": _CONTAINERS}, source=None) == []

    def test_similarly_named_call_does_not_suppress(self, tmp_charm: pathlib.Path):
        source = _charm_calling('self.unit.set_workload_versions("1.2.3")')
        assert len(_lint(tmp_charm, {"containers": _CONTAINERS}, source)) == 1

    def test_anchors_to_the_metadata_yaml_containers_key(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text("name: test-charm\ntype: charm\n")
        (tmp_charm / "metadata.yaml").write_text(
            "name: test-charm\ncontainers:\n  workload:\n    resource: workload-image\n"
        )
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        findings = [d for d in lint(tmp_charm) if d.rule_id == "FEATURES-005"]
        assert len(findings) == 1
        assert findings[0].path == "metadata.yaml"
        assert findings[0].line == 2

    def test_noqa_on_the_containers_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test-charm\n"
            "containers:  # noqa: FEATURES-005\n"
            "  workload:\n"
            "    resource: workload-image\n"
        )
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        assert [d for d in lint(tmp_charm) if d.rule_id == "FEATURES-005"] == []

    def test_charmhelpers_application_version_set_suppresses(self, tmp_charm: pathlib.Path):
        """A reactive charm reports the same Juju field by another name."""
        source = """\
            from charmhelpers.core import hookenv

            def set_version():
                hookenv.application_version_set("1.2.3")
        """
        assert _lint(tmp_charm, {}, source) == []

    def test_bare_application_version_set_suppresses(self, tmp_charm: pathlib.Path):
        source = """\
            from charmhelpers.core.hookenv import application_version_set

            def set_version():
                application_version_set("1.2.3")
        """
        assert _lint(tmp_charm, {}, source) == []


class TestHardcodedWorkloadVersion:
    """FEATURES-006 — the reported version should be read, not written down."""

    def _findings(self, charm_dir: pathlib.Path, source: str):
        write_charmcraft_yaml(charm_dir, {"name": "test-charm", "containers": _CONTAINERS})
        write_charm_source(charm_dir, textwrap.dedent(source))
        return [d for d in lint(charm_dir) if d.rule_id == "FEATURES-006"]

    def test_string_literal_flagged(self, tmp_charm: pathlib.Path):
        findings = self._findings(
            tmp_charm, _charm_calling('self.unit.set_workload_version("1.2.3")')
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert "1.2.3" in findings[0].message
        assert findings[0].path == "src/charm.py"
        assert findings[0].line is not None

    def test_module_constant_flagged(self, tmp_charm: pathlib.Path):
        source = """\
            import ops

            WORKLOAD_VERSION = "2.27.1"

            class C(ops.CharmBase):
                def _on_pebble_ready(self, event):
                    self.unit.set_workload_version(WORKLOAD_VERSION)
        """
        findings = self._findings(tmp_charm, source)
        assert len(findings) == 1
        # The message quotes the version that reaches Juju, not the name it
        # was written under: the path and line already point at the name.
        assert "2.27.1" in findings[0].message

    def test_constant_named_like_a_placeholder_flagged(self, tmp_charm: pathlib.Path):
        """A real version is hardcoded however the name reads."""
        source = """\
            import ops

            UNKNOWN = "1.2.3"

            class C(ops.CharmBase):
                def _on_pebble_ready(self, event):
                    self.unit.set_workload_version(UNKNOWN)
        """
        findings = self._findings(tmp_charm, source)
        assert len(findings) == 1
        assert "1.2.3" in findings[0].message

    def test_name_bound_to_a_placeholder_not_flagged(self, tmp_charm: pathlib.Path):
        """A placeholder is a placeholder whether or not it is named one."""
        source = """\
            import ops

            VERSION = "n/a"

            class C(ops.CharmBase):
                def _on_stop(self, event):
                    self.unit.set_workload_version(VERSION)
        """
        assert self._findings(tmp_charm, source) == []

    def test_charmhelpers_spelling_flagged(self, tmp_charm: pathlib.Path):
        source = """\
            from charmhelpers.core import hookenv

            def report():
                hookenv.application_version_set("1.2.3")
        """
        assert len(self._findings(tmp_charm, source)) == 1

    def test_value_read_from_the_workload_not_flagged(self, tmp_charm: pathlib.Path):
        source = _charm_calling("self.unit.set_workload_version(self._workload_version())")
        assert self._findings(tmp_charm, source) == []

    def test_attribute_not_flagged(self, tmp_charm: pathlib.Path):
        source = _charm_calling("self.unit.set_workload_version(self.workload.version)")
        assert self._findings(tmp_charm, source) == []

    def test_empty_string_not_flagged(self, tmp_charm: pathlib.Path):
        """Clearing the field on teardown is not a hardcoded version."""
        source = _charm_calling('self.unit.set_workload_version("")')
        assert self._findings(tmp_charm, source) == []

    def test_n_a_placeholder_not_flagged(self, tmp_charm: pathlib.Path):
        source = _charm_calling('self.unit.set_workload_version("n/a")')
        assert self._findings(tmp_charm, source) == []

    def test_or_fallback_not_flagged(self, tmp_charm: pathlib.Path):
        """The COS `Worker` idiom: a real lookup with a placeholder fallback."""
        source = _charm_calling('self.unit.set_workload_version(self.running_version() or "")')
        assert self._findings(tmp_charm, source) == []

    def test_name_reassigned_dynamically_not_flagged(self, tmp_charm: pathlib.Path):
        source = """\
            import ops

            class C(ops.CharmBase):
                def _on_pebble_ready(self, event):
                    version = "unknown"
                    if self._can_ask():
                        version = self._workload_version()
                    self.unit.set_workload_version(version)
        """
        assert self._findings(tmp_charm, source) == []

    def test_constant_from_another_module_not_followed(self, tmp_charm: pathlib.Path):
        """A deliberate gap: no corpus finding needs it, and it risks FPs."""
        source = """\
            import ops

            from constants import WORKLOAD_VERSION

            class C(ops.CharmBase):
                def _on_pebble_ready(self, event):
                    self.unit.set_workload_version(WORKLOAD_VERSION)
        """
        write_charm_source(tmp_charm, 'WORKLOAD_VERSION = "1.2.3"\n', filename="constants.py")
        assert self._findings(tmp_charm, source) == []

    def test_no_argument_not_flagged(self, tmp_charm: pathlib.Path):
        source = _charm_calling("self.unit.set_workload_version()")
        assert self._findings(tmp_charm, source) == []

    def test_each_call_site_reported(self, tmp_charm: pathlib.Path):
        source = """\
            import ops

            class C(ops.CharmBase):
                def _on_install(self, event):
                    self.unit.set_workload_version("1.0.0")

                def _on_upgrade(self, event):
                    self.unit.set_workload_version("1.0.0")
        """
        assert len(self._findings(tmp_charm, source)) == 2

    def test_does_not_fire_when_005_does(self, tmp_charm: pathlib.Path):
        """The two rules are about opposite problems and never overlap."""
        write_charmcraft_yaml(tmp_charm, {"name": "test-charm", "containers": _CONTAINERS})
        write_charm_source(tmp_charm, textwrap.dedent(_PLAIN_CHARM))
        ids = {d.rule_id for d in lint(tmp_charm)}
        assert "FEATURES-005" in ids
        assert "FEATURES-006" not in ids


_OPTIONS = {"config": {"options": {"port": {"type": "int", "description": "HTTP port"}}}}


def _lint_source(charm_dir: pathlib.Path, source: str, *, options: bool = True):
    """Lint a charm whose ``src/charm.py`` is *source*, returning FEATURES-007 findings."""
    metadata: dict[str, object] = {"name": "test"}
    if options:
        metadata.update(_OPTIONS)
    write_charmcraft_yaml(charm_dir, metadata)
    write_charm_source(charm_dir, textwrap.dedent(source))
    return [d for d in lint(charm_dir) if d.rule_id == "FEATURES-007"]


def _charm(init: str, *, body: str = "", reads_config: bool = True) -> str:
    """A charm source whose ``__init__`` body is *init*.

    *init* and *body* are written without indentation and indented here to
    the depth the class needs.
    """
    read = "        print(self.config['port'])\n" if reads_config else ""
    return (
        "import ops\n\n\n"
        "class TestCharm(ops.CharmBase):\n"
        "    def __init__(self, framework):\n"
        "        super().__init__(framework)\n"
        + textwrap.indent(textwrap.dedent(init), " " * 8)
        + "\n    def _handler(self, event):\n"
        + (read or "        pass\n")
        + textwrap.indent(textwrap.dedent(body), " " * 4)
        + "\n\nops.main(TestCharm)\n"
    )


class TestNoConfigChangedObserver:
    """FEATURES-007 — declared config options with nothing handling a change."""

    def test_options_without_observer_flagged(self, tmp_charm: pathlib.Path):
        # A library handed only the charm is not a collaborator observing for it.
        findings = _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.start, self._handler)\n"
                "self.db = DatabaseRequires(self, 'db')"
            ),
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert findings[0].path == "charmcraft.yaml"
        assert findings[0].line is not None

    def test_legacy_config_yaml_anchors_to_that_file(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "config.yaml").write_text(
            "options:\n  port:\n    type: int\n    description: HTTP port\n"
        )
        write_charm_source(
            tmp_charm,
            _charm("framework.observe(self.on.start, self._handler)"),
        )
        findings = [d for d in lint(tmp_charm) if d.rule_id == "FEATURES-007"]
        assert len(findings) == 1
        assert findings[0].path == "config.yaml"

    def test_config_changed_observed_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm, _charm("framework.observe(self.on.config_changed, self._handler)")
        )

    def test_subscript_spelling_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.start, self._handler)\n"
                "framework.observe(getattr(self.on, 'config_changed'), self._handler)"
            ),
        )

    def test_event_named_without_observing_suppresses(self, tmp_charm: pathlib.Path):
        """A charm handing the event to a library is handling config changes."""
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.start, self._handler)\n"
                "self.thing = Thing(self, refresh_event=self.on.config_changed)"
            ),
        )

    def test_config_changed_outside_on_still_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.start, self._handler)\n"
                "self._stored.config_changed = True"
            ),
        )
        assert len(findings) == 1

    def test_no_config_options_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm("framework.observe(self.on.start, self._handler)"),
            options=False,
        )

    def test_charm_that_never_reads_config_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm("framework.observe(self.on.start, self._handler)", reads_config=False),
        )

    def test_charm_with_no_observers_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(tmp_charm, _charm("self.port = self.config['port']"))

    def test_framework_base_class_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            """\
            import ops
            from ops_openstack.core import OSBaseCharm


            class TestCharm(OSBaseCharm):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.start, self._handler)

                def _handler(self, event):
                    print(self.config['port'])


            ops.main(TestCharm)
            """,
        )

    def test_charm_on_a_local_base_class_not_flagged(self, tmp_charm: pathlib.Path):
        """The entry-point class may add observers to a plain base it extends."""
        assert not _lint_source(
            tmp_charm,
            """\
            import ops
            from base import ExtraObservers


            class Base(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.start, self._handler)

                def _handler(self, event):
                    print(self.config['port'])


            class TestCharm(Base, ExtraObservers):
                pass


            ops.main(TestCharm)
            """,
        )

    def test_mixin_charm_class_not_flagged(self, tmp_charm: pathlib.Path):
        """A mixin alongside ``ops.CharmBase`` may observe for the charm."""
        write_charm_source(
            tmp_charm,
            textwrap.dedent(
                """\
                import ops
                from tracing import TracingMixin


                class Base(ops.CharmBase):
                    def __init__(self, framework):
                        super().__init__(framework)
                        framework.observe(self.on.start, self._handler)

                    def _handler(self, event):
                        print(self.config['port'])


                class TestCharm(TracingMixin, ops.CharmBase):
                    pass
                """
            ),
            filename="charm_impl.py",
        )
        assert not _lint_source(
            tmp_charm,
            """\
            import ops
            from charm_impl import TestCharm

            ops.main(TestCharm)
            """,
        )

    def test_no_ops_charm_class_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            """\
            from ops_openstack.core import OSBaseCharm, charm_main


            class TestCharm(OSBaseCharm):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.start, self._handler)

                def _handler(self, event):
                    print(self.config['port'])


            charm_main(TestCharm)
            """,
        )

    def test_unconditional_reconcile_in_init_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.collect_unit_status, self._handler)\nself._reconcile()",
                body="def _reconcile(self):\n    print(self.config['port'])\n",
            ),
        )

    def test_collaborator_given_a_callback_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.start, self._handler)\n"
                "self.reconciler = Reconciler(self, self._handler)"
            ),
        )

    def test_opaque_observe_helper_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.start, self._handler)\n"
                "observe_events(self.on, ALL_EVENTS, self._handler)"
            ),
        )

    def test_unresolved_observed_event_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "for event in EVENTS:\n"
                "    framework.observe(self.on[event].changed, self._handler)"
            ),
        )

    def test_vendored_lib_observer_does_not_suppress(self, tmp_charm: pathlib.Path):
        lib_dir = tmp_charm / "lib" / "charms" / "someone_else" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            "def setup(charm):\n"
            "    charm.framework.observe(charm.on.config_changed, charm._handler)\n"
        )
        findings = _lint_source(
            tmp_charm, _charm("framework.observe(self.on.start, self._handler)")
        )
        assert len(findings) == 1

    def test_own_published_lib_observer_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "my-charm", **_OPTIONS})
        write_charm_source(tmp_charm, _charm("framework.observe(self.on.start, self._handler)"))
        lib_dir = tmp_charm / "lib" / "charms" / "my_charm" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            "def setup(charm):\n"
            "    charm.framework.observe(charm.on.config_changed, charm._handler)\n"
        )
        assert not [d for d in lint(tmp_charm) if d.rule_id == "FEATURES-007"]

    def test_tests_do_not_count_as_charm_source(self, tmp_charm: pathlib.Path):
        tests_dir = tmp_charm / "tests" / "unit"
        tests_dir.mkdir(parents=True)
        (tests_dir / "test_charm.py").write_text(
            "def test_config(harness):\n    harness.charm.on.config_changed.emit()\n"
        )
        findings = _lint_source(
            tmp_charm, _charm("framework.observe(self.on.start, self._handler)")
        )
        assert len(findings) == 1


class TestCharmObservesNoEvents:
    """Tests for FEATURES-008 — charm class that observes no events."""

    @staticmethod
    def _hits(charm_dir: pathlib.Path, source: str) -> list[Diagnostic]:
        write_charmcraft_yaml(charm_dir, {"name": "test"})
        write_charm_source(charm_dir, textwrap.dedent(source))
        return [d for d in lint(charm_dir) if d.rule_id == "FEATURES-008"]

    def test_no_observers_flagged(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)


            ops.main(C)
            """,
        )
        assert len(hits) == 1
        assert hits[0].severity == Severity.WARNING
        assert hits[0].path == "src/charm.py"
        assert hits[0].line == 4

    def test_imported_charm_handed_to_main_suppresses(self, tmp_charm: pathlib.Path):
        # The mysql-operators shape: a local fallback class, but the charm
        # that usually runs comes from a shared package.
        hits = self._hits(
            tmp_charm,
            """\
            from ops.charm import CharmBase
            from ops.main import main
            from single_kernel.charm import VMCharm, check_architecture


            class WrongArchitectureCharm(CharmBase):
                def __init__(self, *args):
                    super().__init__(*args)
                    raise RuntimeError("wrong architecture")


            if __name__ == "__main__":
                if check_architecture():
                    main(VMCharm)
                else:
                    main(WrongArchitectureCharm)
            """,
        )
        assert hits == []

    def test_observer_in_a_later_module_suppresses(self, tmp_charm: pathlib.Path):
        # Modules are read in sorted order, so charm.py records the plain
        # class before handlers.py turns out to observe for it.
        (tmp_charm / "src" / "handlers.py").write_text(
            textwrap.dedent(
                """\
                def wire_up(charm):
                    charm.framework.observe(charm.on.start, charm._on_start)
                """
            )
        )
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)


            ops.main(C)
            """,
        )
        assert hits == []

    def test_reconciling_in_init_suppresses(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self._reconcile()

                def _reconcile(self):
                    pass


            ops.main(C)
            """,
        )
        assert hits == []

    def test_reconciler_collaborator_suppresses(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops
            from ops.manifests import Reconciler


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self.reconciler = Reconciler(self, self.reconcile)

                def reconcile(self, event):
                    pass


            ops.main(C)
            """,
        )
        assert hits == []

    def test_two_argument_super_does_not_suppress(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super(C, self).__init__(framework)


            ops.main(C)
            """,
        )
        assert len(hits) == 1

    def test_self_passed_outside_the_charm_class_does_not_suppress(self, tmp_charm: pathlib.Path):
        # Only a charm class handing itself to a collaborator counts; a
        # helper class in another module doing the same says nothing.
        (tmp_charm / "src" / "workload.py").write_text(
            textwrap.dedent(
                """\
                class Workload:
                    def __init__(self, container):
                        self.manager = Manager(self)
                """
            )
        )
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)


            ops.main(C)
            """,
        )
        assert len(hits) == 1
        assert hits[0].path == "src/charm.py"

    def test_observer_suppresses(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    framework.observe(self.on.start, self._on_start)

                def _on_start(self, event):
                    pass
            """,
        )
        assert not hits

    def test_opaque_observe_suppresses(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    observe_events(self, EVENTS, self._reconcile)
            """,
        )
        assert not hits

    def test_library_given_self_suppresses(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops


            class C(ops.CharmBase):
                def __init__(self, framework):
                    super().__init__(framework)
                    self.tracing = TracingEndpointRequirer(self)
            """,
        )
        assert not hits

    def test_framework_base_suppresses(self, tmp_charm: pathlib.Path):
        hits = self._hits(
            tmp_charm,
            """\
            import ops
            from somewhere import BaseCharm


            class C(BaseCharm):
                pass


            ops.main(C)
            """,
        )
        assert not hits

    def test_no_charm_class_not_flagged(self, tmp_charm: pathlib.Path):
        assert not self._hits(tmp_charm, "x = 1\n")
