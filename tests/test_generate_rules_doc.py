"""Tests for the RST-to-Markdown rewriting in ``tools/generate_rules_doc.py``."""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

from charmlint._rules import get_all_rules

_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "tools" / "generate_rules_doc.py"
_spec = importlib.util.spec_from_file_location("generate_rules_doc", _SCRIPT)
assert _spec is not None and _spec.loader is not None
generate_rules_doc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generate_rules_doc)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("plain *emphasis* stays", "plain *emphasis* stays"),
        ("a ``literal`` here", "a `literal` here"),
        ("a ``wrapped\n    literal`` here", "a `wrapped literal` here"),
        ("see :data:`_NAME`", "see `_NAME`"),
        ("see :class:`~ops.CharmBase`", "see `ops.CharmBase`"),
        ("say so once::\n\n    code", "say so once:\n\n    code"),
        ("Example ::\n\n    code", "Example\n\n    code"),
    ],
)
def test_markdown(text: str, expected: str):
    assert generate_rules_doc.markdown(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Missing 'name' field", "Missing `name` field"),
        (
            "Empty or missing 'display-name'/'title' field",
            "Empty or missing `display-name`/`title` field",
        ),
        ("runs 'craftctl default' for", "runs `craftctl default` for"),
        (
            "'website' link points to the charm's own page",
            "`website` link points to the charm's own page",
        ),
        (
            "Config option's default value contradicts its type",
            "Config option's default value contradicts its type",
        ),
        ("The charm's 'name' field", "The charm's `name` field"),
        ("The charm's and the units' names", "The charm's and the units' names"),
        ("Missing 'name doesn't parse", "Missing 'name doesn't parse"),
        ("An empty '' default", "An empty '' default"),
    ],
)
def test_description(text: str, expected: str):
    assert generate_rules_doc.description(text) == expected


@pytest.mark.parametrize("needs_network", [True, False])
def test_entry_says_when_a_rule_needs_the_network(
    monkeypatch: pytest.MonkeyPatch, needs_network: bool
):
    rule = get_all_rules()["METADATA-001"]
    monkeypatch.setattr(rule, "needs_network", needs_network)
    assert (
        "only runs when the network is turned on" in generate_rules_doc.entry(rule)
    ) is needs_network
