"""Tests for charmcraft-compatible rules."""

import contextlib
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable

import pytest

from charmlint._git import _index_mode, _varint
from charmlint._linter import lint
from charmlint._models import CharmContext, Diagnostic, LintReport, Severity
from charmlint._rules.charmcraft_compat import Entrypoint
from tests.conftest import write_charm_source, write_charmcraft_yaml

_OPS_MAIN = "import ops\n\nops.main(ops.CharmBase)\n"


class TestDeprecatedSeries:
    """Tests for CHARMCRAFT-001 — deprecated 'series' attribute."""

    def test_series_present_is_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "series": ["focal"]})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-001"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert diags[0].path == "charmcraft.yaml"
        assert diags[0].fix_hint == "Remove 'series' and use 'base' or 'platforms'"

    def test_no_series(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        report = lint(tmp_charm)
        assert "CHARMCRAFT-001" not in {d.rule_id for d in list(report)}

    def test_series_in_legacy_metadata_yaml(self, tmp_charm: pathlib.Path):
        (tmp_charm / "metadata.yaml").write_text("name: test\nseries: [focal]\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-001"]
        assert len(diags) == 1
        assert diags[0].path == "metadata.yaml"
        assert diags[0].line == 2

    def test_noqa_on_the_series_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nseries:  # noqa: CHARMCRAFT-001\n  - focal\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-001" not in {d.rule_id for d in list(report)}

    def test_series_in_the_metadata_half_of_a_split_charm(self, tmp_charm: pathlib.Path):
        """series may sit in either file; the diagnostic must follow it."""
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "metadata.yaml").write_text("summary: s\nseries:\n  - focal\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-001"]
        assert len(diags) == 1
        assert diags[0].path == "metadata.yaml"
        assert diags[0].line == 2


