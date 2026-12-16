"""Tests for charmlint._yaml and the Yaml value model."""

import pathlib

import pytest
import yaml

from charmlint import _yaml
from charmlint._models import Yaml


def _write(tmp_path: pathlib.Path, name: str, content: str) -> pathlib.Path:
    path = tmp_path / name
    path.write_text(content)
    return path


class TestLoad:
    """Loading a file into a provenance-carrying tree."""

    def test_absent_file(self, tmp_path: pathlib.Path):
        node = _yaml.load(tmp_path / "charmcraft.yaml")
        assert not node.present
        assert node.value is None
        assert node.source == "charmcraft.yaml"

    def test_empty_file(self, tmp_path: pathlib.Path):
        # An empty file composes to nothing, which is the same "no metadata
        # here" state as a file that isn't there at all.
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", ""))
        assert not node.present

    def test_values_and_source(self, tmp_path: pathlib.Path):
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", "name: test\nsummary: hi\n"))
        assert node.value == {"name": "test", "summary": "hi"}
        assert node["name"].value == "test"
        assert node["name"].source == "charmcraft.yaml"

    def test_line_is_the_key_line(self, tmp_path: pathlib.Path):
        # A ``noqa`` comment sits on the key's own line, so that is the line
        # a value is attributed to — not the line its nested value starts on.
        node = _yaml.load(
            _write(
                tmp_path,
                "charmcraft.yaml",
                "name: test\n# a comment\nconfig:\n  options:\n    port:\n      type: int\n",
            )
        )
        assert node["name"].line == 1
        assert node["config"].line == 3
        assert node["config"]["options"]["port"].line == 5

    def test_line_survives_block_scalars(self, tmp_path: pathlib.Path):
        node = _yaml.load(
            _write(tmp_path, "charmcraft.yaml", "description: |\n  one\n  two\nname: test\n")
        )
        assert node["name"].line == 4

    @pytest.mark.parametrize(
        ("content", "reason"),
        [
            ("name: [unclosed\n", "expected"),
            ("- a\n- b\n", "top-level YAML value is not a mapping"),
            ("just a string\n", "top-level YAML value is not a mapping"),
            ("? [a, b]\n: c\n", "invalid mapping key"),
            ("links: &a\n  - *a\n", "recursive node"),
            ("base: &s 1\nb:\n  <<: *s\n", "expected a mapping or list of mappings for merging"),
            ("a: &a {x: 1}\nb:\n  <<: [*a, 3]\n", "expected a mapping for merging"),
        ],
    )
    def test_broken_file_raises(self, tmp_path: pathlib.Path, content: str, reason: str):
        # A file that is there but broken must never be reported as missing.
        path = _write(tmp_path, "charmcraft.yaml", content)
        with pytest.raises(_yaml.FileLoadError) as excinfo:
            _yaml.load(path)
        assert excinfo.value.path == path
        assert reason in str(excinfo.value)

    def test_duplicate_keys_keep_the_last(self, tmp_path: pathlib.Path):
        # Matches PyYAML's own constructor.
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", "name: first\nname: second\n"))
        assert node["name"].value == "second"
        assert node["name"].line == 2

    def test_non_string_keys(self, tmp_path: pathlib.Path):
        # An unquoted ``on:`` is the boolean True under YAML 1.1. Rules have
        # to cope with that, so the loader must not assume string keys.
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", "on: allowed\n7: x\n"))
        assert node[True].value == "allowed"
        assert node[7].value == "x"
        assert list(node) == [True, 7]

    def test_block_sequence_elements_keep_their_own_line(self, tmp_path: pathlib.Path):
        # A finding about one URL in a list should anchor to that URL, so a
        # ``noqa`` beside it silences that element and not its neighbours.
        node = _yaml.load(
            _write(
                tmp_path,
                "charmcraft.yaml",
                "name: test\nlinks:\n  website:\n    - https://a.example\n    - https://b.example\n",
            )
        )
        website = node["links"]["website"]
        assert website.value == ["https://a.example", "https://b.example"]
        assert [(e.value, e.line) for e in website.elements or []] == [
            ("https://a.example", 4),
            ("https://b.example", 5),
        ]
        assert all(e.source == "charmcraft.yaml" for e in website.elements or [])

    def test_flow_sequence_elements_share_their_line(self, tmp_path: pathlib.Path):
        # ``[a, b]`` on one line is one line to a reader and to ``noqa``.
        node = _yaml.load(
            _write(
                tmp_path,
                "charmcraft.yaml",
                "name: test\nwebsite: [https://a.example, https://b.example]\n",
            )
        )
        assert [e.line for e in node["website"].elements or []] == [2, 2]

    def test_sequence_of_mappings_is_wrapped_through(self, tmp_path: pathlib.Path):
        node = _yaml.load(
            _write(
                tmp_path,
                "charmcraft.yaml",
                "name: test\nparts:\n  - plugin: dump\n  - plugin: nil\n",
            )
        )
        elements = node["parts"].elements or []
        assert [e["plugin"].value for e in elements] == ["dump", "nil"]
        assert [e["plugin"].line for e in elements] == [3, 4]

    _MERGE_KEYS = """\
actions:
  backup: &act
    description: Back up.
    params:
      target: {type: string}
  restore:
    <<: *act
    description: Restore.
  both:
    <<: [*act, {extra: 1}]
"""

    def test_merge_keys_load_as_pyyaml_does(self, tmp_path: pathlib.Path):
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", self._MERGE_KEYS))
        assert node.value == yaml.safe_load(self._MERGE_KEYS)

    def test_merge_keys_keep_provenance(self, tmp_path: pathlib.Path):
        # A merged-in key points at where it is written (under the anchor);
        # a key the mapping sets itself points at its own line, and wins.
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", self._MERGE_KEYS))
        restore = node["actions"]["restore"]
        assert (restore["description"].value, restore["description"].line) == ("Restore.", 8)
        assert restore["params"].line == 4
        assert "<<" not in restore

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(
                "one: &one {port: 1, host: a}\ntwo: &two {port: 2, path: /}\n"
                "both:\n  <<: [*one, *two]\n",
                id="conflicting-anchors-in-a-list",
            ),
            pytest.param(
                "base: &base {port: 1}\nsvc:\n  port: 2\n  <<: *base\n",
                id="own-key-before-the-merge",
            ),
            pytest.param(
                "base: &base {port: 1}\nmid: &mid\n  <<: *base\n  host: a\n"
                "svc:\n  <<: *mid\n  path: /\n",
                id="merge-of-a-merge",
            ),
            pytest.param(
                "base: &base {port: 1}\nitems:\n  - <<: *base\n    host: a\n  - host: b\n",
                id="in-a-sequence-item",
            ),
            pytest.param(
                "base: &base\n  summary: From the anchor.\n<<: *base\nname: test\n",
                id="at-the-top-level",
            ),
            pytest.param(
                "base: &base {port: 1}\nsvc:\n  '<<': *base\n",
                id="quoted-key-is-not-a-merge",
            ),
        ],
    )
    def test_merge_key_forms_load_as_pyyaml_does(self, tmp_path: pathlib.Path, content: str):
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", content))
        assert node.value == yaml.safe_load(content)

    def test_merge_of_a_merge_keeps_provenance(self, tmp_path: pathlib.Path):
        content = """\
base: &base
  port: 1
mid: &mid
  <<: *base
  host: a
items:
  - <<: *mid
    path: /
"""
        node = _yaml.load(_write(tmp_path, "charmcraft.yaml", content))
        (item,) = node["items"].elements or []
        assert [(key, item[key].line) for key in item] == [("port", 2), ("host", 5), ("path", 8)]


