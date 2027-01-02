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
from tests.conftest import make_full_charm, write_charm_source, write_charmcraft_yaml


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

    @pytest.mark.parametrize("multi_charm", [False, True])
    def test_text_and_json_report_the_same_path(
        self,
        tmp_path: pathlib.Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        multi_charm: bool,
    ):
        root = tmp_path / "repo"
        charm = root / "charms" / "one" if multi_charm else root
        for charm_dir in (charm, root / "charms" / "two") if multi_charm else (charm,):
            (charm_dir / "src").mkdir(parents=True)
            write_charmcraft_yaml(charm_dir, {"name": charm_dir.name})
        write_charm_source(charm, "def a(self, event):\n    event.defer()\n    self.more()\n")
        expected = "charms/one/src/charm.py" if multi_charm else "src/charm.py"
        # The path doesn't depend on where charmlint is run from.
        monkeypatch.chdir(tmp_path)
        args = ["repo", "--select", "CORRECTNESS-001", "--no-colour"]

        main(args)
        assert capsys.readouterr().out.startswith(f"{expected}:2 CORRECTNESS-001 ")
        main([*args, "--format", "json"])
        (diagnostic,) = json.loads(capsys.readouterr().out)["diagnostics"]
        assert (diagnostic["path"], diagnostic["line"]) == (expected, 2)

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

    @pytest.mark.parametrize("flag", ["--select", "--ignore"])
    def test_empty_selector_tokens_are_skipped(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str], flag: str
    ):
        # A trailing or doubled comma is easy to type (or to produce when
        # building the list in a script) and names nothing.
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        exit_code = main([str(tmp_charm), "--format", "json", flag, ",METADATA-001,, "])
        captured = capsys.readouterr()
        assert exit_code != 2, captured.err
        rule_ids = {d["rule_id"] for d in json.loads(captured.out)["diagnostics"]}
        assert ("METADATA-001" in rule_ids) is (flag == "--select")

    def test_unknown_selector_is_named_alongside_empty_tokens(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        exit_code = main([str(tmp_charm), "--select", "METADATA,NOPE,"])
        assert exit_code == 2
        assert "NOPE" in capsys.readouterr().err

    @pytest.mark.parametrize("value", ["", " ", ",", " , ,"])
    def test_select_naming_nothing_is_an_error(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str], value: str
    ):
        # It could mean select nothing, everything, or the config's select.
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        exit_code = main([str(tmp_charm), "--select", value])
        assert exit_code == 2
        assert "--select names no rules" in capsys.readouterr().err

    @pytest.mark.parametrize("value", ["", ",", " , ,"])
    def test_ignore_naming_nothing_ignores_nothing(
        self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str], value: str
    ):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        exit_code = main([str(tmp_charm), "--format", "json", "--ignore", value])
        captured = capsys.readouterr()
        assert exit_code != 2, captured.err
        rule_ids = {d["rule_id"] for d in json.loads(captured.out)["diagnostics"]}
        assert "METADATA-001" in rule_ids

    def test_severity_filter(self, tmp_charm: pathlib.Path, capsys: pytest.CaptureFixture[str]):
        write_charmcraft_yaml(tmp_charm, {"display-name": "X"})
        main([str(tmp_charm), "--format", "json", "--min-severity", "error"])
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        for d in data["diagnostics"]:
            assert d["severity"] == "error"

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
