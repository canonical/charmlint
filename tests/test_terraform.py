"""Tests for finding and parsing a charm's Terraform modules."""

import pathlib
import textwrap

import pytest

from charmlint import _linter, _terraform
from charmlint._cli import main
from charmlint._config import LintConfig
from charmlint._models import CharmContext, Diagnostic, Severity, TerraformBlock, TerraformModule
from charmlint._rules import _base
from tests.conftest import make_full_charm

_APPLICATION = 'resource "juju_application" "app" {\n  name = "app"\n}\n'


def _write(directory: pathlib.Path, name: str, text: str) -> pathlib.Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(textwrap.dedent(text))
    return path


def _load_one(charm_dir: pathlib.Path) -> TerraformModule:
    (module,) = _terraform.load_modules(charm_dir)
    return module


def _parse_block(tmp_path: pathlib.Path, text: str) -> TerraformBlock:
    _write(tmp_path, "main.tf", text)
    (block,) = _load_one(tmp_path).blocks
    return block


class TestFindModules:
    @pytest.mark.parametrize(
        "directory", ["terraform", "terraform/charm", "terraform/product/modules/redis", "."]
    )
    def test_found(self, tmp_path: pathlib.Path, directory: str):
        _write(tmp_path / directory, "main.tf", "")
        assert _terraform.find_modules(tmp_path) == [tmp_path / directory]

    @pytest.mark.parametrize(
        "directory",
        [
            "tests/terraform",
            "terraform/tests",
            "terraform/examples/basic",
            "terraform/.terraform/modules/app",
            "terraform/charm/examples",
        ],
    )
    def test_skipped(self, tmp_path: pathlib.Path, directory: str):
        _write(tmp_path / directory, "main.tf", "")
        assert _terraform.find_modules(tmp_path) == []

    def test_needs_main_tf(self, tmp_path: pathlib.Path):
        _write(tmp_path / "terraform", "variables.tf", "")
        assert _terraform.find_modules(tmp_path) == []

    def test_nested_modules_are_separate(self, tmp_path: pathlib.Path):
        _write(tmp_path / "terraform", "main.tf", _APPLICATION)
        _write(tmp_path / "terraform" / "charm", "main.tf", 'variable "x" {}')
        modules = _terraform.load_modules(tmp_path)
        assert [(m.path, len(m.blocks)) for m in modules] == [
            ("terraform", 1),
            ("terraform/charm", 1),
        ]


class TestParse:
    def test_every_file_in_the_module(self, tmp_path: pathlib.Path):
        _write(tmp_path / "terraform", "main.tf", _APPLICATION)
        _write(tmp_path / "terraform", "outputs.tf", '\noutput "application" {}\n')
        (output,) = _load_one(tmp_path).find("output")
        assert (output.source, output.line) == ("terraform/outputs.tf", 2)

    def test_lines(self, tmp_path: pathlib.Path):
        block = _parse_block(
            tmp_path,
            """\
            # A comment.
            output "provides" {
              description = "Endpoints"
              value = {
                metrics = "metrics-endpoint"
                "tls"   = "certificates"
              }
            }
            """,
        )
        assert (block.type, block.labels, block.line) == ("output", ("provides",), 2)
        assert block.arguments.get("description").line == 3
        value = block.arguments.get("value")
        assert value.line == 4
        assert [(key, node.value, node.line) for key, node in value.items()] == [
            ("metrics", "metrics-endpoint", 5),
            ("tls", "certificates", 6),
        ]

    def test_list_elements_have_lines(self, tmp_path: pathlib.Path):
        block = _parse_block(tmp_path, 'locals {\n  a = [\n    "x",\n    { b = 1 },\n  ]\n}\n')
        node = block.arguments.get("a")
        assert node.value == ["x", {"b": 1}]
        assert node.elements is not None
        assert [element.line for element in node.elements] == [3, 4]

    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ('"text"', "text"),
            ("1", 1),
            ("true", True),
            ("null", None),
            ("{}", {}),
            ("[]", []),
            ("string", "${string}"),
            ("list(string)", "${list(string)}"),
            ('[name, "name"]', ["${name}", "name"]),
            ('{ name = name, "other" = "name" }', {"name": "${name}", "other": "name"}),
            ("juju_application.app", "${juju_application.app}"),
            ("juju_application.app.name", "${juju_application.app.name}"),
            ('"${var.channel}/stable"', "${var.channel}/stable"),
            ('var.a ? "b" : "c"', '${var.a ? "b" : "c"}'),
            ("{ for k in var.a : k => k }", "${{for k in var.a : k => k}}"),
        ],
    )
    def test_values(self, tmp_path: pathlib.Path, expression: str, expected: object):
        block = _parse_block(tmp_path, f"locals {{\n  a = {expression}\n}}\n")
        assert block.arguments.get("a").value == expected

    def test_nested_blocks(self, tmp_path: pathlib.Path):
        block = _parse_block(
            tmp_path,
            """\
            terraform {
              required_providers {
                juju = {
                  source  = "juju/juju"
                  version = ">= 1.0.0"
                }
              }
            }
            """,
        )
        (providers,) = block.blocks
        assert providers.type == "required_providers"
        version = providers.arguments.get("juju").get("version")
        assert (version.value, version.line, version.source) == (">= 1.0.0", 5, "main.tf")

    def test_byte_order_mark(self, tmp_path: pathlib.Path):
        (tmp_path / "main.tf").write_text('variable "a" {}\n', encoding="utf-8-sig")
        (block,) = _load_one(tmp_path).blocks
        assert (block.labels, block.line) == (("a",), 1)

    def test_syntax_error(self, tmp_path: pathlib.Path):
        _write(tmp_path / "terraform", "main.tf", 'variable "a" {\n  = 1\n}\n')
        with pytest.raises(
            _linter._yaml.FileLoadError, match=r"main\.tf: could not parse \(line 2\)"
        ):
            _terraform.load_modules(tmp_path)

    def test_not_utf8(self, tmp_path: pathlib.Path):
        (tmp_path / "main.tf").write_bytes(b"# \xff\n")
        with pytest.raises(_linter._yaml.FileLoadError, match="could not read"):
            _terraform.load_modules(tmp_path)


