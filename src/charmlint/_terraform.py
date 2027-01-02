"""Finding and parsing the Terraform modules that a charm ships.

The sibling to :mod:`charmlint._yaml` for ``.tf`` files: values come back
as :class:`~charmlint._models.Yaml` nodes, so a rule gets the file and line
of each one in the same way that it does for ``charmcraft.yaml``.

Parsing needs ``python-hcl2``, which is only installed with the
``terraform`` extra. Finding the modules doesn't.
"""

import importlib.util
import os
import pathlib

from . import _discovery
from . import _models as models

# Directories whose modules aren't ones that the charm ships for use.
_SKIP_DIRS = _discovery.SKIP_DIRS | {"examples"}


def parser_installed() -> bool:
    """Return whether the ``terraform`` extra is installed."""
    return importlib.util.find_spec("hcl2") is not None


def find_modules(charm_dir: pathlib.Path) -> list[pathlib.Path]:
    """Return the Terraform module directories in a charm.

    A module is a directory with a ``main.tf``. Tests, examples, build output
    and hidden directories (such as ``.terraform``) are skipped at any depth.
    """
    found: list[pathlib.Path] = []
    for directory, subdirs, files in os.walk(charm_dir):
        subdirs[:] = sorted(d for d in subdirs if not d.startswith(".") and d not in _SKIP_DIRS)
        if "main.tf" in files:
            found.append(pathlib.Path(directory))
    return found


def load_modules(charm_dir: pathlib.Path) -> list[models.TerraformModule]:
    """Find and parse the Terraform modules in a charm.

    Raises :class:`~charmlint._yaml.FileLoadError` for a file that can't be
    read or parsed, as for a broken YAML file.
    """
    directories = find_modules(charm_dir)
    if not directories:
        return []
    # Imported here because it needs the extra, and is slow to import.
    from . import _hcl

    return [
        models.TerraformModule(
            path=directory.relative_to(charm_dir).as_posix(),
            blocks=tuple(
                block
                for file in sorted(directory.glob("*.tf"))
                if file.is_file()
                for block in _hcl.load(file, file.relative_to(charm_dir).as_posix())
            ),
        )
        for directory in directories
    ]
