"""Allow running charmlint as ``python -m charmlint``."""

from . import _entry

if __name__ == "__main__":
    _entry.cli_entry()
