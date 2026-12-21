"""Tests for ``.github/release/release-facts.py``, which reads the reference documentation."""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

from charmlint._rules import get_all_rules

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / ".github" / "release" / "release-facts.py"
_spec = importlib.util.spec_from_file_location("release_facts", _SCRIPT)
assert _spec is not None and _spec.loader is not None
release_facts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_facts)

_CLI = "# Command line\n\n## Exit codes\n\n0 means no errors.\n"
_RULES = "# Rules\n\n### FEATURES-009 no-assumes-k8s-api\n\nA warning.\n"


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, root: pathlib.Path, commits: str
) -> None:
    path = tmp_path / "commits.txt"
    path.write_text(commits)
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.argv", ["release-facts.py", str(path)])
    release_facts.main()


def test_every_rule_has_an_entry():
    reference = (_ROOT / "docs" / "reference" / "rules.md").read_text()
    assert set(release_facts.rule_entries(reference)) == {r.id for r in get_all_rules().values()}


def test_real_documentation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    _run(monkeypatch, tmp_path, _ROOT, "feat: add FEATURES-009")
    out = capsys.readouterr().out
    assert "`--strict`" in out.partition("## Rules")[0]
    assert "/reference/rules/#features-009-no-assumes-k8s-api\n" in out
    assert "FEATURES-008 (" not in out


@pytest.mark.parametrize(
    ("cli", "rules", "message"),
    [
        (_CLI.replace("Exit codes", "Exit status"), _RULES, "No 'Exit codes' section"),
        (_CLI, _RULES.replace("no-assumes-k8s-api", "`no-assumes-k8s-api`"), "No rule headings"),
    ],
)
def test_changed_heading_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, cli: str, rules: str, message: str
):
    reference = tmp_path / "docs" / "reference"
    reference.mkdir(parents=True)
    (reference / "cli.md").write_text(cli)
    (reference / "rules.md").write_text(rules)
    with pytest.raises(SystemExit, match=message):
        _run(monkeypatch, tmp_path, tmp_path, "feat: add FEATURES-009")
