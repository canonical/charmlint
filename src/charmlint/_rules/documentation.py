"""Documentation rules — README and docs presence."""

from .. import _models as models
from ._base import Rule


class NoReadme(Rule):
    """Check that the charm has a README.

    The README is what someone landing in the repository reads first,
    and for many charms it is the only documentation there is.

    ``README`` with a ``.md``, ``.txt`` or ``.rst`` extension satisfies
    the rule, in any case combination. It has to sit in the charm
    directory, in the ``src/`` layer a reactive charm is built from (a
    ``src/`` holding a ``layer.yaml``), or at the root of the git repository holding the charm,
    where a monorepo's README is what someone landing there reads first.
    A README in some other directory documents that directory, not the
    charm. A ``README`` with no extension is reported, since nothing
    renders it.
    """

    category = "DOCUMENTATION"
    number = 1
    name = "no-readme"
    description = "No README file found"
    default_severity = models.Severity.WARNING

    _extensions = frozenset({".md", ".txt", ".rst"})

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        for directory in dict.fromkeys((*context.packed_dirs(), context.repo_root())):
            if not directory.is_dir():
                continue
            for entry in directory.iterdir():
                if (
                    entry.is_file()
                    and entry.stem.lower() == "readme"
                    and entry.suffix.lower() in self._extensions
                ):
                    return []
        return [self.diagnostic(self.description)]