class TestMerge:
    """Merging charmcraft.yaml with a legacy metadata.yaml."""

    def test_primary_wins_and_fallback_fills_in(self, tmp_path: pathlib.Path):
        primary = _yaml.load(_write(tmp_path, "charmcraft.yaml", "name: from-charmcraft\n"))
        fallback = _yaml.load(
            _write(tmp_path, "metadata.yaml", "name: from-metadata\nsummary: hi\n")
        )
        merged = _yaml.merge(primary, fallback)
        assert merged["name"].value == "from-charmcraft"
        assert merged["summary"].value == "hi"

    def test_merged_keys_keep_their_own_file(self, tmp_path: pathlib.Path):
        primary = _yaml.load(_write(tmp_path, "charmcraft.yaml", "name: test\ntype: charm\n"))
        fallback = _yaml.load(
            _write(tmp_path, "metadata.yaml", "summary: s\nseries:\n  - focal\n")
        )
        merged = _yaml.merge(primary, fallback)
        # The merged mapping as a whole still belongs to charmcraft.yaml...
        assert merged.source == "charmcraft.yaml"
        assert merged["name"].source == "charmcraft.yaml"
        # ...but each merged-in key names the file that declares it, which
        # is what lets a diagnostic anchor to the right line.
        assert merged["series"].source == "metadata.yaml"
        assert merged["series"].line == 2

    def test_absent_sides(self, tmp_path: pathlib.Path):
        primary = _yaml.load(_write(tmp_path, "charmcraft.yaml", "name: test\n"))
        absent = _yaml.load(tmp_path / "metadata.yaml")
        assert _yaml.merge(primary, absent)["name"].value == "test"
        assert _yaml.merge(absent, primary)["name"].value == "test"


