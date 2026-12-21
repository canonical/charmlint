"""Structure rules — charm directory structure and required files."""

import ast
import os
import pathlib

from .. import _models as models
from ._base import Rule

# The names a licence file goes by. COPYING is the GNU convention, and
# what several GPL-licensed charms use.
_LICENCE_NAMES = ("LICENSE", "LICENCE", "COPYING")

# The extensions a licence file may have, compared in lower case. These
# are the ones GitHub recognises a licence by.
_LICENCE_EXTENSIONS = ("", ".md", ".txt")


class NoLicence(Rule):
    """Check that the charm ships a licence file.

    Charm source is published for people to read, fork and fix, and
    without a licence file none of them know on what terms they may.

    ``LICENSE``, ``LICENCE`` and ``COPYING`` are all accepted, spelled
    in upper case, in the charm directory, in the ``src/`` layer a
    reactive charm is built from (a ``src/`` holding a ``layer.yaml``),
    or at the root of the git repository holding the charm. A monorepo
    usually keeps one licence at its root for every charm in it, and
    that answers the question as well as a copy beside each charm would.
    Each name may have a ``.md`` or ``.txt`` extension, in any case,
    as GitHub allows. A licence kept under ``docs/`` is not recognised.

    An empty file is not a licence either, and is reported as empty
    rather than missing. Shipping both ``LICENSE`` and ``LICENCE``, with
    no extension, in the same directory is reported in its own right:
    two files invite the two drifting apart, and leave a reader
    guessing which one governs.
    """

    category = "STRUCTURE"
    number = 1
    name = "no-licence"
    description = "No LICENSE, LICENCE or COPYING file found"
    default_severity = models.Severity.INFO

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        directories = list(dict.fromkeys((*context.packed_dirs(), context.repo_root())))
        charm_dir = context.charm_dir.resolve()
        for directory in directories:
            valid = [
                licence for licence in _licence_files(directory) if _is_valid_licence(licence)
            ]
            if {"LICENSE", "LICENCE"} <= {licence.name for licence in valid}:
                return [
                    self.diagnostic(
                        "Both LICENSE and LICENCE files present; keep only one.",
                        path=_relative_to_charm(directory / "LICENCE", charm_dir),
                    )
                ]
            if valid:
                return []
        for directory in directories:
            for licence in _licence_files(directory):
                return [
                    self.diagnostic(
                        f"{licence.name} file is empty",
                        path=_relative_to_charm(licence, charm_dir),
                    )
                ]
        return [self.diagnostic(self.description)]


class NoIcon(Rule):
    """Check that the charm ships an ``icon.svg``.

    The icon is how the charm is recognised on Charmhub; a charm
    without one is shown under a placeholder, alongside every other
    charm that skipped it.

    The file has to be named exactly ``icon.svg`` and be non-empty — a
    zero-byte placeholder is reported as though it were missing. It has
    to be in the charm directory, or in the ``src/`` layer a reactive
    charm is built from (a ``src/`` holding a ``layer.yaml``). Unlike
    the licence and README, an icon at the root of a monorepo doesn't
    count, because it never reaches the charm. Nothing inside the SVG is
    examined: dimensions and ``viewBox`` are charmcraft's business, not
    this rule's.
    """

    category = "STRUCTURE"
    number = 2
    name = "no-icon"
    description = "No icon.svg found"
    default_severity = models.Severity.INFO
    reference_url = (
        "https://canonical.com/juju/docs/charmcraft/stable/reference/files/icon-svg-file/"
    )

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        for directory in context.packed_dirs():
            icon = directory / "icon.svg"
            if icon.is_file() and icon.stat().st_size > 0:
                return []
        return [self.diagnostic(self.description)]


class NoTypeAnnotations(Rule):
    """Check that the charm's own source uses type annotations at all.

    Annotations are what let a type checker catch a wrong event type, a
    misspelled attribute or a ``None`` that was never handled before the
    charm is deployed. A charm with none at all gets no help from one.

    The rule reports once per charm, not once per function. Any
    annotation passes: a return type, a parameter, or an annotated
    assignment. Only the charm's own source counts. That is ``src/`` plus
    any library the charm publishes, but not a vendored copy of another
    project's library, and not the tests. A charm with no functions has
    nothing to annotate and is not reported.
    """

    category = "STRUCTURE"
    number = 3
    name = "no-type-annotations"
    description = "No type annotations found in charm source"
    default_severity = models.Severity.INFO

    def check(self, context: models.CharmContext) -> list[models.Diagnostic]:
        sources = list(context.charm_sources())
        if not any(any(module.functions()) for module in sources):
            # No charm code, or no functions in it: nothing to annotate, so
            # the rule has nothing to say.
            return []
        if any(_uses_annotations(module) for module in sources):
            return []
        return [
            self.diagnostic(
                self.description,
                fix_hint="Annotate function parameters and return types, and run a type checker.",
            )
        ]


def _licence_files(directory: pathlib.Path) -> list[pathlib.Path]:
    """Return the files in *directory* named like a licence, empty or not.

    The base name has to be upper case, and the extension can be in any
    case. They come in the order of ``_LICENCE_NAMES``, then of
    ``_LICENCE_EXTENSIONS``, then of the file name, so the result
    doesn't depend on the filesystem.
    """
    ranked: list[tuple[int, int, pathlib.Path]] = []
    for entry in directory.iterdir():
        base, dot, extension = entry.name.partition(".")
        extension = f"{dot}{extension}".lower()
        if base in _LICENCE_NAMES and extension in _LICENCE_EXTENSIONS and entry.is_file():
            rank = (_LICENCE_NAMES.index(base), _LICENCE_EXTENSIONS.index(extension))
            ranked.append((*rank, entry))
    return [entry for *_, entry in sorted(ranked, key=lambda item: (*item[:2], item[2].name))]


def _relative_to_charm(path: pathlib.Path, charm_dir: pathlib.Path) -> str:
    """Return *path* relative to *charm_dir*, as every diagnostic path is.

    That can mean going up, for a file at the root of the repository.
    """
    return pathlib.Path(os.path.relpath(path, charm_dir)).as_posix()


def _is_valid_licence(path: pathlib.Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _uses_annotations(module: models.Module) -> bool:
    """Whether *module* carries a type annotation anywhere.

    Any annotation counts — an annotated return, an annotated parameter, or
    an annotated assignment. The rule asks whether the charm uses type hints
    at all, not whether it annotates everything, so a charm that annotates
    parameters but not returns has plainly answered the question.
    """
    for node in module.walk(ast.AnnAssign, ast.FunctionDef, ast.AsyncFunctionDef):
        if isinstance(node, ast.AnnAssign):
            return True
        if node.returns is not None:
            return True
        arguments = node.args
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            arguments.vararg,
            arguments.kwarg,
        ):
            if argument is not None and argument.annotation is not None:
                return True
    return False
