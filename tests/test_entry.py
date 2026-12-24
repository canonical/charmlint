"""Tests for charmlint._entry, each in a process of its own because it ends one."""

import os
import pathlib
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys

import pytest

from tests.conftest import make_full_charm, write_charm_source, write_charmcraft_yaml


def _command(*args: str) -> list[str]:
    return [sys.executable, "-m", "charmlint", *args]


def test_output_and_exit_code_survive_the_quick_exit(tmp_charm: pathlib.Path):
    write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        _command(str(tmp_charm)), capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "METADATA-003" in result.stdout
    assert result.stdout.rstrip().endswith("info)")
    assert result.stderr == ""


def test_success_exits_with_zero(tmp_charm: pathlib.Path):
    make_full_charm(tmp_charm)
    write_charm_source(tmp_charm, "")
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        _command("--select", "METADATA-001", str(tmp_charm)), capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_usage_error_exits_with_two():
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        _command("--no-such-option"), capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "--no-such-option" in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="pipes close differently on Windows")
@pytest.mark.parametrize("unbuffered", ["", "1"])
def test_closed_output_is_not_a_traceback(
    tmp_charm: pathlib.Path, monkeypatch: pytest.MonkeyPatch, unbuffered: str
):
    # Buffered, this little output is only written by the last flush. Unbuffered,
    # the first print fails, as it does when there is more than the buffer holds.
    monkeypatch.setenv("PYTHONUNBUFFERED", unbuffered)
    write_charmcraft_yaml(tmp_charm, {"name": "test-charm"})
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            _command(str(tmp_charm)), stdout=writer, stderr=subprocess.PIPE, text=True
        )
    finally:
        os.close(writer)
    assert result.returncode == 1
    assert result.stderr == ""