class TestModule:
    def test_find_by_labels(self, tmp_path: pathlib.Path):
        _write(tmp_path, "main.tf", _APPLICATION + 'resource "juju_secret" "s" {}\n')
        module = _load_one(tmp_path)
        assert [b.labels for b in module.find("resource", "juju_secret")] == [("juju_secret", "s")]
        assert len(list(module.find("resource"))) == 2
        assert not list(module.find("output"))

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (_APPLICATION, True),
            (_APPLICATION + 'data "juju_model" "m" {}\n', True),
            (_APPLICATION + 'resource "juju_model" "m" {}\n', False),
            (_APPLICATION + 'module "other" {\n  source = "./other"\n}\n', False),
            ('variable "a" {}\n', False),
        ],
    )
    def test_is_charm_module(self, tmp_path: pathlib.Path, text: str, expected: bool):
        _write(tmp_path, "main.tf", text)
        assert _load_one(tmp_path).is_charm_module is expected


@pytest.fixture
def terraform_rule(monkeypatch: pytest.MonkeyPatch) -> str:
    """Register a Terraform rule for one test, and return its ID."""
    monkeypatch.setattr(_base, "_RULES", dict(_base._RULES))

    class EveryVariable(_base.Rule):
        category = "TERRAFORM"
        number = 999
        name = "every-variable-for-tests"
        description = "Reports every variable"
        default_severity = Severity.INFO

        def check(self, context: CharmContext) -> list[Diagnostic]:
            return [
                self.diagnostic(block.labels[0], path=block.source, line=block.line)
                for module in context.terraform_modules
                for block in module.find("variable")
            ]

    return "TERRAFORM-999"


