"""Tests for security rules."""

import pathlib

import pytest

from charmlint._linter import lint
from charmlint._models import Severity
from tests.conftest import write_charm_source, write_charmcraft_yaml


def _write_charm(charm_dir: pathlib.Path, option: str) -> None:
    write_charmcraft_yaml(
        charm_dir,
        {
            "name": "test",
            "config": {"options": {option: {"type": "string", "description": "An option"}}},
        },
    )


class TestSecretInPlainConfig:
    """Tests for SECURITY-001 — secret-like config options."""

    @pytest.mark.parametrize(
        "option",
        [
            "password",
            "admin-password",
            "api_secret",
            "auth-token",
            "api-key",
            "db_credential",
            "db-credentials",
            "admin_passwd",
            "key-passphrase",
            "private-key",
            "git_ssh_key",
            "ssl_key",
            "tls-key",
            "secret-key",
            "s3-store-secret-key",
            "s3_secret_access_key",
            "access-key",
            "privatekey",
            "encryption-key",
            "cookie_encryption_key",
            "jwt_signing_key",
        ],
    )
    def test_secret_in_plain_config(self, tmp_charm: pathlib.Path, option: str):
        _write_charm(tmp_charm, option)
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "SECURITY-001"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert option in diags[0].message

    @pytest.mark.parametrize(
        "option",
        [
            "token-timeout",
            "password_rotation_days",
            "port",
            "cache-key",
            "ssh-key-type",
            "monkey",
            "db-secret-id",
            "tls_secret_uri",
        ],
    )
    def test_keyword_not_at_end_not_flagged(self, tmp_charm: pathlib.Path, option: str):
        _write_charm(tmp_charm, option)
        report = lint(tmp_charm)
        assert "SECURITY-001" not in {d.rule_id for d in list(report)}

    def test_option_with_no_type_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "config": {"options": {"admin-password": {"default": ""}}}},
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" in {d.rule_id for d in list(report)}

    @pytest.mark.parametrize("option_type", ["secret", "boolean", "int", "float"])
    def test_non_string_option_not_flagged(self, tmp_charm: pathlib.Path, option_type: str):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {"options": {"inject-password": {"type": option_type}}},
            },
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" not in {d.rule_id for d in list(report)}

    @pytest.mark.parametrize(
        ("option", "description"),
        [
            ("git_ssh_key_secret", "The SSH key, which must be a Juju secret ID."),
            ("requested-entities-secret", "Secret URI holding the requested entities."),
            ("tls-secret", "A Juju secret URI such as secret:abc123."),
            ("tls-private-key", "User-provided secret ID which defines the private key."),
            ("ldap-credentials", "Juju secret ID containing LDAP bind credentials."),
            ("db-password", "The ID of a Juju secret holding the password."),
            ("tls-private-key", "URI of a Juju secret containing the key."),
            ("azure-credentials-secret", "Must be set to the URI of\na Juju secret with keys."),
            ("db-password", "Must be a Juju secret\nID granted to the charm."),
            ("api-token", "The token, in `secret:cvh7kruupa1s46bqvuig` format."),
            ("s3-credentials", "Juju secret IDs, one per bucket."),
            ("s3-credentials", "The URIs of the Juju secrets, one per bucket."),
        ],
    )
    def test_secret_reference_not_flagged(
        self, tmp_charm: pathlib.Path, option: str, description: str
    ):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {"options": {option: {"type": "string", "description": description}}},
            },
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" not in {d.rule_id for d in list(report)}

    @pytest.mark.parametrize(
        ("option", "description"),
        [
            ("oauth-client-secret", "Client secret: issued by the identity provider."),
            ("registry-secret", "Kubernetes secret: ns/name."),
        ],
    )
    def test_secret_colon_in_prose_flagged(
        self, tmp_charm: pathlib.Path, option: str, description: str
    ):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {"options": {option: {"type": "string", "description": description}}},
            },
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" in {d.rule_id for d in list(report)}

    def test_secret_without_reference_description_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {
                    "options": {
                        "client-secret": {"type": "string", "description": "The OAuth secret."}
                    }
                },
            },
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" in {d.rule_id for d in list(report)}

    @pytest.mark.parametrize(
        ("option", "description"),
        [
            ("token", "The access token. Prefer setting token-secret-id."),
            ("api-key", "Set api-key-secret to a Juju secret URI instead."),
            ("api-key", "Deprecated in favour of api-key-secret, a Juju secret URI."),
        ],
    )
    def test_plain_option_pointing_at_secret_flagged(
        self, tmp_charm: pathlib.Path, option: str, description: str
    ):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {"options": {option: {"type": "string", "description": description}}},
            },
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" in {d.rule_id for d in list(report)}

    def test_kubernetes_pull_secret_not_flagged(self, tmp_charm: pathlib.Path):
        _write_charm(tmp_charm, "job-kube-main-container-image-pull-secret")
        report = lint(tmp_charm)
        assert "SECURITY-001" not in {d.rule_id for d in list(report)}

    def test_charm_using_juju_secrets_still_flagged(self, tmp_charm: pathlib.Path):
        # A charm that uses Juju secrets elsewhere can still expose an
        # unrelated credential as a plain-text config option, so the
        # finding stands regardless of the charm's secrets usage.
        _write_charm(tmp_charm, "admin-password")
        write_charm_source(
            tmp_charm,
            "import ops\n\n\ndef get(charm: ops.CharmBase) -> ops.Secret:\n"
            "    return charm.model.get_secret(label='admin')\n",
        )
        report = lint(tmp_charm)
        assert "SECURITY-001" in {d.rule_id for d in list(report)}

    def test_one_diagnostic_per_option(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {
                    "options": {
                        "admin-password": {"type": "string"},
                        "api-token": {"type": "string"},
                        "port": {"type": "int"},
                    }
                },
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "SECURITY-001"]
        assert len(diags) == 2
        assert all(d.path == "charmcraft.yaml" for d in diags)
