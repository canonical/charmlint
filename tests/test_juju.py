"""Tests for JUJU-### rules."""

import pathlib
import textwrap

from charmlint._linter import lint
from charmlint._models import Diagnostic, Severity
from tests.conftest import write_charm_source, write_charmcraft_yaml

RULE_ID = "JUJU-001"


def _hits(charm_dir: pathlib.Path) -> list[Diagnostic]:
    return [d for d in list(lint(charm_dir)) if d.rule_id == RULE_ID]


def _lint_source(charm_dir: pathlib.Path, source: str, filename: str = "charm.py"):
    """Lint a charm whose ``src/<filename>`` is *source*."""
    write_charmcraft_yaml(charm_dir, {"name": "test-charm"})
    write_charm_source(charm_dir, textwrap.dedent(source), filename)
    return _hits(charm_dir)


def _charm(init: str = "", body: str = "") -> str:
    """A minimal ops charm whose ``__init__`` runs *init*."""
    return (
        "import ops\n\n\n"
        "class TestCharm(ops.CharmBase):\n"
        "    def __init__(self, framework):\n"
        "        super().__init__(framework)\n"
        "        framework.observe(self.on.start, self._handler)\n"
        + textwrap.indent(textwrap.dedent(init), " " * 8)
        + textwrap.indent(textwrap.dedent(body), " " * 4)
        + "\n    def _handler(self, event):\n        pass\n"
        + "\n\nops.main(TestCharm)\n"
    )


