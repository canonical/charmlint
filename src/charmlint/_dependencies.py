"""Python dependency declarations in a charm's packaging files.

The rules that ask what a charm depends on (the ``ops`` pinning rules,
the ``ops-scenario`` rule) share this, so the layouts a
``pyproject.toml`` can declare a dependency in, and how a requirement
names its distribution, are written down once. Each rule decides for
itself which declarations it cares about.

That includes which requirements files to read, so the rules
deliberately disagree. The ``ops`` pinning rules read only the files
the charm's build plugin installs from, because a pin elsewhere never
reaches the built charm. The ``ops-scenario`` rule globs for every
requirements file at the top of the charm and in ``tests/``, because a
test dependency is never in the files the build reads.
"""

import dataclasses
import pathlib
import posixpath
import re
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def normalise(name: str) -> str:
    """PEP 503 name normalisation: runs of ``-_.`` collapse, and case folds."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_name(requirement: str) -> str | None:
    """Return the normalised distribution name a PEP 508 requirement names.

    ``None`` when *requirement* doesn't start with a name, such as a
    ``-r other.txt`` option line.
    """
    match = _NAME.match(requirement)
    return normalise(match.group(1)) if match else None


@dataclasses.dataclass(frozen=True)
class Declaration:
    """One dependency declared in a ``pyproject.toml``."""

    #: The dotted path of the list or table it was declared in, such as
    #: ``"project.dependencies"`` or ``"tool.poetry.group.unit.dependencies"``.
    section: str
    #: The PEP 503 normalised distribution name.
    name: str
    #: The PEP 508 requirement string, for an entry in a PEP 621 or
    #: PEP 735 list. ``None`` for a Poetry entry.
    requirement: str | None
    #: Poetry's value for the entry (a version string, or a table with
    #: ``version`` and ``extras``). ``None`` for a PEP 508 entry.
    poetry_value: Any = None


def pyproject_declarations(data: dict[str, Any]) -> Iterator[Declaration]:
    """Yield every dependency declared in a parsed ``pyproject.toml``.

    The layouts are visited in a fixed order: PEP 621
    ``project.dependencies`` then ``project.optional-dependencies``,
    PEP 735 ``dependency-groups``, then Poetry's ``dependencies``,
    legacy ``dev-dependencies`` and ``group.<name>.dependencies``.
    Values of the wrong type are skipped: ``pyproject.toml`` belongs
    to the build tool, which reports a misshapen one itself.
    """
    project = data.get("project")
    if isinstance(project, dict):
        yield from _pep508_list(project.get("dependencies"), "project.dependencies")
        optional = project.get("optional-dependencies")
        if isinstance(optional, dict):
            for name, entries in optional.items():
                yield from _pep508_list(entries, f"project.optional-dependencies.{name}")
    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        for name, entries in groups.items():
            yield from _pep508_list(entries, f"dependency-groups.{name}")
    tool = data.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if not isinstance(poetry, dict):
        return
    for key in ("dependencies", "dev-dependencies"):
        yield from _poetry_table(poetry.get(key), f"tool.poetry.{key}")
    poetry_groups = poetry.get("group")
    if isinstance(poetry_groups, dict):
        for name, group in poetry_groups.items():
            if isinstance(group, dict):
                yield from _poetry_table(
                    group.get("dependencies"), f"tool.poetry.group.{name}.dependencies"
                )


def _pep508_list(entries: Any, section: str) -> Iterator[Declaration]:
    """Yield a declaration for each PEP 508 string in a requirements list."""
    if not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, str):
            continue
        name = requirement_name(entry)
        if name is not None:
            yield Declaration(section=section, name=name, requirement=entry)


def _poetry_table(table: Any, section: str) -> Iterator[Declaration]:
    """Yield a declaration for each entry in a Poetry dependency table."""
    if not isinstance(table, dict):
        return
    for name, value in table.items():
        yield Declaration(
            section=section, name=normalise(name), requirement=None, poetry_value=value
        )


# A ``-r``/``--requirement`` include line in a requirements file.
_INCLUDE_RE = re.compile(r"^(?:-r\s*|--requirement(?:\s*=\s*|\s+))(?P<path>\S+)")


class RequirementLine(NamedTuple):
    """One requirement, and where it was read from."""

    #: The file it was read from, relative to the charm directory.
    source: str
    line: int
    requirement: str


def walk_requirements(
    path: pathlib.Path,
    name: str,
    *,
    skip_file: Callable[[str], bool] | None = None,
) -> Iterator[RequirementLine]:
    """Yield each requirement in a requirements file, following ``-r`` includes.

    *name* is the file's path relative to the charm directory, and each
    included file is named the same way. pip reads an included file at
    the point of the ``-r`` line, so its requirements are yielded there.
    An include that leaves the charm directory, or is absolute, isn't
    followed: the charm's build can't read it. A file is read at most
    once along any chain of includes, so a cycle ends. *skip_file* is
    given each file's text, and a file it returns true for is skipped,
    along with anything it includes. Backslash continuations are joined,
    and comments, blank lines and option lines (``--hash``, ``-c``) are
    skipped. An editable (``-e``) requirement is read as the requirement
    it installs, and a URL that names its distribution with ``#egg=`` is
    yielded as ``<name> @ <url>``.
    """
    yield from _walk_requirements(path, name, skip_file, frozenset())


def _walk_requirements(
    path: pathlib.Path,
    name: str,
    skip_file: Callable[[str], bool] | None,
    seen: frozenset[pathlib.Path],
) -> Iterator[RequirementLine]:
    try:
        resolved = path.resolve()
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return
    if skip_file is not None and skip_file(text):
        return
    seen = seen | {resolved}
    for lineno, line in _logical_lines(text):
        include = _INCLUDE_RE.match(line)
        if include is not None:
            target_name = posixpath.normpath(
                posixpath.join(posixpath.dirname(name), include.group("path"))
            )
            if target_name == ".." or target_name.startswith(("../", "/")):
                continue
            target = path.parent / include.group("path")
            if target.resolve() in seen:
                continue
            yield from _walk_requirements(target, target_name, skip_file, seen)
            continue
        editable = _EDITABLE_RE.match(line)
        if editable is not None:
            line = editable.group("target")
        elif line.startswith("-"):
            continue
        requirement = _named_url(line) if _URL_RE.match(line) else line
        if requirement:
            yield RequirementLine(name, lineno, requirement)


# pip only reads a ``#`` as a comment at the start of a line or after
# whitespace, so the ``#egg=`` fragment of a URL survives.
_COMMENT_RE = re.compile(r"(^|\s+)#.*$")
_EDITABLE_RE = re.compile(r"^(?:-e\s*|--editable(?:\s*=\s*|\s+))(?P<target>\S+)")
# A requirement that is a URL rather than a name, such as a VCS URL.
_URL_RE = re.compile(r"^(?:[a-z]+\+)?[a-z]+://", re.IGNORECASE)
_EGG_RE = re.compile(r"[#&]egg=(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)")


def _logical_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line, text)`` for each logical line of a requirements file.

    As pip does, a line ending in a backslash is joined to the next
    before comments are stripped, unless the line is itself a comment.
    The line number is the first physical line's. Blank lines are
    skipped.
    """
    pending: list[str] = []
    start = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not pending:
            start = lineno
        stripped = raw.rstrip()
        if stripped.endswith("\\") and not stripped.lstrip().startswith("#"):
            pending.append(stripped[:-1])
            continue
        pending.append(raw)
        line = _COMMENT_RE.sub("", " ".join(pending)).strip()
        pending = []
        if line:
            yield start, line
    if pending:
        line = _COMMENT_RE.sub("", " ".join(pending)).strip()
        if line:
            yield start, line


def _named_url(url: str) -> str | None:
    """Turn a URL requirement with ``#egg=<name>`` into ``<name> @ <url>``.

    ``None`` when the URL doesn't name its distribution, since there's
    then no telling what it installs.
    """
    egg = _EGG_RE.search(url)
    if egg is None:
        return None
    return f"{egg.group('name')} @ {url}"