class TestOptionType:
    """Reading the type a config option declares."""

    def test_string_type(self, tmp_path: pathlib.Path):
        option = _yaml.load(_write(tmp_path, "config.yaml", "type: int\n"))
        assert _yaml.option_type(option) == "int"

    @pytest.mark.parametrize(
        "content", ["{}\n", "type: [int]\n", "type: {of: int}\n", "type: 1\n"]
    )
    def test_no_string_type(self, tmp_path: pathlib.Path, content: str):
        option = _yaml.load(_write(tmp_path, "config.yaml", content))
        assert _yaml.option_type(option) is None


class TestYamlNode:
    """The lookup behaviour rules rely on."""

    @pytest.fixture
    def node(self, tmp_path: pathlib.Path) -> Yaml:
        return _yaml.load(
            _write(
                tmp_path,
                "charmcraft.yaml",
                "name: test\nsummary:\nlinks:\n  issues: https://example.com\nseries: []\n",
            )
        )

    def test_get_missing_returns_absent_node(self, node: Yaml):
        missing = node.get("nope")
        assert not missing.present
        assert missing.line is None
        # An absent node still names a file, so a rule reporting the absence
        # can point at one.
        assert missing.source == "charmcraft.yaml"

    def test_present_distinguishes_null_from_missing(self, node: Yaml):
        # ``summary:`` with no value is present; a rule that cares about the
        # difference (an explicit ``default: ""`` is still a default) can ask.
        assert node.get("summary").present
        assert node.get("summary").value is None
        assert not node.get("nope").present

    def test_truthiness_is_the_value(self, node: Yaml):
        assert node.get("name")
        assert not node.get("summary")
        assert not node.get("nope")
        assert not node.get("series")

    def test_get_chains_through_missing_and_non_mappings(self, node: Yaml):
        assert node.get("links").get("issues").value == "https://example.com"
        # Neither a missing key nor a scalar raises when looked through.
        assert not node.get("nope").get("deeper").present
        assert not node.get("name").get("deeper").present

    def test_contains_and_iteration(self, node: Yaml):
        assert "summary" in node
        assert "nope" not in node
        assert list(node) == ["name", "summary", "links", "series"]

    def test_items_is_empty_for_a_non_mapping(self, node: Yaml):
        # This is what replaces the per-rule ``isinstance(..., dict)`` guards:
        # a malformed section yields no findings rather than a crash.
        assert list(node.get("series").items()) == []
        assert list(node.get("nope").items()) == []

    def test_a_sequence_is_not_a_mapping(self, node: Yaml):
        # Sequences carry provenance through ``elements``, but the mapping
        # lookups stay mapping-only: a section written as a list is malformed
        # to a rule that wants names, rather than yielding list indices.
        series = node.get("series")
        assert series.elements == []
        assert list(series.items()) == []
        assert list(series) == []
        assert 0 not in series

    def test_elements_is_none_for_a_non_sequence(self, node: Yaml):
        # ``None`` (not a sequence) is distinct from ``[]`` (an empty one).
        assert node.get("name").elements is None
        assert node.get("links").elements is None
        assert node.get("nope").elements is None

    def test_getitem_raises_for_a_missing_key(self, node: Yaml):
        with pytest.raises(KeyError):
            node["nope"]


class TestPartPlugin:
    """The plugin a parts entry builds with."""

    def _part(self, tmp_path: pathlib.Path, part: str) -> Yaml:
        loaded = _yaml.load(_write(tmp_path, "charmcraft.yaml", f"parts:\n  {part}\n"))
        ((_, value),) = loaded.get("parts").items()
        return value

    def test_named_plugin(self, tmp_path: pathlib.Path):
        assert (
            _yaml.part_plugin("my-charm", self._part(tmp_path, "my-charm: {plugin: uv}")) == "uv"
        )

    @pytest.mark.parametrize("part", ["uv: {}", "uv: {plugin: null}", "uv: {plugin: ''}"])
    def test_empty_plugin_falls_back_to_the_part_name(self, tmp_path: pathlib.Path, part: str):
        assert _yaml.part_plugin("uv", self._part(tmp_path, part)) == "uv"

    @pytest.mark.parametrize("part", ["charm: {plugin: [uv]}", "charm: {plugin: {a: b}}"])
    def test_non_string_plugin_is_none(self, tmp_path: pathlib.Path, part: str):
        assert _yaml.part_plugin("charm", self._part(tmp_path, part)) is None

    def test_non_string_part_name_is_none(self, tmp_path: pathlib.Path):
        # An unquoted ``on:`` key is the boolean ``True`` under YAML 1.1.
        assert _yaml.part_plugin(True, self._part(tmp_path, "on: {}")) is None