class TestLint:
    def _messages(self, charm_dir: pathlib.Path, rule_id: str) -> list[str]:
        return [d.message for d in _linter.lint(charm_dir) if d.rule_id == rule_id]

    def test_rule_sees_the_modules(self, tmp_charm: pathlib.Path, terraform_rule: str):
        make_full_charm(tmp_charm)
        _write(tmp_charm / "terraform", "main.tf", 'variable "a" {}\n')
        assert self._messages(tmp_charm, terraform_rule) == ["a"]

    def test_broken_module_only_stops_the_terraform_rules(
        self, tmp_charm: pathlib.Path, terraform_rule: str
    ):
        make_full_charm(tmp_charm)
        others = [d for d in _linter.lint(tmp_charm) if d.rule_id != terraform_rule]
        assert others
        _write(tmp_charm / "terraform", "main.tf", "variable {{\n")
        _write(tmp_charm / "terraform" / "charm", "main.tf", 'variable "a" {}\n')
        report = _linter.lint(tmp_charm)
        (fatal,) = [d for d in report if d.rule_id == "FATAL"]
        assert (fatal.path, fatal.severity) == ("terraform/main.tf", Severity.ERROR)
        assert [d for d in report if d.rule_id != "FATAL"] == others

    @pytest.mark.usefixtures("terraform_rule")
    def test_broken_module_cannot_be_suppressed(self, tmp_charm: pathlib.Path):
        make_full_charm(tmp_charm)
        _write(tmp_charm / "terraform", "main.tf", "# charmlint: file-ignore\nvariable {{\n")
        assert "FATAL" in {d.rule_id for d in _linter.lint(tmp_charm)}

    def test_not_parsed_without_a_rule_that_needs_it(self, tmp_charm: pathlib.Path):
        make_full_charm(tmp_charm)
        _write(tmp_charm / "terraform", "main.tf", "variable {{\n")
        report = _linter.lint(tmp_charm, LintConfig(select=["METADATA"]))
        assert "FATAL" not in {d.rule_id for d in report}

    def test_suppression_comments(self, tmp_charm: pathlib.Path, terraform_rule: str):
        make_full_charm(tmp_charm)
        _write(
            tmp_charm / "terraform",
            "main.tf",
            f"""\
            variable "a" {{}}  # charmlint: ignore[{terraform_rule}]
            # charmlint: ignore[{terraform_rule}]
            variable "b" {{}}
            variable "c" {{}}
            """,
        )
        assert self._messages(tmp_charm, terraform_rule) == ["c"]

    def test_slash_suppression_comments(self, tmp_charm: pathlib.Path, terraform_rule: str):
        make_full_charm(tmp_charm)
        _write(
            tmp_charm / "terraform",
            "main.tf",
            f"""\
            variable "a" {{}} // charmlint: ignore[{terraform_rule}]
            // charmlint: ignore[{terraform_rule}]
            variable "b" {{}}
            # charmlint: ignore[{terraform_rule}]
            // The reason for it.
            variable "c" {{}}
            variable "d" {{}}
            """,
        )
        assert self._messages(tmp_charm, terraform_rule) == ["d"]

    def test_slash_file_ignore(self, tmp_charm: pathlib.Path, terraform_rule: str):
        make_full_charm(tmp_charm)
        _write(
            tmp_charm / "terraform",
            "main.tf",
            f'// charmlint: file-ignore[{terraform_rule}]\nvariable "a" {{}}\n',
        )
        assert self._messages(tmp_charm, terraform_rule) == []

    def test_file_ignore_after_a_byte_order_mark(
        self, tmp_charm: pathlib.Path, terraform_rule: str
    ):
        make_full_charm(tmp_charm)
        path = _write(tmp_charm / "terraform", "main.tf", "")
        path.write_text(
            f'# charmlint: file-ignore[{terraform_rule}]\nvariable "a" {{}}\n',
            encoding="utf-8-sig",
        )
        assert self._messages(tmp_charm, terraform_rule) == []


class TestExtraNotInstalled:
    @pytest.fixture(autouse=True)
    def _no_parser(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(_terraform, "parser_installed", lambda: False)

    def test_skipped_with_a_note(
        self, tmp_charm: pathlib.Path, terraform_rule: str, capsys: pytest.CaptureFixture[str]
    ):
        make_full_charm(tmp_charm)
        _write(tmp_charm / "terraform", "main.tf", 'variable "a" {}\n')
        assert main([str(tmp_charm)]) == 0
        output = capsys.readouterr()
        assert output.err.count(f"Skipped {terraform_rule}: install charmlint[terraform]") == 1
        assert terraform_rule not in output.out

    def test_no_note_when_quiet(
        self, tmp_charm: pathlib.Path, terraform_rule: str, capsys: pytest.CaptureFixture[str]
    ):
        make_full_charm(tmp_charm)
        _write(tmp_charm / "terraform", "main.tf", "")
        main([str(tmp_charm), "--quiet"])
        assert terraform_rule not in capsys.readouterr().err

    @pytest.mark.usefixtures("terraform_rule")
    def test_nothing_skipped_without_a_module(self, tmp_charm: pathlib.Path):
        make_full_charm(tmp_charm)
        assert _linter.lint(tmp_charm).skipped_terraform == []

    def test_nothing_skipped_when_the_rule_is_ignored(
        self, tmp_charm: pathlib.Path, terraform_rule: str
    ):
        make_full_charm(tmp_charm)
        _write(tmp_charm / "terraform", "main.tf", "")
        assert _linter.lint(tmp_charm, LintConfig(ignore=[terraform_rule])).skipped_terraform == []