class TestNamingConventions:
    """Tests for CHARMCRAFT-002 — hyphens vs underscores."""

    def test_underscore_config_option(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {"options": {"my_option": {"type": "string"}}},
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-002"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "my_option" in diags[0].message
        assert "my-option" in diags[0].message
        assert diags[0].path == "charmcraft.yaml"

    def test_hyphenated_config_option_ok(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "config": {"options": {"my-option": {"type": "string"}}},
            },
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-002" not in {d.rule_id for d in list(report)}

    def test_noqa_on_the_option_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\n"
            "config:\n"
            "  options:\n"
            "    my_option:  # noqa: CHARMCRAFT-002\n"
            "      type: string\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-002" not in {d.rule_id for d in list(report)}

    def test_noqa_in_legacy_config_yaml(self, tmp_charm: pathlib.Path):
        """Options may come from config.yaml, so the diagnostic must anchor there."""
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "config.yaml").write_text(
            "options:\n  my_option:  # noqa: CHARMCRAFT-002\n    type: string\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-002" not in {d.rule_id for d in list(report)}

    def test_config_in_the_metadata_half_of_a_split_charm(self, tmp_charm: pathlib.Path):
        """A split charm may put its config block in metadata.yaml.

        The diagnostic must anchor to the file that actually declares the
        option, so its line number is meaningful and a ``noqa`` there works.
        """
        (tmp_charm / "charmcraft.yaml").write_text("name: test\ntype: charm\n")
        (tmp_charm / "metadata.yaml").write_text(
            "summary: s\nconfig:\n  options:\n    my_option:\n      type: string\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-002"]
        assert len(diags) == 1
        assert diags[0].path == "metadata.yaml"
        assert diags[0].line == 4

    def test_noqa_in_the_metadata_half_of_a_split_charm(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text("name: test\ntype: charm\n")
        (tmp_charm / "metadata.yaml").write_text(
            "summary: s\nconfig:\n  options:\n"
            "    my_option:  # noqa: CHARMCRAFT-002\n      type: string\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-002" not in {d.rule_id for d in list(report)}

    def test_legacy_config_yaml_diagnostic_anchors_to_config_yaml(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "config.yaml").write_text("options:\n  my_option:\n    type: string\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-002"]
        assert len(diags) == 1
        assert diags[0].path == "config.yaml"
        assert diags[0].line == 2

    def test_empty_config_options_does_not_crash(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "config.yaml").write_text("options:\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-002" not in {d.rule_id for d in list(report)}
        assert "FATAL" not in {d.rule_id for d in list(report)}


def write_dispatch(charm_dir: pathlib.Path, exec_line: str = "exec ./src/charm.py") -> None:
    """Write a dispatch script that execs the given command."""
    (charm_dir / "dispatch").write_text(f"#!/bin/sh\n{exec_line}\n")


def write_entrypoint(charm_dir: pathlib.Path, executable: bool = True) -> None:
    """Write src/charm.py, optionally without the executable bit."""
    entrypoint = charm_dir / "src" / "charm.py"
    entrypoint.write_text("#!/usr/bin/env python3\n")
    entrypoint.chmod(0o755 if executable else 0o644)


class TestEntrypoint:
    """Tests for CHARMCRAFT-003 — entrypoint exists and is executable."""

    def test_missing_entrypoint(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(tmp_charm)
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-003"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert diags[0].path == "dispatch"
        assert "src/charm.py" in diags[0].message

    def test_entrypoint_not_executable(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(tmp_charm)
        write_entrypoint(tmp_charm, executable=False)
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-003"]
        assert len(diags) == 1
        assert "not executable" in diags[0].message
        assert diags[0].path == "src/charm.py"
        assert diags[0].fix_hint == "Run: chmod +x src/charm.py"

    def test_entrypoint_is_a_directory(self, tmp_charm: pathlib.Path):
        # Driven through the rule directly: a directory named charm.py makes
        # the context loader emit FATAL before any rule runs.
        write_dispatch(tmp_charm)
        (tmp_charm / "src" / "charm.py").mkdir()
        diags = Entrypoint().check(CharmContext(charm_dir=tmp_charm))
        assert len(diags) == 1
        assert "not a regular file" in diags[0].message

    def test_executable_entrypoint_ok(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(tmp_charm)
        write_entrypoint(tmp_charm)
        report = lint(tmp_charm)
        assert "CHARMCRAFT-003" not in {d.rule_id for d in list(report)}

    def test_charmcraft_generated_dispatch(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(
            tmp_charm,
            'JUJU_DISPATCH_PATH="${JUJU_DISPATCH_PATH:-$0}" PYTHONPATH="lib:venv" '
            "exec ./src/charm.py",
        )
        write_entrypoint(tmp_charm, executable=False)
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-003"]
        assert len(diags) == 1
        assert diags[0].path == "src/charm.py"

    def test_explicit_interpreter_checks_the_script(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(tmp_charm, "exec ./venv/bin/python3 ./src/charm.py")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-003"]
        assert len(diags) == 1
        assert "src/charm.py" in diags[0].message

    def test_interpreted_entrypoint_needs_no_executable_bit(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(tmp_charm, "exec /usr/bin/env python3 ./src/charm.py")
        write_entrypoint(tmp_charm, executable=False)
        report = lint(tmp_charm)
        assert "CHARMCRAFT-003" not in {d.rule_id for d in list(report)}

    def test_interpreter_invocation_without_exec(self, tmp_charm: pathlib.Path):
        # The pattern the slurm charms use: no exec, interpreter from a variable.
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_dispatch(
            tmp_charm,
            'JUJU_DISPATCH_PATH="${JUJU_DISPATCH_PATH:-$0}" PYTHONPATH=lib:venv '
            "$PYTHON_BIN ./src/charm.py",
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-003"]
        assert len(diags) == 1
        assert "does not exist" in diags[0].message

    @staticmethod
    def _ids(tmp_charm: pathlib.Path) -> list[Diagnostic]:
        return [d for d in list(lint(tmp_charm)) if d.rule_id == "CHARMCRAFT-003"]

    def test_no_dispatch_with_executable_entrypoint(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n")
        assert self._ids(tmp_charm) == []

    def test_no_dispatch_and_no_charm_code(self, tmp_charm: pathlib.Path):
        # A charmcraft.yaml that only publishes libraries, or a charm whose
        # code is copied in at build time.
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        assert self._ids(tmp_charm) == []

    def test_no_dispatch_and_no_entrypoint(self, tmp_charm: pathlib.Path):
        # The charm part charmcraft adds when there are no parts.
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, _OPS_MAIN, filename="main.py")
        [diag] = self._ids(tmp_charm)
        assert diag.severity == Severity.WARNING
        assert "'src/charm.py' does not exist" in diag.message

    def test_no_dispatch_entrypoint_in_a_package(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "parts": {"charm": {}}})
        (tmp_charm / "src" / "charm").mkdir()
        (tmp_charm / "src" / "charm" / "charm.py").write_text(_OPS_MAIN)
        [diag] = self._ids(tmp_charm)
        assert "does not exist" in diag.message

    def test_charm_entrypoint_setting(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "parts": {"charm": {"charm-entrypoint": "src/main.py"}}},
        )
        write_charm_source(tmp_charm, "import ops\n", filename="main.py")
        assert self._ids(tmp_charm) == []

    def test_missing_configured_entrypoint_points_at_the_setting(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nparts:\n  charm:\n    charm-entrypoint: src/missing.py\n"
        )
        write_charm_source(tmp_charm, _OPS_MAIN, filename="main.py")
        [diag] = self._ids(tmp_charm)
        assert "does not exist" in diag.message
        assert diag.severity == Severity.WARNING
        assert (diag.path, diag.line) == ("charmcraft.yaml", 4)

    @pytest.mark.parametrize("entrypoint", ["../shared/charm.py", "/opt/charm.py"])
    def test_entrypoint_outside_the_charm_is_skipped(
        self, tmp_charm: pathlib.Path, entrypoint: str
    ):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "parts": {"charm": {"charm-entrypoint": entrypoint}}},
        )
        write_charm_source(tmp_charm, _OPS_MAIN, filename="main.py")
        assert self._ids(tmp_charm) == []

    def test_charm_plugin_entrypoint_not_executable(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "parts": {"charm": {}}})
        write_charm_source(tmp_charm, "import ops\n", executable=False)
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message
        # charmcraft's own Entrypoint linter fails the pack on this.
        assert diag.severity == Severity.ERROR

    @pytest.mark.parametrize("parts", [{}, None])
    def test_empty_parts_get_the_charm_plugin(self, tmp_charm: pathlib.Path, parts: object):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "parts": parts})
        write_charm_source(tmp_charm, "import ops\n", executable=False)
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message

    @pytest.mark.parametrize("plugin", ["uv", "poetry", "python"])
    def test_venv_plugin_entrypoint_need_not_be_executable(
        self, tmp_charm: pathlib.Path, plugin: str
    ):
        write_charmcraft_yaml(
            tmp_charm, {"name": "test", "parts": {"charm": {"plugin": plugin, "source": "."}}}
        )
        write_charm_source(tmp_charm, "import ops\n", executable=False)
        assert self._ids(tmp_charm) == []

    def test_part_built_from_elsewhere_is_skipped(self, tmp_charm: pathlib.Path):
        # The part may put src/charm.py in the prime directory itself.
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "parts": {"my-charm": {"plugin": "uv", "source": "./charm"}}},
        )
        write_charm_source(tmp_charm, _OPS_MAIN, filename="main.py")
        assert self._ids(tmp_charm) == []

    @pytest.mark.parametrize("plugin", ["uv", "dump"])
    def test_generated_dispatch_entrypoint_missing(self, tmp_charm: pathlib.Path, plugin: str):
        # charmcraft generates the python-run dispatch whatever the plugin.
        write_charmcraft_yaml(
            tmp_charm, {"name": "test", "parts": {"my-charm": {"plugin": plugin, "source": "."}}}
        )
        write_charm_source(tmp_charm, _OPS_MAIN, filename="main.py")
        [diag] = self._ids(tmp_charm)
        assert "'src/charm.py' does not exist" in diag.message
        assert diag.severity == Severity.WARNING

    @pytest.mark.parametrize(
        "setup",
        [
            pytest.param(lambda d: (d / "hooks").mkdir(), id="hooks"),
            pytest.param(lambda d: (d / "layer.yaml").write_text("includes: []\n"), id="layer"),
            pytest.param(
                lambda d: (d / "src" / "layer.yaml").write_text("includes: []\n"), id="src-layer"
            ),
        ],
    )
    def test_hook_charms_skipped(
        self, tmp_charm: pathlib.Path, setup: Callable[[pathlib.Path], object]
    ):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        setup(tmp_charm)
        assert self._ids(tmp_charm) == []

    @pytest.mark.parametrize(
        "data",
        [
            {"type": "bundle"},
            {"name": "test", "parts": {"charm": {"plugin": "reactive", "source": "."}}},
        ],
        ids=["bundle", "reactive"],
    )
    def test_not_built_with_a_generated_dispatch(self, tmp_charm: pathlib.Path, data: dict):
        write_charmcraft_yaml(tmp_charm, data)
        assert self._ids(tmp_charm) == []

    @staticmethod
    def _git(cwd: pathlib.Path, *args: str) -> None:
        git = shutil.which("git")
        if git is None:
            pytest.skip("needs git")
        subprocess.run(  # ruff: ignore[S603]
            [git, "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            # Leave the developer's own git config out of it.
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        )

    def _commit_entrypoint(self, repo: pathlib.Path, charm: pathlib.Path, *init: str) -> None:
        """Commit an entrypoint that is executable on disk but not to git."""
        write_charmcraft_yaml(charm, {"name": "test"})
        write_charm_source(charm, "import ops\n")
        # Neighbours to sort among, and to share a prefix in index version 4.
        write_charm_source(charm, "", filename="a.py")
        write_charm_source(charm, "", filename="charm_helpers.py")
        self._git(repo, "init", "-q", *init)
        self._git(repo, "add", ".")
        self._git(
            repo, "update-index", "--chmod=-x", str(charm.relative_to(repo) / "src/charm.py")
        )

    @pytest.mark.parametrize("version", [2, 3, 4])
    def test_git_mode_beats_working_tree(self, tmp_charm: pathlib.Path, version: int):
        self._commit_entrypoint(tmp_charm, tmp_charm)
        if version > 2:
            # An intent-to-add entry carries the extended flags. It sorts
            # before the entrypoint, so the parser has to get past it.
            write_charm_source(tmp_charm, "", filename="b.py")
            self._git(tmp_charm, "add", "--intent-to-add", "src/b.py")
        self._git(tmp_charm, "update-index", f"--index-version={version}")
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message

    def test_git_executable_mode_beats_working_tree(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm, tmp_charm)
        self._git(tmp_charm, "update-index", "--chmod=+x", "src/charm.py")
        (tmp_charm / "src" / "charm.py").chmod(0o644)
        assert self._ids(tmp_charm) == []

    def test_git_mode_from_the_index_git_index_file_names(
        self, tmp_charm: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ):
        # In a commit hook, the index being committed isn't .git/index.
        self._commit_entrypoint(tmp_charm, tmp_charm)
        shutil.copy(tmp_charm / ".git" / "index", tmp_charm / ".git" / "next-index")
        self._git(tmp_charm, "update-index", "--chmod=+x", "src/charm.py")
        monkeypatch.chdir(tmp_charm)
        monkeypatch.setenv("GIT_INDEX_FILE", ".git/next-index")
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message

    def test_relative_git_index_file_is_relative_to_the_worktree_top(
        self, tmp_charm: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ):
        # git reads a relative GIT_INDEX_FILE from the top of the worktree,
        # wherever it's run from.
        self._commit_entrypoint(tmp_charm, tmp_charm)
        shutil.copy(tmp_charm / ".git" / "index", tmp_charm / ".git" / "next-index")
        self._git(tmp_charm, "update-index", "--chmod=+x", "src/charm.py")
        monkeypatch.chdir(tmp_charm / "src")
        monkeypatch.setenv("GIT_INDEX_FILE", ".git/next-index")
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message

    def test_git_mode_for_a_charm_below_the_repository_root(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm.parent, tmp_charm)
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message

    def test_git_mode_in_a_worktree(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm, tmp_charm)
        self._git(tmp_charm, "commit", "-q", "-m", "charm")
        worktree = tmp_charm.parent / "worktree"
        self._git(tmp_charm, "worktree", "add", "-q", str(worktree))
        (worktree / "src" / "charm.py").chmod(0o755)
        [diag] = self._ids(worktree)
        assert "not executable" in diag.message

    def test_git_mode_in_a_sha256_repository(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm, tmp_charm, "--object-format=sha256")
        [diag] = self._ids(tmp_charm)
        assert "not executable" in diag.message

    def test_split_index_falls_back_to_the_filesystem(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm, tmp_charm)
        self._git(tmp_charm, "update-index", "--split-index")
        assert self._ids(tmp_charm) == []

    def test_split_index_with_the_entrypoint_in_the_main_file(self, tmp_charm: pathlib.Path):
        # An entry added after the split is in the main file, which can also
        # mark shared entries as deleted, so it isn't read on its own.
        self._commit_entrypoint(tmp_charm, tmp_charm)
        self._git(tmp_charm, "update-index", "--force-remove", "src/charm.py")
        self._git(tmp_charm, "update-index", "--split-index")
        # Without this, git folds a change to so small an index straight
        # back into the shared file.
        keep_split = ("-c", "splitIndex.maxPercentChange=100")
        self._git(tmp_charm, *keep_split, "add", "src/charm.py")
        self._git(tmp_charm, *keep_split, "update-index", "--chmod=-x", "src/charm.py")
        assert b"src/charm.py" in (tmp_charm / ".git" / "index").read_bytes()
        assert self._ids(tmp_charm) == []

    def test_git_mode_in_a_sha256_worktree(self, tmp_charm: pathlib.Path):
        # The object format is in the main repository's config.
        self._commit_entrypoint(tmp_charm, tmp_charm, "--object-format=sha256")
        self._git(tmp_charm, "commit", "-q", "-m", "charm")
        worktree = tmp_charm.parent / "worktree"
        self._git(tmp_charm, "worktree", "add", "-q", str(worktree))
        (worktree / "src" / "charm.py").chmod(0o755)
        [diag] = self._ids(worktree)
        assert "not executable" in diag.message

    def test_git_mode_in_a_submodule(self, tmp_charm: pathlib.Path):
        # A submodule's .git file names its git directory relative to itself.
        self._commit_entrypoint(tmp_charm, tmp_charm)
        self._git(tmp_charm, "commit", "-q", "-m", "charm")
        superproject = tmp_charm.parent / "superproject"
        superproject.mkdir()
        self._git(superproject, "init", "-q")
        self._git(
            superproject,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            "-q",
            str(tmp_charm),
            "charm",
        )
        submodule = superproject / "charm"
        assert (submodule / ".git").read_text().startswith("gitdir: ../")
        (submodule / "src" / "charm.py").chmod(0o755)
        [diag] = self._ids(submodule)
        assert "not executable" in diag.message

    @pytest.mark.parametrize(
        "index",
        [
            b"",
            b"DIRC",
            b"DIRC\x00\x00\x00\x02\x00\x00\x00\x05",
            b"DIRC\x00\x00\x00\x09" + bytes(8),
            # Version 4, one entry, then a path-prefix length that never ends.
            b"DIRC\x00\x00\x00\x04\x00\x00\x00\x01" + bytes(62) + b"\x80" * 200_000,
        ],
        ids=["empty", "no-header", "truncated", "unknown-version", "v4-endless-varint"],
    )
    def test_unreadable_index_falls_back_to_the_filesystem(
        self, tmp_charm: pathlib.Path, index: bytes
    ):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n")
        (tmp_charm / ".git").mkdir()
        (tmp_charm / ".git" / "index").write_bytes(index)
        assert self._ids(tmp_charm) == []

    def test_index_varint_stops_once_past_the_limit(self):
        value, offset = _varint(b"\x80" * 1000 + b"\x00", 0, limit=300)
        assert value is None
        assert offset <= 3

    def test_index_v4_long_shared_prefix_is_read_in_linear_time(self):
        # One long path, then entries that each drop one byte and add one.
        # Copying the previous path for each entry took about 40 seconds.
        fixed = bytes(24) + (0o100644).to_bytes(4, "big") + bytes(32) + bytes(2)
        first = fixed + b"\x00" + b"a" * 4_000_000 + b"\0"
        rest = (fixed + b"\x01b\0") * 60_000
        index = b"DIRC" + (4).to_bytes(4, "big") + (60_001).to_bytes(4, "big")
        index += first + rest + bytes(20)
        started = time.monotonic()
        assert _index_mode(index, b"src/charm.py", hash_size=20) is None
        assert time.monotonic() - started < 5

    def test_index_that_is_a_symlink_is_not_read(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm, tmp_charm)
        index = tmp_charm / ".git" / "index"
        index.rename(tmp_charm / ".git" / "real-index")
        index.symlink_to("real-index")
        assert self._ids(tmp_charm) == []

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
    def test_index_that_is_a_fifo_is_not_read(self, tmp_charm: pathlib.Path):
        self._commit_entrypoint(tmp_charm, tmp_charm)
        index = tmp_charm / ".git" / "index"
        recorded = index.read_bytes()
        index.unlink()
        os.mkfifo(index)

        # If the FIFO is ever read, this gives the reader an index that says
        # the entrypoint isn't executable, then ends it, so the test fails
        # rather than hangs.
        def feed():
            # Unread, the FIFO is closed under it: that's the passing case.
            with contextlib.suppress(BrokenPipeError), index.open("wb") as fifo:
                fifo.write(recorded)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            assert self._ids(tmp_charm) == []
        finally:
            # Opening the read end lets an unused feeder finish.
            os.close(os.open(index, os.O_RDONLY | os.O_NONBLOCK))
            feeder.join(timeout=5)

    def test_repository_config_never_runs_a_program(self, tmp_charm: pathlib.Path):
        # git runs core.fsmonitor for commands such as ls-files, so a charm
        # directory someone else prepared could otherwise run what it liked.
        self._commit_entrypoint(tmp_charm, tmp_charm)
        marker = tmp_charm.parent / "ran"
        hook = tmp_charm.parent / "fsmonitor"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        self._git(tmp_charm, "config", "core.fsmonitor", str(hook))
        self._ids(tmp_charm)
        assert not marker.exists()

    def test_symlinked_entrypoint_follows_its_target(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n", filename="real.py")
        (tmp_charm / "src" / "charm.py").symlink_to("real.py")
        self._git(tmp_charm, "init", "-q")
        self._git(tmp_charm, "add", "src/charm.py", "src/real.py")
        assert self._ids(tmp_charm) == []

    def test_dispatch_without_exec(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "dispatch").write_text("#!/bin/sh\necho nothing to do\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-003" not in {d.rule_id for d in list(report)}

    def test_unresolvable_entrypoints_are_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        for exec_line in (
            'exec "$JUJU_CHARM_DIR/src/charm.py"',
            "exec /usr/bin/true",
            "exec ../elsewhere/charm.py",
        ):
            write_dispatch(tmp_charm, exec_line)
            report = lint(tmp_charm)
            assert "CHARMCRAFT-003" not in {d.rule_id for d in list(report)}, exec_line


class TestUnknownTopLevelField:
    """Tests for CHARMCRAFT-004 — unrecognised top-level keys."""

    def test_known_fields_clean(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "type": "charm",
                "summary": "A test charm",
                "description": "Longer description.",
                "base": "ubuntu@24.04",
                "platforms": {"amd64": None},
                "parts": {"charm": {"plugin": "uv"}},
                "requires": {"db": {"interface": "postgresql"}},
                "provides": {"metrics": {"interface": "prometheus_scrape"}},
                "peers": {"cluster": {"interface": "cluster"}},
                "config": {"options": {"port": {"type": "int"}}},
                "actions": {"backup": {"description": "Run backup"}},
                "containers": {"app": {"resource": "app-image"}},
                "resources": {"app-image": {"type": "oci-image"}},
                "storage": {"data": {"type": "filesystem"}},
                "assumes": ["juju >= 3.1"],
                "subordinate": False,
                "charm-libs": [],
                "links": {"documentation": "https://example.com"},
                "extra-bindings": {"admin": {}},
            },
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_typo_detected(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "sumary": "oops"})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "sumary" in diags[0].message

    def test_typo_fix_hint(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "sumary": "oops"})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert diags[0].fix_hint is not None
        assert "summary" in diags[0].fix_hint

    def test_equally_close_candidates_are_all_suggested(self, tmp_charm: pathlib.Path):
        """'maintainere' is one edit from both 'maintainer' and 'maintainers'."""
        (tmp_charm / "metadata.yaml").write_text("name: test\nmaintainere: someone\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].fix_hint == "Did you mean 'maintainer' or 'maintainers'?"

    def test_multiple_unknown(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "sumary": "oops",
                "descrption": "also oops",
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 2
        messages = " ".join(d.message for d in diags)
        assert "sumary" in messages
        assert "descrption" in messages

    def test_completely_unknown_no_hint(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "zzz-nonsense": "value"})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].fix_hint is None

    def test_non_string_key_flagged_without_a_hint(self, tmp_charm: pathlib.Path):
        """An unquoted `on:` key parses to a bool under YAML 1.1, and must not crash."""
        (tmp_charm / "charmcraft.yaml").write_text("name: test\non: true\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].fix_hint is None

    @pytest.mark.parametrize(
        ("key", "value", "hint"),
        [
            ("series", ["focal"], "Remove it; 'base' or 'platforms' sets where the charm runs"),
            ("min-juju-version", "2.9", "Use an 'assumes' entry of 'juju >= <version>' instead"),
            ("contact", "me@example.com", "Use 'links.contact' instead"),
        ],
    )
    def test_replaced_fields_get_their_replacement(
        self, tmp_charm: pathlib.Path, key: str, value: object, hint: str
    ):
        """Charmcraft rejects these here, and moving them to metadata.yaml isn't the fix."""
        write_charmcraft_yaml(tmp_charm, {"name": "test", key: value})
        report = lint(tmp_charm)
        [diag] = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert diag.message == f"Field '{key}' isn't valid in charmcraft.yaml"
        assert diag.fix_hint == hint

    def test_path_is_charmcraft_yaml(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "sumary": "oops"})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert diags[0].path == "charmcraft.yaml"

    def test_path_is_metadata_yaml_for_legacy_charms(self, tmp_charm: pathlib.Path):
        (tmp_charm / "metadata.yaml").write_text("name: test\nsumary: oops\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].path == "metadata.yaml"

    def test_metadata_yaml_specific_fields_not_flagged(self, tmp_charm: pathlib.Path):
        """Fields valid in metadata.yaml but not charmcraft.yaml must not be flagged."""
        (tmp_charm / "metadata.yaml").write_text(
            "name: test\n"
            "display-name: My Charm\n"
            "maintainers:\n  - foo@example.com\n"
            "docs: https://example.com/docs\n"
            "issues: https://example.com/issues\n"
            "source: https://example.com/source\n"
            "website: https://example.com\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_noqa_on_the_key_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nvendor-thing: yes  # noqa: CHARMCRAFT-004\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_noqa_on_a_different_line_does_not_suppress(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test  # noqa: CHARMCRAFT-004\nvendor-thing: yes\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].line == 2

    def test_diagnostic_records_its_line(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text("name: test\n\n# a comment\nsumary: oops\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert diags[0].line == 4

    def test_noqa_in_metadata_yaml_of_a_split_charm(self, tmp_charm: pathlib.Path):
        """The line has to come from the file that declared the key."""
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "metadata.yaml").write_text(
            "summary: s\nvendor-thing: yes  # noqa: CHARMCRAFT-004\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_real_world_metadata_yaml_fields_not_flagged(self, tmp_charm: pathlib.Path):
        """Keys that are rare in the spec but common in published charms.

        Each of these appears in real charms and is valid; flagging them as
        typos would make the rule useless on any legacy charm.
        """
        (tmp_charm / "metadata.yaml").write_text(
            "name: test\n"
            "maintainer: Charmers <charmers@example.com>\n"
            "tags:\n  - misc\n"
            "categories:\n  - misc\n"
            "deployment:\n  type: stateful\n  service: cluster\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_charm_user_not_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "charm-user": "non-root"})
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_schema_only_charmcraft_fields_not_flagged(self, tmp_charm: pathlib.Path):
        """Keys in charmcraft's published schema that are rare in the wild.

        Absent from the corpus these tables were checked against, so they are
        pinned here to stop them regressing back into false positives.
        """
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "adopt-info": "my-part",
                "package-repositories": [{"type": "apt", "ppa": "example/ppa"}],
                "charmhub": {"api-url": "https://api.charmhub.io"},
            },
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_split_metadata_keys_judged_against_their_own_file(self, tmp_charm: pathlib.Path):
        """A charm may split metadata across both files.

        The linter merges them, so each key has to be judged against the set
        for the file it actually came from — otherwise every split-metadata
        charm is flagged for its metadata.yaml-only keys.
        """
        write_charmcraft_yaml(tmp_charm, {"name": "test", "parts": {"charm": {"plugin": "uv"}}})
        (tmp_charm / "metadata.yaml").write_text(
            "display-name: My Charm\ntags:\n  - misc\nmaintainer: Charmers <c@example.com>\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_split_metadata_typo_anchors_to_the_right_file(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "metadata.yaml").write_text("sumary: oops\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].path == "metadata.yaml"
        assert "metadata.yaml" in diags[0].message

    def test_charmcraft_only_fields_flagged_in_metadata_yaml(self, tmp_charm: pathlib.Path):
        """charmcraft.yaml-only fields (parts, charm-libs, links) are flagged in metadata.yaml."""
        (tmp_charm / "metadata.yaml").write_text("name: test\nparts:\n  charm:\n    plugin: uv\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert "parts" in diags[0].message

    def test_metadata_yaml_fields_flagged_in_charmcraft_yaml(self, tmp_charm: pathlib.Path):
        """metadata.yaml-only fields (display-name, maintainers) are flagged in charmcraft.yaml."""
        write_charmcraft_yaml(tmp_charm, {"name": "test", "display-name": "My Charm"})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].message == (
            "Field 'display-name' is valid in metadata.yaml but not charmcraft.yaml"
        )
        # A misplaced field is not a typo, so there is nothing to suggest.
        assert diags[0].fix_hint is None
        assert diags[0].path == "charmcraft.yaml"

    def test_maintainers_flagged_in_charmcraft_yaml(self, tmp_charm: pathlib.Path):
        """'maintainers' is valid in metadata.yaml but not charmcraft.yaml (use links.contact)."""
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "maintainers": ["foo@example.com"]},
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].message == (
            "Field 'maintainers' is valid in metadata.yaml but not charmcraft.yaml"
        )
        assert diags[0].fix_hint is None
        assert diags[0].path == "charmcraft.yaml"

    def test_bases_in_metadata_yaml_flagged(self, tmp_charm: pathlib.Path):
        """'bases' is a charmcraft.yaml key; charmcraft ignores it in metadata.yaml."""
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "metadata.yaml").write_text(
            "summary: s\nbases:\n  - name: ubuntu\n    channel: '22.04'\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].message == (
            "Field 'bases' is valid in charmcraft.yaml but not metadata.yaml"
        )
        assert diags[0].path == "metadata.yaml"
        assert diags[0].line == 2

    def test_platforms_in_metadata_yaml_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        (tmp_charm / "metadata.yaml").write_text("summary: s\nplatforms:\n  amd64:\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert len(diags) == 1
        assert diags[0].message == (
            "Field 'platforms' is valid in charmcraft.yaml but not metadata.yaml"
        )

    def test_legacy_fields_stay_valid_in_metadata_yaml(self, tmp_charm: pathlib.Path):
        """The keys next to bases/platforms in the tables do belong in metadata.yaml."""
        (tmp_charm / "metadata.yaml").write_text(
            "name: test\nseries:\n  - focal\nmin-juju-version: '2.9'\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    @pytest.mark.parametrize("filename", ["charmcraft.yaml", "metadata.yaml"])
    def test_version_is_valid_in_either_file(self, tmp_charm: pathlib.Path, filename: str):
        """Charmcraft accepts 'version' in charmcraft.yaml, though it does nothing with it."""
        (tmp_charm / filename).write_text("name: test\nversion: '1.0'\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-004" not in {d.rule_id for d in list(report)}

    def test_contact_in_metadata_yaml_points_at_maintainers(self, tmp_charm: pathlib.Path):
        """Nothing reads a metadata.yaml 'contact'; its equivalent there is 'maintainers'."""
        (tmp_charm / "metadata.yaml").write_text("name: test\ncontact: me@example.com\n")
        report = lint(tmp_charm)
        [diag] = [d for d in list(report) if d.rule_id == "CHARMCRAFT-004"]
        assert diag.path == "metadata.yaml"
        assert diag.message == "Field 'contact' isn't valid in metadata.yaml"
        assert diag.fix_hint == "Use 'maintainers' instead"


class TestUnknownResourceField:
    """Tests for CHARMCRAFT-005 — unrecognised keys in resource definitions."""

    def test_valid_resource_fields(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "resources": {
                    "app-image": {
                        "type": "oci-image",
                        "description": "App image",
                    },
                    "tarball": {
                        "type": "file",
                        "filename": "app.tar.gz",
                        "description": "Source tarball",
                        "upstream-source": "https://example.com/app.tar.gz",
                    },
                },
            },
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-005" not in {d.rule_id for d in list(report)}

    def test_typo_in_resource(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "resources": {
                    "app-image": {
                        "type": "oci-image",
                        "descrption": "App image",
                    },
                },
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-005"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "descrption" in diags[0].message
        assert "app-image" in diags[0].message

    def test_resource_fix_hint(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "resources": {
                    "img": {"type": "oci-image", "descrption": "typo"},
                },
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-005"]
        assert diags[0].fix_hint is not None
        assert "description" in diags[0].fix_hint

    def test_noqa_on_the_field_line_suppresses(self, tmp_charm: pathlib.Path):
        """A charm keeping a deliberate non-schema field can silence it in place.

        ``auto-fetch`` is the real-world case: a podspec-era convention that
        16 charms in the wild still carry.
        """
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\n"
            "resources:\n"
            "  oci-image:\n"
            "    type: oci-image\n"
            "    auto-fetch: true  # noqa: CHARMCRAFT-005\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-005" not in {d.rule_id for d in list(report)}

    def test_noqa_on_a_different_line_does_not_suppress(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\n"
            "resources:\n"
            "  oci-image:\n"
            "    type: oci-image  # noqa: CHARMCRAFT-005\n"
            "    auto-fetch: true\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-005"]
        assert len(diags) == 1
        assert diags[0].line == 5

    def test_resource_field_diagnostic_records_its_line(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nresources:\n  img:\n    type: oci-image\n    descrption: typo\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-005"]
        assert diags[0].line == 5
        assert diags[0].path == "charmcraft.yaml"

    def test_no_resources_section(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        report = lint(tmp_charm)
        assert "CHARMCRAFT-005" not in {d.rule_id for d in list(report)}

    def test_non_string_resource_key_flagged_without_a_hint(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nresources:\n  img:\n    type: oci-image\n    on: true\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-005"]
        assert len(diags) == 1
        assert diags[0].fix_hint is None

    def test_non_dict_resource_ignored(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "resources": {"img": "not-a-dict"},
            },
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-005" not in {d.rule_id for d in list(report)}


class TestOpsMainCall:
    """Tests for CHARMCRAFT-006 — missing ops.main() call."""

    def test_no_ops_main_is_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-006"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert diags[0].path == "src/charm.py"

    def test_ops_main_call(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(
            tmp_charm,
            "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n\n\nops.main(C)\n",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_legacy_main_import(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(
            tmp_charm,
            "from ops.charm import CharmBase\nfrom ops.main import main\n\n\n"
            "class C(CharmBase):\n    pass\n\n\nmain(C)\n",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_aliased_import(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(
            tmp_charm,
            "import ops as o\n\n\nclass C(o.CharmBase):\n    pass\n\n\no.main.main(C)\n",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_import_ops_main_submodule(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(
            tmp_charm,
            "import ops.main\nfrom ops.charm import CharmBase\n\n\n"
            "class C(CharmBase):\n    pass\n\n\nops.main.main(C)\n",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_main_module_attribute_call(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(
            tmp_charm,
            "from ops import CharmBase, main\n\n\nclass C(CharmBase):\n    pass\n\n\nmain.main(C)\n",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_main_in_another_src_module_still_flags(self, tmp_charm: pathlib.Path):
        # `ops.main()` only runs if it is in the file dispatch execs, so a
        # call in a sibling module doesn't make src/charm.py an entrypoint.
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n")
        write_charm_source(
            tmp_charm,
            "import ops\n\nfrom charm import C\n\nops.main(C)\n",
            filename="entrypoint.py",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" in {d.rule_id for d in list(report)}

    def test_configured_entrypoint_is_used(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "parts": {"charm": {"charm-entrypoint": "src/entrypoint.py"}},
            },
        )
        write_charm_source(tmp_charm, "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n")
        write_charm_source(
            tmp_charm,
            "import ops\n\nfrom charm import C\n\nops.main(C)\n",
            filename="entrypoint.py",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_configured_entrypoint_without_main_is_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "parts": {"charm": {"charm-entrypoint": "src/entrypoint.py"}},
            },
        )
        write_charm_source(
            tmp_charm,
            "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n\n\nops.main(C)\n",
        )
        write_charm_source(tmp_charm, "import ops\n", filename="entrypoint.py")
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-006"]
        assert len(diags) == 1
        assert diags[0].path == "src/entrypoint.py"

    def test_non_python_entrypoint_is_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "parts": {"charm": {"charm-entrypoint": "scripts/entrypoint"}},
            },
        )
        write_charm_source(tmp_charm, "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_missing_entrypoint_is_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_malformed_parts_falls_back_to_default(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "parts": {"charm": ["bundle"]}})
        write_charm_source(tmp_charm, "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" in {d.rule_id for d in list(report)}

    def test_non_ops_charm_is_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import subprocess\n\n\ndef install():\n    pass\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" not in {d.rule_id for d in list(report)}

    def test_ops_main_in_lib_does_not_count(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n\n\nclass C(ops.CharmBase):\n    pass\n")
        lib_dir = tmp_charm / "lib" / "charms" / "example" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text("import ops\n\nops.main(None)\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" in {d.rule_id for d in list(report)}

    def test_relative_main_import_does_not_count(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(
            tmp_charm,
            "import ops\nfrom .helpers import main\n\n\nclass C(ops.CharmBase):\n    pass\n\n\nmain(C)\n",
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-006" in {d.rule_id for d in list(report)}

    def test_syntax_error_is_fatal(self, tmp_charm: pathlib.Path):
        """A source that does not parse is reported by the core, not skipped here."""
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        write_charm_source(tmp_charm, "import ops\n\ndef broken(:\n")
        assert [d.rule_id for d in lint(tmp_charm)] == ["FATAL"]


class TestLegacyBases:
    """Tests for CHARMCRAFT-007 — legacy 'bases' block."""

    def test_bases_present_is_info(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "bases": [{"name": "ubuntu", "channel": "22.04"}]},
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.INFO
        assert diags[0].path == "charmcraft.yaml"

    def test_bases_with_24_04_is_warning(self, tmp_charm: pathlib.Path):
        """charmcraft refuses to pack 'bases' naming a post-2024 release."""
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "bases": [{"name": "ubuntu", "channel": "24.04"}]},
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "24.04 and later" in diags[0].message

    def test_unquoted_channel_still_compared(self, tmp_charm: pathlib.Path):
        """An unquoted channel parses as a float, not a string."""
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nbases:\n  - name: ubuntu\n    channel: 24.10\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING

    def test_run_on_24_04_is_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "bases": [
                    {
                        "build-on": [{"name": "ubuntu", "channel": "22.04"}],
                        "run-on": [{"name": "ubuntu", "channel": "24.04"}],
                    }
                ],
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING

    def test_build_on_24_04_is_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "bases": [
                    {
                        "build-on": [{"name": "ubuntu", "channel": "24.04"}],
                        "run-on": [{"name": "ubuntu", "channel": "22.04"}],
                    }
                ],
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING

    def test_channel_without_a_release_number_is_info(self, tmp_charm: pathlib.Path):
        """A channel charmlint cannot read is not evidence of a pack failure."""
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "bases": [{"name": "centos", "channel": "7"}]},
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.INFO

    def test_build_on_run_on_form_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "bases": [
                    {
                        "build-on": [{"name": "ubuntu", "channel": "22.04"}],
                        "run-on": [{"name": "ubuntu", "channel": "22.04"}],
                    }
                ],
            },
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1

    def test_base_and_platforms_not_flagged(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "base": "ubuntu@22.04",
                "platforms": {"amd64": None},
            },
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-007" not in {d.rule_id for d in list(report)}

    def test_no_bases(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        report = lint(tmp_charm)
        assert "CHARMCRAFT-007" not in {d.rule_id for d in list(report)}

    def test_bases_without_a_channel_is_info(self, tmp_charm: pathlib.Path):
        # Whether charmcraft accepts a base with no channel is its own
        # business; all this rule has to say is that the block is legacy.
        write_charmcraft_yaml(tmp_charm, {"name": "test", "bases": [{"name": "ubuntu"}]})
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].severity == Severity.INFO

    def test_points_at_the_bases_line(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nsummary: s\nbases:\n  - name: ubuntu\n    channel: '22.04'\n"
        )
        report = lint(tmp_charm)
        diags = [d for d in list(report) if d.rule_id == "CHARMCRAFT-007"]
        assert len(diags) == 1
        assert diags[0].line == 3

    def test_noqa_on_the_bases_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nbases:  # noqa: CHARMCRAFT-007\n  - name: ubuntu\n    channel: '22.04'\n"
        )
        report = lint(tmp_charm)
        assert "CHARMCRAFT-007" not in {d.rule_id for d in list(report)}

    def test_stale_bases_in_metadata_yaml_ignored(self, tmp_charm: pathlib.Path):
        """A leftover 'bases' in metadata.yaml is dead text charmcraft ignores."""
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "base": "ubuntu@24.04", "platforms": {"amd64": None}},
        )
        (tmp_charm / "metadata.yaml").write_text("summary: s\nbases:\n  - name: ubuntu\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-007" not in {d.rule_id for d in list(report)}

    def test_bases_only_in_metadata_yaml_ignored(self, tmp_charm: pathlib.Path):
        (tmp_charm / "metadata.yaml").write_text("name: test\nbases:\n  - name: ubuntu\n")
        report = lint(tmp_charm)
        assert "CHARMCRAFT-007" not in {d.rule_id for d in list(report)}


def _k8s_charm(**extra: object) -> dict[str, object]:
    """Return charmcraft.yaml data for a Kubernetes charm."""
    data: dict[str, object] = {
        "name": "test",
        "containers": {"workload": {"resource": "workload-image", "uid": 584792, "gid": 584792}},
    }
    data.update(extra)
    return data


def _diags(report: LintReport, rule_id: str) -> list[Diagnostic]:
    """Return the report's diagnostics for one rule."""
    return [d for d in report if d.rule_id == rule_id]


class TestCharmUser:
    """Tests for CHARMCRAFT-008 — charm-user."""

    def test_k8s_charm_without_charm_user(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm())
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-008")
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "does not set 'charm-user'" in diags[0].message
        assert diags[0].path == "charmcraft.yaml"

    def test_machine_charm_without_charm_user_is_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "base": "ubuntu@24.04"})
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-008")

    def test_explicit_root_is_a_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm(**{"charm-user": "root"}))
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-008")
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "runs the charm's hooks as root" in diags[0].message

    def test_sudoer_is_info(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm(**{"charm-user": "sudoer"}))
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-008")
        assert len(diags) == 1
        assert diags[0].severity == Severity.INFO
        assert "sudo" in diags[0].message

    def test_non_root_is_clean(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm(**{"charm-user": "non-root"}))
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-008")

    def test_invalid_value_is_an_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm(**{"charm-user": "nonroot"}))
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-008")
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "'nonroot'" in diags[0].message
        assert diags[0].fix_hint == "Did you mean 'non-root'?"

    def test_invalid_non_string_value_is_an_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm(**{"charm-user": 0}))
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-008")
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert diags[0].fix_hint == "Use 'root', 'sudoer' or 'non-root'"

    def test_invalid_value_on_a_machine_charm_is_still_an_error(self, tmp_charm: pathlib.Path):
        """An unusable value is a malformed key, not a question of privilege."""
        write_charmcraft_yaml(tmp_charm, {"name": "test", "charm-user": "wheel"})
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-008")
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR

    def test_valid_root_on_a_machine_charm_is_skipped(self, tmp_charm: pathlib.Path):
        """The key has no effect on a machine charm, so root is not worth saying."""
        write_charmcraft_yaml(tmp_charm, {"name": "test", "charm-user": "root"})
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-008")

    def test_assumes_k8s_api_counts_as_kubernetes(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "assumes": ["k8s-api"]})
        assert len(_diags(lint(tmp_charm), "CHARMCRAFT-008")) == 1

    def test_nested_assumes_k8s_api_counts_as_kubernetes(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "assumes": [{"any-of": ["k8s-api", "juju >= 3.6"]}]},
        )
        assert len(_diags(lint(tmp_charm), "CHARMCRAFT-008")) == 1

    def test_unrelated_assumes_is_not_kubernetes(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "assumes": ["juju >= 3.6"]})
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-008")

    def test_pod_spec_charm_is_skipped(self, tmp_charm: pathlib.Path):
        """charm-user postdates the last Juju that could deploy a pod-spec charm."""
        (tmp_charm / "metadata.yaml").write_text(
            "name: test\nseries: [kubernetes]\ndeployment:\n  type: stateful\n"
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-008")

    def test_noqa_on_the_charm_user_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\ncontainers:\n  w:\n    resource: r\n    uid: 584792\n"
            "    gid: 584792\ncharm-user: root  # noqa: CHARMCRAFT-008\n"
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-008")


class TestContainerRunsAsRoot:
    """Tests for CHARMCRAFT-009 — container uid/gid."""

    def test_container_without_uid_or_gid(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm, {"name": "test", "containers": {"workload": {"resource": "img"}}}
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "'workload'" in diags[0].message
        assert "as root" in diags[0].message
        assert "'uid' is unset" in diags[0].message
        assert "'gid' is unset" in diags[0].message

    def test_explicit_zero_ids(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"workload": {"resource": "img", "uid": 0, "gid": 0}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert "'uid' is 0 and 'gid' is 0" in diags[0].message

    def test_root_group_only(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "containers": {"workload": {"resource": "img", "uid": 584792, "gid": 0}},
            },
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert "in the root group" in diags[0].message
        assert "'uid'" not in diags[0].message

    def test_non_root_ids_are_clean(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, _k8s_charm())
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-009")

    def test_low_system_ids_are_not_root(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": 999, "gid": 999}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert [d.severity for d in diags] == [Severity.INFO]

    def test_off_convention_id_is_info(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": 10001, "gid": 10001}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].severity == Severity.INFO
        assert "runs as 10001, not 584792" in diags[0].message
        assert diags[0].fix_hint is not None
        assert "non-root-skills" in diags[0].fix_hint

    def test_deprecated_snap_daemon_id_is_a_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {
                "name": "test",
                "containers": {"w": {"resource": "img", "uid": 584788, "gid": 584788}},
            },
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "deprecated 'snap_daemon' user" in diags[0].message
        assert diags[0].fix_hint is not None
        assert "584792" in diags[0].fix_hint

    def test_mismatched_ids_are_a_warning(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": 584792, "gid": 999}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "uid 584792 and gid 999" in diags[0].message

    def test_mismatched_ids_do_not_also_report_the_convention(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": 100, "gid": 200}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert "should match" in diags[0].message

    def test_invalid_id_suppresses_the_convention_check(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": 1000, "gid": 100}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert [d.severity for d in diags] == [Severity.ERROR]

    def test_reserved_id_range_is_an_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": 1000, "gid": 10000}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "reserves 1000-9999" in diags[0].message

    def test_non_integer_id_is_an_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": "584792", "gid": 0}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        # The string uid is an error; gid 0 is separately a root warning.
        assert [d.severity for d in diags] == [Severity.ERROR, Severity.WARNING]
        assert "IDs must be integers" in diags[0].message

    def test_boolean_id_is_an_error(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\ncontainers:\n  w:\n    resource: img\n    uid: yes\n    gid: 10000\n"
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "IDs must be integers" in diags[0].message

    def test_negative_id_is_an_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"w": {"resource": "img", "uid": -1, "gid": 10000}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert "cannot be negative" in diags[0].message

    def test_each_container_is_reported_separately(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "containers": {"a": {"resource": "x"}, "b": {"resource": "y"}}},
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert {d.message.split("'")[1] for d in diags} == {"a", "b"}

    def test_malformed_container_is_skipped(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text("name: test\ncontainers:\n  w:\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-009")

    def test_containers_written_as_a_list_is_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test", "containers": ["workload"]})
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-009")

    def test_no_containers_is_clean(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-009")

    def test_diagnostic_anchors_on_the_declared_uid(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\ncontainers:\n  w:\n    resource: img\n    uid: 0\n    gid: 0\n"
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].line == 5

    def test_diagnostic_anchors_on_the_container_name_when_ids_are_absent(
        self, tmp_charm: pathlib.Path
    ):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\ncontainers:\n  w:\n    resource: img\n"
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-009")
        assert len(diags) == 1
        assert diags[0].line == 3

    def test_noqa_on_the_container_line_suppresses(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\ncontainers:\n  w:  # noqa: CHARMCRAFT-009\n    resource: img\n"
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-009")


def _parts_charm(charm_dir: pathlib.Path, parts: str) -> None:
    """Write a charmcraft.yaml whose ``parts:`` block is *parts*, verbatim."""
    (charm_dir / "charmcraft.yaml").write_text(f"name: test\nparts:\n{parts}")


class TestOverrideBuildSkipsDefault:
    """Tests for CHARMCRAFT-010 — override-build without craftctl default."""

    def test_charm_plugin_without_default_is_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  charm:\n    plugin: charm\n    override-build: |\n      echo building\n",
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-010")
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert diags[0].path == "charmcraft.yaml"
        assert diags[0].line == 5
        assert "'charm' part" in diags[0].message

    def test_each_python_plugin_is_in_scope(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "".join(
                f"  my-{plugin}:\n    plugin: {plugin}\n    override-build: echo hi\n"
                for plugin in ("charm", "python", "uv", "poetry")
            ),
        )
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-010")
        assert sorted(d.message.split("'")[1] for d in diags) == [
            "my-charm",
            "my-poetry",
            "my-python",
            "my-uv",
        ]

    def test_plugin_defaults_to_the_part_name(self, tmp_charm: pathlib.Path):
        """craft-parts uses the part's name as its plugin when none is given."""
        _parts_charm(tmp_charm, "  uv:\n    override-build: echo hi\n")
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-010")
        assert len(diags) == 1
        assert "uv plugin" in diags[0].message

    @pytest.mark.parametrize("plugin", ["", "''", "null"])
    def test_empty_plugin_defaults_to_the_part_name(self, tmp_charm: pathlib.Path, plugin: str):
        """craft-parts falls back to the part name for any empty plugin, not just a missing one."""
        _parts_charm(tmp_charm, f"  uv:\n    plugin: {plugin}\n    override-build: echo hi\n")
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-010")
        assert len(diags) == 1
        assert "uv plugin" in diags[0].message

    @pytest.mark.parametrize("plugin", ["[charm]", "{charm: uv}"])
    def test_non_string_plugin_not_flagged(self, tmp_charm: pathlib.Path, plugin: str):
        _parts_charm(tmp_charm, f"  charm:\n    plugin: {plugin}\n    override-build: echo hi\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_boolean_part_name_is_not_quoted_in_message(self, tmp_charm: pathlib.Path):
        # An unquoted ``on`` key is the boolean True under YAML 1.1.
        _parts_charm(tmp_charm, "  on:\n    plugin: charm\n    override-build: echo hi\n")
        diags = _diags(lint(tmp_charm), "CHARMCRAFT-010")
        assert len(diags) == 1
        assert "True" not in diags[0].message
        assert "for a part" in diags[0].message

    def test_part_name_is_ignored_when_plugin_is_given(self, tmp_charm: pathlib.Path):
        _parts_charm(tmp_charm, "  charm:\n    plugin: nil\n    override-build: echo hi\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_nil_and_dump_parts_not_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  files:\n    plugin: dump\n    source: .\n    override-build: cp a b\n"
            "  tools:\n    plugin: nil\n    override-build: apt-get install -y jq\n",
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_craftctl_default_not_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  charm:\n"
            "    plugin: uv\n"
            "    override-build: |\n"
            "      craftctl default\n"
            "      git describe --always > $CRAFT_PART_INSTALL/version\n",
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_craftctl_default_after_other_commands_not_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  charm:\n"
            "    override-build: |\n"
            "      uv export --frozen -o requirements.txt && craftctl default\n",
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_commented_out_craftctl_default_is_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  charm:\n"
            "    override-build: |\n"
            "      # craftctl default\n"
            "      echo building  # craftctl default runs later\n",
        )
        assert len(_diags(lint(tmp_charm), "CHARMCRAFT-010")) == 1

    def test_craftctl_default_across_a_line_continuation_not_flagged(
        self, tmp_charm: pathlib.Path
    ):
        _parts_charm(
            tmp_charm,
            "  charm:\n    override-build: |\n      craftctl \\\n        default\n",
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_other_craftctl_commands_are_not_the_default(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  charm:\n"
            "    override-build: |\n"
            "      uv export --frozen -o requirements.txt\n"
            "      craftctl set version=1.0\n",
        )
        assert len(_diags(lint(tmp_charm), "CHARMCRAFT-010")) == 1

    @pytest.mark.parametrize(
        "line",
        [
            '[ "$#" -eq 0 ] && craftctl default',
            "curl -fsSO https://example.com/notes#latest && craftctl default",
        ],
    )
    def test_hash_inside_a_word_is_not_a_comment(self, tmp_charm: pathlib.Path, line: str):
        _parts_charm(tmp_charm, f"  charm:\n    override-build: |\n      {line}\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_own_override_stage_does_not_exempt(self, tmp_charm: pathlib.Path):
        """A build that skips the default packs no charm code, whatever staging does."""
        _parts_charm(
            tmp_charm,
            "  charm:\n"
            "    override-build: |\n"
            "      ./build.sh\n"
            "    override-stage: |\n"
            "      cp -r $CRAFT_PART_BUILD/out/* $CRAFT_STAGE/\n",
        )
        assert len(_diags(lint(tmp_charm), "CHARMCRAFT-010")) == 1

    def test_override_stage_that_runs_the_default_does_not_exempt(self, tmp_charm: pathlib.Path):
        """A default stage step still relies on what the build should have installed."""
        _parts_charm(
            tmp_charm,
            "  charm:\n"
            "    plugin: python\n"
            "    override-build: |\n"
            "      pip install --target $CRAFT_PART_INSTALL requests\n"
            "    override-stage: |\n"
            "      craftctl default\n"
            "      rm -rf $CRAFT_STAGE/tests\n",
        )
        assert len(_diags(lint(tmp_charm), "CHARMCRAFT-010")) == 1

    def test_snapcraftctl_left_to_its_own_finding(self, tmp_charm: pathlib.Path):
        _parts_charm(tmp_charm, "  charm:\n    override-build: snapcraftctl build\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_no_override_build_not_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(tmp_charm, "  charm:\n    plugin: charm\n    override-prime: echo hi\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_parts_in_metadata_yaml_not_checked(self, tmp_charm: pathlib.Path):
        """charmcraft only reads parts from charmcraft.yaml."""
        (tmp_charm / "metadata.yaml").write_text(
            "name: test\nparts:\n  charm:\n    override-build: echo hi\n"
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_malformed_parts_not_flagged(self, tmp_charm: pathlib.Path):
        _parts_charm(tmp_charm, "  - charm\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")
        _parts_charm(tmp_charm, "  charm:\n    override-build: [echo, hi]\n")
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")

    def test_noqa_on_the_override_build_line_suppresses(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  charm:\n    override-build: |  # noqa: CHARMCRAFT-010\n      ./build.sh\n",
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-010")


class TestSnapcraftInOverride:
    """Tests for CHARMCRAFT-011 — snapcraft spellings in part override scripts."""

    def _lint(self, charm: pathlib.Path, parts: dict) -> list[Diagnostic]:
        write_charmcraft_yaml(charm, {"name": "test", "parts": parts})
        return _diags(lint(charm), "CHARMCRAFT-011")

    def test_snapcraftctl_is_flagged(self, tmp_charm: pathlib.Path):
        diags = self._lint(
            tmp_charm,
            {"charm": {"plugin": "charm", "override-build": "snapcraftctl build\n"}},
        )
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert diags[0].path == "charmcraft.yaml"
        assert "'snapcraftctl'" in diags[0].message
        assert "override-build for the 'charm' part" in diags[0].message

    @pytest.mark.parametrize("key", ["override-pull", "override-stage", "override-prime"])
    def test_snapcraft_variable_is_flagged(self, tmp_charm: pathlib.Path, key: str):
        diags = self._lint(
            tmp_charm, {"x": {"plugin": "nil", key: "cp a $SNAPCRAFT_PART_INSTALL/a"}}
        )
        assert len(diags) == 1
        assert "'$SNAPCRAFT_PART_INSTALL'" in diags[0].message

    def test_braced_variable_is_flagged(self, tmp_charm: pathlib.Path):
        diags = self._lint(
            tmp_charm,
            {"x": {"plugin": "nil", "override-stage": "cp a ${SNAPCRAFT_PROJECT_DIR}/a"}},
        )
        assert len(diags) == 1
        assert "'${SNAPCRAFT_PROJECT_DIR}'" in diags[0].message

    def test_one_finding_per_override(self, tmp_charm: pathlib.Path):
        script = "snapcraftctl pull\ncp a $SNAPCRAFT_PART_INSTALL\n"
        diags = self._lint(
            tmp_charm,
            {"x": {"plugin": "nil", "override-pull": script, "override-prime": script}},
        )
        assert len(diags) == 2

    def test_earliest_spelling_is_quoted(self, tmp_charm: pathlib.Path):
        script = "cp a $SNAPCRAFT_PART_INSTALL/a\nsnapcraftctl pull\n"
        diags = self._lint(tmp_charm, {"x": {"plugin": "nil", "override-pull": script}})
        assert len(diags) == 1
        assert "'$SNAPCRAFT_PART_INSTALL'" in diags[0].message

    def test_craftctl_is_fine(self, tmp_charm: pathlib.Path):
        diags = self._lint(
            tmp_charm,
            {
                "x": {
                    "plugin": "nil",
                    "override-build": "craftctl default\ncp a $CRAFT_PART_INSTALL",
                }
            },
        )
        assert diags == []

    def test_comment_is_ignored(self, tmp_charm: pathlib.Path):
        diags = self._lint(
            tmp_charm,
            {
                "x": {
                    "plugin": "nil",
                    "override-build": "# was snapcraftctl build\ncraftctl default",
                }
            },
        )
        assert diags == []

    def test_other_fields_are_not_scanned(self, tmp_charm: pathlib.Path):
        diags = self._lint(
            tmp_charm,
            {
                "x": {
                    "plugin": "nil",
                    "build-environment": [{"PATH": "$SNAPCRAFT_PART_INSTALL/bin"}],
                }
            },
        )
        assert diags == []

    def test_no_parts(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-011")

    def test_noqa_suppresses(self, tmp_charm: pathlib.Path):
        _parts_charm(
            tmp_charm,
            "  x:\n    plugin: nil\n    override-build: |  # noqa: CHARMCRAFT-011\n"
            "      snapcraftctl build\n",
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-011")


class TestInvalidStorage:
    """Tests for CHARMCRAFT-012 — storage definitions Juju will not accept."""

    def _diags(self, tmp_charm: pathlib.Path, storage: dict) -> list[Diagnostic]:
        write_charmcraft_yaml(tmp_charm, {"name": "test", "storage": storage})
        return [d for d in list(lint(tmp_charm)) if d.rule_id == "CHARMCRAFT-012"]

    def test_valid_storage(self, tmp_charm: pathlib.Path):
        storage = {
            "data": {"type": "filesystem", "location": "/data", "minimum-size": "1G"},
            "disk": {"type": "block", "multiple": {"range": "1-3"}, "properties": ["transient"]},
        }
        assert self._diags(tmp_charm, storage) == []

    def test_file_type_is_an_error(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"config": {"type": "file", "location": "/etc/x"}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "'file'" in diags[0].message
        assert "config" in diags[0].message

    def test_missing_type(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"data": {"location": "/data"}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR

    def test_no_storage(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        assert "CHARMCRAFT-012" not in {d.rule_id for d in list(lint(tmp_charm))}

    def test_location_on_block_storage(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"disk": {"type": "block", "location": "/dev/x"}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "'location'" in diags[0].message

    @pytest.mark.parametrize("multiple", ["0-3", 3, {"min": 1}])
    def test_multiple_without_range(self, tmp_charm: pathlib.Path, multiple: object):
        diags = self._diags(tmp_charm, {"data": {"type": "filesystem", "multiple": multiple}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "'multiple'" in diags[0].message

    def test_multiple_hint_only_suggests_ranges_juju_accepts(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"data": {"type": "filesystem", "multiple": 3}})
        hint = diags[0].fix_hint
        assert hint is not None
        forms = ["1-3", *re.findall(r"'([^']+)'", hint.split("(or", 1)[1])]
        # The grammar of Juju's storage-count parser: m, m-n, m+ or m-.
        assert all(re.fullmatch(r"[0-9]+(?:[-+]|-[0-9]+)?", form) for form in forms), forms

    @pytest.mark.parametrize("value", [["filesystem"], "filesystem"])
    def test_storage_that_is_not_a_mapping(self, tmp_charm: pathlib.Path, value: object):
        diags = self._diags(tmp_charm, {"data": value})
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "not a mapping" in diags[0].message

    def test_noqa(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nstorage:\n  config:\n    type: file  # noqa: CHARMCRAFT-012\n"
        )
        assert "CHARMCRAFT-012" not in {d.rule_id for d in list(lint(tmp_charm))}

    def test_shared_true_is_an_error(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"data": {"type": "filesystem", "shared": True}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.ERROR
        assert "shared" in diags[0].message
        assert diags[0].fix_hint == "Remove 'shared'"

    def test_shared_false_is_info(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"data": {"type": "filesystem", "shared": False}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.INFO
        assert "does nothing" in diags[0].message


class TestUnknownStorageField:
    """Tests for CHARMCRAFT-014 — unrecognised keys in a storage definition."""

    def _diags(self, tmp_charm: pathlib.Path, storage: dict) -> list[Diagnostic]:
        write_charmcraft_yaml(tmp_charm, {"name": "test", "storage": storage})
        return [d for d in list(lint(tmp_charm)) if d.rule_id == "CHARMCRAFT-014"]

    def test_known_keys_are_clean(self, tmp_charm: pathlib.Path):
        storage = {
            "data": {"type": "filesystem", "location": "/data", "minimum-size": "1G"},
            "disk": {"type": "block", "multiple": {"range": "1-3"}, "read-only": True},
        }
        assert self._diags(tmp_charm, storage) == []

    def test_shared_is_not_unknown(self, tmp_charm: pathlib.Path):
        # CHARMCRAFT-012 reports 'shared'; CHARMCRAFT-014 doesn't add a second finding.
        assert self._diags(tmp_charm, {"data": {"type": "filesystem", "shared": False}}) == []

    def test_directory_key_suggests_location(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"data": {"type": "filesystem", "directory": "/d"}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert diags[0].fix_hint == "Did you mean 'location'?"

    def test_unknown_key_without_close_match(self, tmp_charm: pathlib.Path):
        diags = self._diags(tmp_charm, {"data": {"type": "filesystem", "colour": "blue"}})
        assert len(diags) == 1
        assert diags[0].severity == Severity.WARNING
        assert "'colour'" in diags[0].message

    def test_unknown_key_is_not_an_invalid_storage_error(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(
            tmp_charm,
            {"name": "test", "storage": {"data": {"type": "filesystem", "colour": "blue"}}},
        )
        assert "CHARMCRAFT-012" not in {d.rule_id for d in list(lint(tmp_charm))}

    def test_not_a_mapping_is_left_to_invalid_storage(self, tmp_charm: pathlib.Path):
        assert self._diags(tmp_charm, {"data": ["filesystem"]}) == []

    def test_noqa(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nstorage:\n  data:\n    type: filesystem\n"
            "    directory: /d  # noqa: CHARMCRAFT-014\n"
        )
        assert "CHARMCRAFT-014" not in {d.rule_id for d in list(lint(tmp_charm))}


class TestRedeclaredExtensionRelation:
    """Tests for CHARMCRAFT-013 — relation re-declared over a framework extension."""

    @staticmethod
    def _lint(
        charm_dir: pathlib.Path, body: str, extension: str = "flask-framework"
    ) -> list[Diagnostic]:
        (charm_dir / "charmcraft.yaml").write_text(
            f"name: test\nextensions:\n  - {extension}\n{body}"
        )
        return _diags(lint(charm_dir), "CHARMCRAFT-013")

    @pytest.mark.parametrize(
        ("section", "name"),
        [
            ("requires", "ingress"),
            ("requires", "logging"),
            ("provides", "metrics-endpoint"),
            ("provides", "grafana-dashboard"),
        ],
    )
    def test_redeclared_relation_is_an_error(
        self, tmp_charm: pathlib.Path, section: str, name: str
    ):
        [diag] = self._lint(tmp_charm, f"{section}:\n  {name}:\n    optional: true\n")
        assert diag.severity == Severity.ERROR
        assert diag.line == 5
        assert "overlapping keys" in diag.message
        assert "flask-framework" in diag.message

    @pytest.mark.parametrize(
        "body",
        [
            # charmcraft checks the key, not the value, so an identical
            # restatement fails the pack too.
            "requires:\n  ingress:\n    interface: ingress\n    limit: 1\n",
            "provides:\n  grafana-dashboard: {}\n",
        ],
    )
    def test_identical_restatement_is_an_error_too(self, tmp_charm: pathlib.Path, body: str):
        [diag] = self._lint(tmp_charm, body, extension="django-framework")
        assert diag.severity == Severity.ERROR
        assert "django-framework" in diag.message

    def test_no_extension_is_clean(self, tmp_charm: pathlib.Path):
        (tmp_charm / "charmcraft.yaml").write_text(
            "name: test\nrequires:\n  ingress:\n    interface: other\n"
        )
        assert not _diags(lint(tmp_charm), "CHARMCRAFT-013")

    def test_other_relation_is_clean(self, tmp_charm: pathlib.Path):
        assert not self._lint(
            tmp_charm, "requires:\n  database:\n    interface: postgresql_client\n"
        )

    def test_metadata_yaml_declaration_is_clean(self, tmp_charm: pathlib.Path):
        """charmcraft only checks charmcraft.yaml for overlap; metadata.yaml packs fine."""
        (tmp_charm / "metadata.yaml").write_text("requires:\n  ingress:\n    interface: ingress\n")
        assert not self._lint(tmp_charm, "")

    def test_noqa_suppresses(self, tmp_charm: pathlib.Path):
        assert not self._lint(
            tmp_charm, "requires:\n  ingress:  # noqa: CHARMCRAFT-013\n    interface: other\n"
        )
