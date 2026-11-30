"""Tests for charmlint._cli."""

import json
import pathlib
import re
import subprocess
import sys
import textwrap

import pytest

import charmlint
from charmlint._cli import main
from charmlint._linter import lint
from tests.conftest import make_full_charm, write_charmcraft_yaml


class TestCLI:
    """Tests for the charmlint CLI entry point."""

    def test_nonexistent_path(self):
        exit_code = main(["/nonexistent/path"])
        assert exit_code == 2

    def test_no_metadata(self, tmp_path: pathlib.Path):
        exit_code = main([str(tmp_path)])
        assert exit_code == 1

    def test_bad_charm_returns_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        exit_code = main([str(tmp_charm)])
        # Missing ``name`` triggers METADATA-001 (error severity).
        assert exit_code == 1

    def test_good_charm_returns_zero(self, tmp_charm: pathlib.Path):
        make_full_charm(tmp_charm)
        exit_code = main([str(tmp_charm)])
        assert exit_code == 0

    def test_json_output(self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        main([str(tmp_charm), "--format", "json"])
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert "diagnostics" in data
        assert data["total"] > 0

    def test_select_filter(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"type": "bundle", "name": "test"})
        exit_code = main([str(tmp_charm), "--select", "METADATA"])
        # Bundles skip every METADATA rule, so with only METADATA selected,
        # no diagnostics → exit 0.
        assert exit_code == 0

    def test_select_overrides_config_ignore(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        (tmp_charm / "pyproject.toml").write_text('[tool.charmlint]\nignore = ["METADATA-001"]\n')
        main([str(tmp_charm), "--format", "json"])
        data = json.loads(capsys.readouterr().out)
        assert not [d for d in data["diagnostics"] if d["rule_id"] == "METADATA-001"]
        main([str(tmp_charm), "--format", "json", "--select", "METADATA-001"])
        data = json.loads(capsys.readouterr().out)
        assert [d for d in data["diagnostics"] if d["rule_id"] == "METADATA-001"]

    def test_select_wider_than_config_select(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        (tmp_charm / "pyproject.toml").write_text('[tool.charmlint]\nselect = ["METADATA-001"]\n')
        main([str(tmp_charm), "--format", "json", "--select", "METADATA"])
        rule_ids = {d["rule_id"] for d in json.loads(capsys.readouterr().out)["diagnostics"]}
        assert {"METADATA-001", "METADATA-002"} <= rule_ids

    def test_select_narrower_than_config_select(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        (tmp_charm / "pyproject.toml").write_text('[tool.charmlint]\nselect = ["METADATA"]\n')
        main([str(tmp_charm), "--format", "json", "--select", "METADATA-002"])
        rule_ids = {d["rule_id"] for d in json.loads(capsys.readouterr().out)["diagnostics"]}
        assert rule_ids == {"METADATA-002"}

    def test_select_overrides_config_select_and_ignore(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        (tmp_charm / "pyproject.toml").write_text(
            '[tool.charmlint]\nselect = ["METADATA-001"]\nignore = ["METADATA-002"]\n'
        )
        main([str(tmp_charm), "--format", "json", "--select", "METADATA-002"])
        rule_ids = {d["rule_id"] for d in json.loads(capsys.readouterr().out)["diagnostics"]}
        assert rule_ids == {"METADATA-002"}

    def test_select_and_ignore_contradict_on_command_line(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        exit_code = main([str(tmp_charm), "--select", "METADATA-001", "--ignore", "METADATA-001"])
        assert exit_code == 2
        assert "--select and --ignore both cover: METADATA-001" in capsys.readouterr().err

    def test_ignore_beats_a_category_select(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        argv = [str(tmp_charm), "--format", "json", "--select", "METADATA"]
        main([*argv, "--ignore", "METADATA-001"])
        rule_ids = {d["rule_id"] for d in json.loads(capsys.readouterr().out)["diagnostics"]}
        assert "METADATA-001" not in rule_ids
        assert "METADATA-002" in rule_ids

    def test_ignore_mutes_a_config_select(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        (tmp_charm / "pyproject.toml").write_text(
            '[tool.charmlint]\nselect = ["METADATA-001", "METADATA-002"]\n'
        )
        exit_code = main([str(tmp_charm), "--format", "json", "--ignore", "METADATA-001"])
        assert exit_code != 2
        data = json.loads(capsys.readouterr().out)
        rule_ids = {d["rule_id"] for d in data["diagnostics"]}
        assert "METADATA-001" not in rule_ids
        assert "METADATA-002" in rule_ids

    def test_ignore_filter(self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        main([str(tmp_charm), "--format", "json", "--ignore", "METADATA-001"])
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        meta_diags = [d for d in data["diagnostics"] if d["rule_id"] == "METADATA-001"]
        assert not meta_diags

    def test_severity_filter(self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        main([str(tmp_charm), "--format", "json", "--min-severity", "error"])
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["diagnostics"]
        assert {d["severity"] for d in data["diagnostics"]} == {"error"}
        # ...and there was something for the filter to remove.
        assert lint(tmp_charm).warning_count

    def test_strict_mode(self, tmp_charm: pathlib.Path):
        make_full_charm(tmp_charm)
        # --strict only changes the exit code when there are warnings and no
        # errors, so check the fixture still gives that before relying on it.
        report = lint(tmp_charm)
        assert report.error_count == 0
        assert report.warning_count > 0
        exit_code_normal = main([str(tmp_charm)])
        assert exit_code_normal == 0
        exit_code_strict = main([str(tmp_charm), "--strict"])
        assert exit_code_strict == 1

    def test_strict_mode_keeps_2_for_failing_to_run(
        self, tmp_path: pathlib.Path, tmp_charm: pathlib.Path
    ):
        # --strict findings exit 1, so 2 still means charmlint couldn't run,
        # even on a charm whose warnings would otherwise fail the run.
        make_full_charm(tmp_charm)
        assert main(["/nonexistent/path", "--strict"]) == 2
        assert main([str(tmp_charm), "--strict", "--select", "NOT-A-RULE"]) == 2
        bad_config = tmp_path / "bad.toml"
        bad_config.write_text("this is not toml = = =\n")
        assert main([str(tmp_charm), "--strict", "--config", str(bad_config)]) == 2

    def test_version(self, capsys: pytest.CaptureFixture[str]):
        with pytest.raises(SystemExit) as exc_info:
            main(["--version"])
        assert exc_info.value.code == 0
        assert capsys.readouterr().out.startswith("charmlint ")


class TestCLIOptions:
    """The flags that shape output and config, each of which a test should notice breaking."""

    @pytest.fixture
    def charm(self, tmp_charm: pathlib.Path) -> pathlib.Path:
        # METADATA-001 is an error, and has a reference URL.
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        return tmp_charm

    @staticmethod
    def _as_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
        # capsys replaces stdout with something that isn't a terminal, so
        # colour is off unless we say otherwise. It only does that once the
        # test body starts, so this can't be a fixture.
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    def test_colour_on_a_terminal(
        self,
        charm: pathlib.Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ):
        self._as_terminal(monkeypatch)
        main([str(charm)])
        assert "\033[" in capsys.readouterr().out

    @pytest.mark.parametrize("flag", ["--no-colour", "--no-color"])
    def test_no_colour_flag(
        self,
        charm: pathlib.Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        flag: str,
    ):
        self._as_terminal(monkeypatch)
        main([str(charm), flag])
        assert "\033[" not in capsys.readouterr().out

    def test_no_color_environment_variable(
        self,
        charm: pathlib.Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ):
        self._as_terminal(monkeypatch)
        monkeypatch.setenv("NO_COLOR", "1")
        main([str(charm)])
        assert "\033[" not in capsys.readouterr().out

    def test_json_is_never_coloured(
        self,
        charm: pathlib.Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ):
        self._as_terminal(monkeypatch)
        main([str(charm), "--format", "json"])
        captured = capsys.readouterr().out
        assert "\033[" not in captured
        json.loads(captured)

    def test_json_carries_hint_and_reference_url(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        # CHARMCRAFT-003 on a dispatch whose entrypoint is missing reports all
        # three, and the hint is the field the JSON only includes when set.
        write_charmcraft_yaml(tmp_charm, {"name": "x"})
        (tmp_charm / "dispatch").write_text("#!/bin/sh\nexec ./src/charm.py\n")
        main([str(tmp_charm), "--format", "json", "--select", "CHARMCRAFT-003"])
        [diagnostic] = json.loads(capsys.readouterr().out)["diagnostics"]
        assert diagnostic["fix_hint"]
        assert diagnostic["reference_url"].startswith("https://")
        assert diagnostic["path"] == "dispatch"

    def test_explicit_config_is_used(
        self, charm: pathlib.Path, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        config = tmp_path / "elsewhere.toml"
        config.write_text('ignore = ["METADATA-001"]\n')
        main([str(charm), "--format", "json", "--config", str(config)])
        rule_ids = {d["rule_id"] for d in json.loads(capsys.readouterr().out)["diagnostics"]}
        assert rule_ids
        assert "METADATA-001" not in rule_ids

    def test_missing_explicit_config_is_an_error(
        self, charm: pathlib.Path, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        assert main([str(charm), "--config", str(tmp_path / "nope.toml")]) == 2
        assert "nope.toml" in capsys.readouterr().err

    def test_quiet_drops_the_summary_but_not_the_findings(
        self, charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        main([str(charm)])
        loud = capsys.readouterr().out
        main([str(charm), "--quiet"])
        quiet = capsys.readouterr().out
        assert "Found " in loud
        assert "Found " not in quiet
        assert "METADATA-001" in quiet

    def test_quiet_drops_the_empty_state_message(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        make_full_charm(tmp_charm)
        main([str(tmp_charm), "--select", "METADATA-001"])
        assert "No issues found" in capsys.readouterr().err
        main([str(tmp_charm), "--select", "METADATA-001", "--quiet"])
        assert capsys.readouterr().err == ""

    def test_verbose_names_the_config_file(
        self, charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        (charm / "charmlint.toml").write_text('ignore = ["STRUCTURE"]\n')
        main([str(charm)])
        assert "Loaded config from" not in capsys.readouterr().err
        main([str(charm), "--verbose"])
        assert f"Loaded config from {charm / 'charmlint.toml'}" in capsys.readouterr().err

    def test_python_dash_m(self, charm: pathlib.Path):
        # The exit code has to survive cli_entry's sys.exit, not just main().
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            [sys.executable, "-m", "charmlint", str(charm)], capture_output=True, text=True
        )
        assert result.returncode == 1, result.stderr
        assert "METADATA-001" in result.stdout


class TestVersionIsLazy:
    """``importlib.metadata`` must not be imported unless ``--version`` is used."""

    def test_importlib_metadata_not_imported_by_a_lint(self, tmp_charm: pathlib.Path):
        # In a subprocess, because this test session has imported plenty already.
        code = textwrap.dedent("""
            import sys
            from charmlint._cli import main
            main([sys.argv[1]])
            assert "importlib.metadata" not in sys.modules
        """)
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            [sys.executable, "-c", code, str(tmp_charm)], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

    def test_version_attribute_still_works(self):
        assert re.match(r"\d+\.\d+", charmlint.__version__)

    def test_unknown_attribute_raises(self):
        with pytest.raises(AttributeError):
            charmlint.nonexistent  # ruff: ignore[useless-expression]
