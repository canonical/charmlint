"""Tests for ruff-style suppression comments on YAML and Python files."""

import pathlib

import pytest

from charmlint import _noqa
from charmlint._linter import lint
from tests.conftest import write_charm_source, write_charmcraft_yaml


def _write(charm_dir: pathlib.Path, text: str, name: str = "charmcraft.yaml") -> None:
    (charm_dir / name).write_text(text)


def _sec_options(charm_dir: pathlib.Path) -> set[str]:
    """Return the config option names flagged by SECURITY-001."""
    return {d.message.split("'")[1] for d in lint(charm_dir) if d.rule_id == "SECURITY-001"}


_TWO_SECRETS = """\
name: test
config:
  options:
    admin-password:{comment}
      type: string
    api-token:
      type: string
"""


class TestInlineNoqa:
    """Inline ``# noqa`` on the config option's own line."""

    def test_bare_noqa_suppresses_that_option(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_rule_id_noqa_suppresses(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa: SECURITY-001"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_category_noqa_suppresses(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa: SECURITY"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_wrong_code_does_not_suppress(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa: METADATA-001"))
        assert _sec_options(tmp_charm) == {"admin-password", "api-token"}

    def test_keyword_is_case_insensitive(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # NoQA: SECURITY-001"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_codes_are_case_sensitive(self, tmp_charm: pathlib.Path):
        # The keyword may be spelled any way, but a code may not: an ID is
        # upper-case and a name lower-case, everywhere they are accepted.
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa: security-001"))
        assert _sec_options(tmp_charm) == {"admin-password", "api-token"}

    def test_trailing_reason_is_ignored(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa: SECURITY-001 legacy field"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_multiple_codes(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # noqa: METADATA-002, SECURITY-001"))
        assert _sec_options(tmp_charm) == {"api-token"}


class TestFileLevelIgnore:
    """File-level ``# charmlint: file-ignore`` anywhere in the file."""

    def test_bare_file_ignore_suppresses_all(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, "# charmlint: file-ignore\n" + _TWO_SECRETS.format(comment=""))
        assert _sec_options(tmp_charm) == set()

    def test_file_level_rule_id(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            "# charmlint: file-ignore[SECURITY-001]\n" + _TWO_SECRETS.format(comment=""),
        )
        assert _sec_options(tmp_charm) == set()

    def test_file_level_category(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, "# charmlint: file-ignore[SECURITY]\n" + _TWO_SECRETS.format(comment=""))
        assert _sec_options(tmp_charm) == set()

    def test_file_level_wrong_code_keeps_all(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, "# charmlint: file-ignore[METADATA]\n" + _TWO_SECRETS.format(comment=""))
        assert _sec_options(tmp_charm) == {"admin-password", "api-token"}

    def test_file_level_suppresses_rule_without_line(self, tmp_charm: pathlib.Path):
        # METADATA-001 (no-title) anchors to the file with no line, so it
        # can only be silenced file-wide.
        _write(tmp_charm, "name: test\n# charmlint: file-ignore[METADATA-001]\n")
        rule_ids = {d.rule_id for d in lint(tmp_charm)}
        assert "METADATA-001" not in rule_ids

    def test_trailing_file_ignore_still_covers_the_file(self, tmp_charm: pathlib.Path):
        # ``file-ignore`` says what it means wherever it is written.
        _write(
            tmp_charm,
            _TWO_SECRETS.format(comment="  # charmlint: file-ignore[SECURITY-001]"),
        )
        assert _sec_options(tmp_charm) == set()

    def test_charmlint_noqa_is_not_a_directive(self, tmp_charm: pathlib.Path):
        # ``# charmlint: noqa`` is gone: file-level scope is spelled
        # ``file-ignore`` and nothing else.
        _write(tmp_charm, "# charmlint: noqa\n" + _TWO_SECRETS.format(comment=""))
        assert _sec_options(tmp_charm) == {"admin-password", "api-token"}


class TestNoqaScoping:
    """Directives only bite where they should."""

    def test_noqa_on_other_line_does_not_suppress(self, tmp_charm: pathlib.Path):
        # A noqa on api-token's line must not silence admin-password.
        text = _TWO_SECRETS.format(comment="")
        text = text.replace("    api-token:", "    api-token:  # noqa: SECURITY-001")
        _write(tmp_charm, text)
        assert _sec_options(tmp_charm) == {"admin-password"}

    def test_noqa_in_config_yaml(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, "name: test\n")
        _write(
            tmp_charm,
            "options:\n"
            "  admin-password:  # noqa: SECURITY-001\n"
            "    type: string\n"
            "  api-token:\n"
            "    type: string\n",
            name="config.yaml",
        )
        assert _sec_options(tmp_charm) == {"api-token"}


class TestParse:
    """Unit tests for the directive parser."""

    def test_bare_inline(self):
        parsed = _noqa.parse("admin-password:  # noqa\n")
        assert parsed.suppresses("SECURITY-001", line=1)
        assert parsed.suppresses("METADATA-002", line=1)

    def test_codes_inline(self):
        parsed = _noqa.parse("x:  # noqa: SECURITY-001\n")
        assert parsed.suppresses("SECURITY-001", line=1)
        assert not parsed.suppresses("METADATA-001", line=1)
        assert not parsed.suppresses("SECURITY-001", line=2)

    def test_hash_must_start_a_comment(self):
        # A '#' not preceded by whitespace is not a YAML comment.
        parsed = _noqa.parse('default: "a#noqa"\n')
        assert not parsed.suppresses("SECURITY-001", line=1)

    def test_file_ignore_takes_precedence_over_inline_shape(self):
        parsed = _noqa.parse("# charmlint: file-ignore[SECURITY]\n")
        assert parsed.suppresses("SECURITY-001", line=99)
        assert not parsed.suppresses("METADATA-001", line=99)


@pytest.mark.parametrize(
    ("raw", "codes"),
    [
        (None, None),
        ("SECURITY-001", frozenset({"SECURITY-001"})),
        ("SECURITY-001, METADATA-002", frozenset({"SECURITY-001", "METADATA-002"})),
        ("  security-001 ", frozenset({"security-001"})),
        # Codes are kept as written and resolved later, so a free-text
        # reason survives parsing and simply never matches a rule.
        (
            "SECURITY-001 because reasons",
            frozenset({"SECURITY-001", "because", "reasons"}),
        ),
    ],
)
def test_parse_legacy_codes(raw: str | None, codes: frozenset[str] | None):
    assert _noqa._parse_legacy_codes(raw) == codes


class TestIgnoreComment:
    """The bracketed ``# charmlint: ignore[...]`` form on YAML."""

    def test_trailing_ignore_suppresses_that_line(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # charmlint: ignore[SECURITY-001]"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_bare_ignore_suppresses_everything_on_that_line(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # charmlint: ignore"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_bare_own_line_ignore_covers_the_next_line(self, tmp_charm: pathlib.Path):
        text = _TWO_SECRETS.format(comment="")
        text = text.replace("    admin-password:", "    # charmlint: ignore\n    admin-password:")
        _write(tmp_charm, text)
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_rule_name_suppresses(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            _TWO_SECRETS.format(comment="  # charmlint: ignore[secret-in-plain-config]"),
        )
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_category_suppresses(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # charmlint: ignore[SECURITY]"))
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_wrong_code_does_not_suppress(self, tmp_charm: pathlib.Path):
        _write(tmp_charm, _TWO_SECRETS.format(comment="  # charmlint: ignore[METADATA-001]"))
        assert _sec_options(tmp_charm) == {"admin-password", "api-token"}

    def test_several_codes(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            _TWO_SECRETS.format(comment="  # charmlint: ignore[METADATA-002, SECURITY-001]"),
        )
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_trailing_reason_is_ignored(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            _TWO_SECRETS.format(
                comment="  # charmlint: ignore[SECURITY-001]  # not really a password"
            ),
        )
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_own_line_covers_the_next_line(self, tmp_charm: pathlib.Path):
        text = _TWO_SECRETS.format(comment="")
        text = text.replace(
            "    admin-password:",
            "    # charmlint: ignore[SECURITY-001]\n    admin-password:",
        )
        _write(tmp_charm, text)
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_own_line_does_not_cover_further_lines(self, tmp_charm: pathlib.Path):
        # The directive covers admin-password only; api-token, two lines
        # further on, still reports.
        text = _TWO_SECRETS.format(comment="")
        text = text.replace(
            "    admin-password:",
            "    # charmlint: ignore[SECURITY]\n    admin-password:",
        )
        _write(tmp_charm, text)
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_own_line_directives_stack(self, tmp_charm: pathlib.Path):
        text = _TWO_SECRETS.format(comment="")
        text = text.replace(
            "    admin-password:",
            "    # charmlint: ignore[METADATA-001]\n"
            "    # charmlint: ignore[SECURITY-001]\n"
            "    # a comment in between is fine\n"
            "    admin-password:",
        )
        _write(tmp_charm, text)
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_own_line_covers_a_line_with_its_own_directive(self, tmp_charm: pathlib.Path):
        # The line below the directive carries a trailing directive of its
        # own; that doesn't make it any less the line being excused.
        text = _TWO_SECRETS.format(comment="  # charmlint: ignore[CONFIG-002]")
        text = text.replace(
            "    admin-password:",
            "    # charmlint: ignore[SECURITY-001]\n    admin-password:",
        )
        _write(tmp_charm, text)
        assert _sec_options(tmp_charm) == {"api-token"}

    def test_own_line_covers_a_line_with_a_legacy_noqa(self):
        noqa = _noqa.parse(
            "# charmlint: ignore[SECURITY-001]\nfoo: 1  # noqa: CONFIG-002\nbar: 2\n"
        )
        assert noqa.suppresses("SECURITY-001", 2)
        assert not noqa.suppresses("SECURITY-001", 3)

    def test_own_line_covers_a_line_with_a_file_ignore(self):
        noqa = _noqa.parse(
            "# charmlint: ignore[SECURITY-001]\n"
            "foo: 1  # charmlint: file-ignore[CONFIG-002]\n"
            "bar: 2\n"
        )
        assert noqa.suppresses("SECURITY-001", 2)
        assert not noqa.suppresses("SECURITY-001", 3)


class TestFileIgnoreComment:
    """The bracketed ``# charmlint: file-ignore[...]`` form."""

    def test_file_ignore_rule_id(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            "# charmlint: file-ignore[SECURITY-001]\n" + _TWO_SECRETS.format(comment=""),
        )
        assert _sec_options(tmp_charm) == set()

    def test_file_ignore_rule_name(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            "# charmlint: file-ignore[secret-in-plain-config]\n" + _TWO_SECRETS.format(comment=""),
        )
        assert _sec_options(tmp_charm) == set()

    def test_file_ignore_wrong_code_keeps_all(self, tmp_charm: pathlib.Path):
        _write(
            tmp_charm,
            "# charmlint: file-ignore[METADATA]\n" + _TWO_SECRETS.format(comment=""),
        )
        assert _sec_options(tmp_charm) == {"admin-password", "api-token"}

    def test_file_ignore_suppresses_rule_without_line(self, tmp_charm: pathlib.Path):
        # METADATA-001 anchors to the file with no line, so only a
        # file-level directive can silence it.
        _write(tmp_charm, "name: test\n# charmlint: file-ignore[missing-name]\n")
        assert "METADATA-001" not in {d.rule_id for d in lint(tmp_charm)}


_DEFER = """\
def handler(self, event):
    event.defer(){comment}
    self.do_more_work()
"""


def _correctness_hits(charm_dir: pathlib.Path) -> int:
    return len([d for d in lint(charm_dir) if d.rule_id == "CORRECTNESS-001"])


class TestPythonSuppression:
    """Python files honour the prefixed forms, and only those."""

    def test_no_directive_reports(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        write_charm_source(tmp_charm, _DEFER.format(comment=""))
        assert _correctness_hits(tmp_charm) == 1

    def test_trailing_ignore_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        write_charm_source(
            tmp_charm, _DEFER.format(comment="  # charmlint: ignore[CORRECTNESS-001]")
        )
        assert _correctness_hits(tmp_charm) == 0

    def test_own_line_ignore_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        write_charm_source(
            tmp_charm,
            "def handler(self, event):\n"
            "    # charmlint: ignore[defer-without-return]\n"
            "    event.defer()\n"
            "    self.do_more_work()\n",
        )
        assert _correctness_hits(tmp_charm) == 0

    def test_file_ignore_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        write_charm_source(
            tmp_charm, "# charmlint: file-ignore[CORRECTNESS]\n" + _DEFER.format(comment="")
        )
        assert _correctness_hits(tmp_charm) == 0

    def test_bare_noqa_is_ruffs_and_does_not_suppress(self, tmp_charm: pathlib.Path):
        # A bare `noqa` comment in a Python file belongs to ruff;
        # charmlint must not eat it.
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        write_charm_source(tmp_charm, _DEFER.format(comment="  # noqa: CORRECTNESS-001"))
        assert _correctness_hits(tmp_charm) == 1

    def test_charmlint_noqa_is_not_a_directive_in_python(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        write_charm_source(tmp_charm, "# charmlint: noqa\n" + _DEFER.format(comment=""))
        assert _correctness_hits(tmp_charm) == 1


class TestPackagingSuppression:
    """TOML and requirements files honour the prefixed forms, and only those."""

    def _pinning_hits(self, charm_dir: pathlib.Path) -> list[str]:
        return [d.rule_id for d in lint(charm_dir) if d.rule_id.startswith("SUPPLYCHAIN-00")]

    @pytest.mark.parametrize("name", ["requirements.txt", "requirements.in"])
    def test_trailing_ignore_in_requirements_suppresses(self, tmp_charm: pathlib.Path, name: str):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "x", "parts": {"charm": {"plugin": "python", "python-requirements": [name]}}},
        )
        (tmp_charm / name).write_text("ops==3.7.1\n")
        assert self._pinning_hits(tmp_charm) == ["SUPPLYCHAIN-006"]
        (tmp_charm / name).write_text("ops==3.7.1  # charmlint: ignore[SUPPLYCHAIN-006]\n")
        assert self._pinning_hits(tmp_charm) == []

    def test_trailing_ignore_in_pyproject_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        (tmp_charm / "pyproject.toml").write_text(
            '[project]\nname = "x"\ndependencies = [\n    "ops",\n]\n'
        )
        assert self._pinning_hits(tmp_charm) == ["SUPPLYCHAIN-005"]
        (tmp_charm / "pyproject.toml").write_text(
            '[project]\nname = "x"\ndependencies = [\n'
            '    "ops",  # charmlint: ignore[SUPPLYCHAIN-005]\n]\n'
        )
        assert self._pinning_hits(tmp_charm) == []

    def test_file_ignore_in_pyproject_suppresses(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        pyproject = '[project]\nname = "x"\ndependencies = ["ops"]\n'
        (tmp_charm / "pyproject.toml").write_text(pyproject)
        assert self._pinning_hits(tmp_charm) == ["SUPPLYCHAIN-005"]
        (tmp_charm / "pyproject.toml").write_text(
            "# charmlint: file-ignore[SUPPLYCHAIN-005]\n" + pyproject
        )
        assert self._pinning_hits(tmp_charm) == []

    def test_bare_noqa_in_requirements_does_not_suppress(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        (tmp_charm / "requirements.txt").write_text("ops==3.7.1  # noqa\n")
        assert self._pinning_hits(tmp_charm) == ["SUPPLYCHAIN-006"]

    @pytest.mark.parametrize(
        ("name", "text"),
        [
            # On a line of its own, above the requirement.
            ("requirements.txt", "# charmlint: ignore[SUPPLYCHAIN-006]\n\nops==3.7.1\n"),
            # The same, when the requirement has a trailing directive too.
            (
                "requirements.txt",
                "# charmlint: ignore[SUPPLYCHAIN-006]\n"
                "ops==3.7.1  # charmlint: ignore[METADATA-001]\n",
            ),
            # A hashed requirement is reported on its first line, and pip
            # allows no comment after the backslash.
            (
                "requirements.txt",
                "# charmlint: ignore[SUPPLYCHAIN-006]\n"
                "ops==3.7.1 \\\n    --hash=sha256:abc \\\n    --hash=sha256:def\n",
            ),
            # Several codes, and the rule's name rather than its ID.
            ("requirements.txt", "ops==3.7.1  # charmlint: ignore[METADATA-001, SUPPLYCHAIN]\n"),
            (
                "requirements.txt",
                "ops==3.7.1  # charmlint: ignore[ops-dependency-exactly-pinned]\n",
            ),
            (
                "requirements.txt",
                "pyyaml\nops==3.7.1\n# charmlint: file-ignore[SUPPLYCHAIN-006]\n",
            ),
            (
                "pyproject.toml",
                '[project]\nname = "x"\ndependencies = [\n'
                '    # charmlint: ignore[SUPPLYCHAIN-006]\n    "ops==3.7.1",\n]\n',
            ),
            (
                "pyproject.toml",
                '[project]\nname = "x"\n# charmlint: ignore[SUPPLYCHAIN-006]\n'
                'dependencies = ["ops==3.7.1"]  # charmlint: ignore[METADATA-001]\n',
            ),
            (
                "pyproject.toml",
                "[tool.poetry.dependencies]\n"
                'ops = "==3.7.1"  # charmlint: ignore[SUPPLYCHAIN-006]\n',
            ),
        ],
    )
    def test_suppresses(self, tmp_charm: pathlib.Path, name: str, text: str):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        (tmp_charm / name).write_text(text)
        assert self._pinning_hits(tmp_charm) == []

    @pytest.mark.parametrize(
        ("name", "text"),
        [
            # A code that names no rule.
            ("requirements.txt", "ops==3.7.1  # charmlint: ignore[NOPE-999]\n"),
            # A trailing directive covers its own line only.
            ("requirements.txt", "pyyaml  # charmlint: ignore[SUPPLYCHAIN-006]\nops==3.7.1\n"),
            # The finding is on the first line of a continued requirement.
            (
                "requirements.txt",
                "ops==3.7.1 \\\n    --hash=sha256:abc  # charmlint: ignore[SUPPLYCHAIN-006]\n",
            ),
            # A URL fragment is not a comment.
            (
                "requirements.txt",
                "foo @ git+https://example.com/foo#charmlint:ignore\nops==3.7.1\n",
            ),
            # Above a multi-line array, the directive covers the key's line.
            (
                "pyproject.toml",
                '[project]\nname = "x"\n# charmlint: ignore[SUPPLYCHAIN-006]\n'
                'dependencies = [\n    "ops==3.7.1",\n]\n',
            ),
            # A ``#`` inside a string is not a comment.
            (
                "pyproject.toml",
                '[project]\nname = "x"\n'
                'dependencies = ["ops==3.7.1", "foo @ https://example.com/foo#egg=foo"]\n',
            ),
        ],
    )
    def test_does_not_suppress(self, tmp_charm: pathlib.Path, name: str, text: str):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        (tmp_charm / name).write_text(text)
        assert self._pinning_hits(tmp_charm) == ["SUPPLYCHAIN-006"]

    @pytest.mark.parametrize(
        "text",
        [
            "[testenv]\ndeps =\n    ops-scenario  # charmlint: ignore[TESTING-004]\n",
            "[testenv]\ndeps =\n    # charmlint: ignore[TESTING-004]\n    ops-scenario\n",
            "# charmlint: file-ignore[TESTING-004]\n[testenv]\ndeps =\n    ops-scenario\n",
        ],
    )
    def test_tox_ini(self, tmp_charm: pathlib.Path, text: str):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        (tmp_charm / "tox.ini").write_text("[testenv]\ndeps =\n    ops-scenario\n")
        assert "TESTING-004" in [d.rule_id for d in lint(tmp_charm)]
        (tmp_charm / "tox.ini").write_text(text)
        assert "TESTING-004" not in [d.rule_id for d in lint(tmp_charm)]

    def test_pyproject_finding_without_a_line_needs_file_ignore(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        pyproject = 'project.name = "x"\nproject.dependencies = ["ops==3.7.1"]'
        (tmp_charm / "pyproject.toml").write_text(
            pyproject + "  # charmlint: ignore[SUPPLYCHAIN-006]\n"
        )
        assert self._pinning_hits(tmp_charm) == ["SUPPLYCHAIN-006"]
        (tmp_charm / "pyproject.toml").write_text(
            pyproject + "\n# charmlint: file-ignore[SUPPLYCHAIN-006]\n"
        )
        assert self._pinning_hits(tmp_charm) == []