class TestNoSecretChangedObserver:
    """JUJU-001 — secret reads with nothing handling a change."""

    def test_get_secret_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "secret = self._model.get_secret(id=secret_id)\n"
                "content = secret.get_content(refresh=True)"
            ),
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert findings[0].path == "src/charm.py"
        assert findings[0].line == 9
        assert "secret-changed" in findings[0].message

    def test_get_secret_only_for_removal_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "secret = self.model.get_secret(label='password')\nsecret.remove_all_revisions()"
            ),
        )

    def test_get_secret_for_removal_with_read_elsewhere_flagged(self, tmp_charm: pathlib.Path):
        source = _charm(
            body=textwrap.dedent(
                """\
                def _remove_orphaned(self, token_name):
                    try:
                        secret = self.model.get_secret(label=token_name)
                        secret.remove_all_revisions()
                    except ops.SecretNotFoundError:
                        pass

                def _admin_token(self):
                    admin_secret = self.model.get_secret(id='secret-id')
                    return admin_secret.get_content()['value']
                """
            )
        )
        findings = _lint_source(tmp_charm, source)
        assert [f.line for f in findings] == [17]

    def test_get_secret_on_another_object_not_counted(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "token = self._vault_client.get_secret('path/to/token')\n"
                "value = self._vault_client.get_secret('path').get_content()\n"
                "other = vault.get_secret(path).peek_content()"
            ),
        )

    def test_own_secret_helper_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm, _charm("content = self._get_secret('password').get_content()")
        )
        assert [f.line for f in findings] == [8]

    def test_user_defined_secret_class_not_flagged(self, tmp_charm: pathlib.Path):
        source = _charm("content = Secret.get_content(path)").replace(
            "import ops\n", "import ops\nfrom vault import Secret\n"
        )
        assert not _lint_source(tmp_charm, source)

    def test_secret_in_a_mapping_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _charm("content = self.secrets['db'].get_content()"))
        assert [f.line for f in findings] == [8]

    def test_secret_variable_without_secret_name_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "key = self.model.get_secret(id=secret_id)\nvalue = key.get_content(refresh=True)"
            ),
        )
        assert [f.line for f in findings] == [9]

    def test_chained_get_secret_content_read_once(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm("content = self.model.get_secret(id=secret_id).get_content(refresh=True)"),
        )
        assert len(findings) == 1
        assert findings[0].line == 8

    def test_one_finding_per_charm(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "first = db_secret.get_content()\n"
                "second = api_secret.get_content()\n"
                "third = self.model.get_secret(id=x).get_content()"
            ),
        )
        assert [f.line for f in findings] == [8]

    def test_get_content_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content(refresh=True)"
            ),
        )
        assert [f.line for f in findings] == [9]

    def test_peek_content_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _charm("content = secret.peek_content()"))
        assert len(findings) == 1
        assert findings[0].line == 8

    def test_ops_secret_classmethod_flagged(self, tmp_charm: pathlib.Path):
        source = _charm("content = Secret.get_content(secret_id, refresh=True)").replace(
            "import ops\n", "import ops\nfrom ops import Secret\n"
        )
        findings = _lint_source(tmp_charm, source)
        assert len(findings) == 1
        assert findings[0].line == 9

    def test_secret_changed_observed_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on.secret_changed, self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )

    def test_getattr_observer_for_another_event_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(getattr(self.on, 'config_changed'), self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )
        assert [f.line for f in findings] == [10]

    def test_getattr_spelling_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(getattr(self.on, 'secret_changed'), self._handler)\n"
                "content = secret.get_content(refresh=True)"
            ),
        )

    def test_dynamic_observer_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "for event in ('start', 'secret_changed'):\n"
                "    framework.observe(self.on[event], self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )

    def test_observe_events_helper_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "observe_events(self.on, self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )

    def test_subscript_observer_for_another_event_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "framework.observe(self.on[PEER].relation_broken, self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )
        assert [f.line for f in findings] == [10]

    def test_observe_loop_over_named_events_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(
            tmp_charm,
            _charm(
                "for event in [self.on.start, self.on.update_status]:\n"
                "    framework.observe(event, self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )
        assert [f.line for f in findings] == [11]

    def test_observe_loop_naming_secret_changed_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "for event in [self.on.start, self.on.secret_changed]:\n"
                "    framework.observe(event, self._handler)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )

    def test_event_named_without_observing_suppresses(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "self.thing = Thing(self, refresh_event=self.on.secret_changed)\n"
                "secret = self.model.get_secret(id=secret_id)\n"
                "content = secret.get_content()"
            ),
        )

    def test_create_and_remove_only_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm(
                "self.app.add_secret({'token': 't'}, label='token')\n"
                "self.set_secret({'token': 't'})\n"
                "self.remove_secret('token')"
            ),
        )

    def test_non_secret_get_content_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(tmp_charm, _charm("content = self._data.get_content()"))

    def test_secret_as_part_of_a_longer_word_not_flagged(self, tmp_charm: pathlib.Path):
        assert not _lint_source(
            tmp_charm,
            _charm("token = nonsecret.get_content()\nvalue = secretly.peek_content()"),
        )

    def test_secrets_plural_name_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_source(tmp_charm, _charm("content = db_secrets.get_content()"))
        assert len(findings) == 1
        assert findings[0].line == 8

    @staticmethod
    def _with_library(charm_dir: pathlib.Path, owner: str) -> None:
        write_charmcraft_yaml(charm_dir, {"name": "test-charm"})
        write_charm_source(charm_dir, textwrap.dedent(_charm("self.lib = Helper(self)")))
        write_charm_source(
            charm_dir,
            "def read(model, secret_id):\n"
            "    return model.get_secret(id=secret_id).get_content(refresh=True)\n",
            "reader.py",
            executable=False,
        )
        lib_dir = charm_dir / "lib" / "charms" / owner / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            "import ops\n\n\n"
            "class Helper(ops.Object):\n"
            "    def __init__(self, charm):\n"
            "        super().__init__(charm)\n"
            "        self.framework.observe(charm.on.secret_changed, self._changed)\n\n"
            "    def _changed(self, event):\n"
            "        pass\n"
        )

    def test_owned_library_observer_suppresses(self, tmp_charm: pathlib.Path):
        self._with_library(tmp_charm, "test_charm")
        assert not _hits(tmp_charm)

    def test_vendored_library_observer_does_not_suppress(self, tmp_charm: pathlib.Path):
        self._with_library(tmp_charm, "other_charm")
        findings = _hits(tmp_charm)
        assert len(findings) == 1
        assert findings[0].path == "src/reader.py"

    @staticmethod
    def _with_base(charm_dir: pathlib.Path, imports: str, base: str) -> list[Diagnostic]:
        """Lint a charm that reads a secret and whose class inherits from *base*."""
        source = _charm("content = self.model.get_secret(id=x).get_content()")
        source = source.replace("import ops\n", f"import ops\n{imports}\n", 1)
        return _lint_source(charm_dir, source.replace("(ops.CharmBase)", f"({base})"))

    def test_base_class_from_a_package_suppresses(self, tmp_charm: pathlib.Path):
        assert not self._with_base(tmp_charm, "import paas_charm.go", "paas_charm.go.Charm")

    def test_package_base_of_a_local_base_suppresses(self, tmp_charm: pathlib.Path):
        write_charm_source(
            tmp_charm,
            "import ops_sunbeam.charm as sunbeam_charm\n\n\n"
            "class Base(sunbeam_charm.OSBaseOperatorCharm):\n    pass\n",
            "base.py",
            executable=False,
        )
        assert not self._with_base(tmp_charm, "from base import Base", "Base")

    def test_same_named_class_elsewhere_is_not_the_base(self, tmp_charm: pathlib.Path):
        write_charm_source(tmp_charm, "class Charm:\n    pass\n", "unrelated.py", executable=False)
        assert not self._with_base(tmp_charm, "import paas_charm.go", "paas_charm.go.Charm")

    def test_base_class_in_the_charm_flagged(self, tmp_charm: pathlib.Path):
        write_charm_source(
            tmp_charm,
            "import abc\n\nimport ops\n\n\nclass Base(ops.CharmBase, abc.ABC):\n    pass\n",
            "state.py",
            executable=False,
        )
        assert len(self._with_base(tmp_charm, "from state import Base", "Base")) == 1

    def test_base_class_in_a_vendored_library_flagged(self, tmp_charm: pathlib.Path):
        self._vendored_base(tmp_charm, "pass")
        imports = "from charms.data_platform_libs.v0.data_models import TypedCharmBase"
        assert len(self._with_base(tmp_charm, imports, "TypedCharmBase[dict]")) == 1

    def test_vendored_base_class_that_observes_suppresses(self, tmp_charm: pathlib.Path):
        self._vendored_base(tmp_charm, "self.framework.observe(self.on.secret_changed, self._x)")
        imports = "from charms.data_platform_libs.v0.data_models import TypedCharmBase"
        assert not self._with_base(tmp_charm, imports, "TypedCharmBase[dict]")

    @staticmethod
    def _vendored_base(charm_dir: pathlib.Path, statement: str) -> None:
        lib_dir = charm_dir / "lib" / "charms" / "data_platform_libs" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "data_models.py").write_text(
            "from typing import Generic, TypeVar\n\nimport ops\n\nT = TypeVar('T')\n\n\n"
            "class TypedCharmBase(ops.CharmBase, Generic[T]):\n"
            "    def __init__(self, *args):\n"
            "        super().__init__(*args)\n"
            f"        {statement}\n"
        )
