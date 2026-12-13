"""Reading the mode git records for a file, without running git.

git honours the repository's own configuration, and some of its settings
(``core.fsmonitor``, for one) name a program for git to run, so running git
in a directory someone else prepared would run whatever they chose. This
finds the repository and reads its index file directly instead.
"""

import os
import pathlib
import posixpath
import re

# The modes git records for an executable file and for a symlink.
GIT_EXECUTABLE = 0o100755
GIT_SYMLINK = 0o120000


def indexed_mode(charm_dir: pathlib.Path, relative: str) -> int | None:
    """Return the mode git's index records for ``relative``, or None.

    None also covers a charm outside a git repository, an untracked file,
    and an index this doesn't read (a split index, or one that doesn't
    parse), all of which leave the answer to the filesystem.
    """
    charm_dir = charm_dir.resolve()
    for root in (charm_dir, *charm_dir.parents):
        if (root / ".git").exists():
            break
    else:
        return None
    path = posixpath.normpath((charm_dir.relative_to(root) / relative).as_posix())
    # The caller already rejects ``..``; this keeps any other caller from
    # looking up a path outside the repository.
    if path.startswith("../"):
        return None
    git_dir = _git_dir(root / ".git")
    if git_dir is None:
        return None
    # Inside a commit hook git points GIT_INDEX_FILE at the index being
    # committed, which is what the rule should see. It comes from whoever runs
    # charmlint rather than from the repository, so it's safe to follow, and
    # a relative path is relative to the current directory, as it is for git.
    index_file = os.environ.get("GIT_INDEX_FILE")
    index = pathlib.Path(index_file).absolute() if index_file else git_dir / "index"
    data = _read_regular_file(index)
    if data is None:
        return None
    hash_size = _hash_size(git_dir)
    return _index_mode(data, os.fsencode(path), hash_size=hash_size)


def _git_dir(dot_git: pathlib.Path) -> pathlib.Path | None:
    """Return the git directory ``.git`` stands for.

    In a worktree or a submodule ``.git`` is a file whose ``gitdir:`` line
    names the real one (which holds that checkout's own index).
    """
    if dot_git.is_dir():
        return dot_git
    data = _read_regular_file(dot_git)
    if data is None:
        return None
    first_line = data.decode("utf-8", errors="replace").partition("\n")[0]
    if not first_line.startswith("gitdir:"):
        return None
    return dot_git.parent / first_line.removeprefix("gitdir:").strip()


def _read_regular_file(path: pathlib.Path) -> bytes | None:
    """Return the contents of ``path`` if it is a regular file, else None.

    Everything under ``.git`` is the charm author's to arrange, and a FIFO
    or a device there would never finish reading. Nor would a symlink to
    something like ``/proc/kmsg``, which counts as a regular file, so a
    symlink isn't followed; git doesn't write these files as symlinks.
    """
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_bytes()
    except OSError:
        return None


def _hash_size(git_dir: pathlib.Path) -> int:
    """Return the length of an object ID in the repository's index.

    A repository created with ``--object-format=sha256`` says so in its
    config, which a worktree shares with the main repository through
    ``commondir``.
    """
    common_dir = git_dir
    commondir = _read_regular_file(git_dir / "commondir")
    if commondir is not None:
        common_dir = git_dir / commondir.decode("utf-8", errors="replace").strip()
    config = _read_regular_file(common_dir / "config")
    if config is not None and re.search(
        rb"^\s*objectformat\s*=\s*sha256\s*$", config, re.IGNORECASE | re.MULTILINE
    ):
        return 32
    return 20


def _index_mode(data: bytes, path: bytes, *, hash_size: int) -> int | None:
    """Return the mode of ``path``'s first entry in a git index, or None.

    Reads index versions 2 to 4, the formats described in git's
    ``Documentation/gitformat-index.txt``. Entries are sorted by path and
    then stage, so the first match is the lowest stage, as ``git ls-files
    -s`` would list first. A split index (the ``link`` extension) keeps
    most entries in a separate shared index, so it gives None.
    """
    if len(data) < 12 or data[:4] != b"DIRC":
        return None
    version = int.from_bytes(data[4:8], "big")
    count = int.from_bytes(data[8:12], "big")
    if version not in {2, 3, 4}:
        return None
    # ctime, mtime, dev, ino, mode, uid, gid and size (4 bytes each), the
    # object ID, then 2 bytes of flags.
    fixed_size = 40 + hash_size + 2
    offset = 12
    # Version 4 edits the previous path in place: copying it for each entry
    # would make a crafted index take quadratic time.
    previous = bytearray()
    found = None
    for _ in range(count):
        start = offset
        if offset + fixed_size > len(data):
            return None
        mode = int.from_bytes(data[offset + 24 : offset + 28], "big")
        flags = int.from_bytes(data[offset + fixed_size - 2 : offset + fixed_size], "big")
        offset += fixed_size
        if flags & 0x4000:  # Extended flags follow (version 3 and up).
            offset += 2
        if version == 4:
            # The path drops a number of bytes from the end of the previous
            # entry's, then adds the NUL-terminated rest; no padding.
            strip, offset = _varint(data, offset, limit=len(previous))
            end = data.find(b"\0", offset)
            if strip is None or end < 0:
                return None
            del previous[len(previous) - strip :]
            previous += data[offset:end]
            offset = end + 1
        else:
            end = data.find(b"\0", offset)
            if end < 0:
                return None
            previous[:] = data[offset:end]
            # One to eight NULs pad the entry to a multiple of eight bytes.
            offset = start + (end - start + 8) // 8 * 8
        if found is None and previous == path:
            found = mode
    # Extensions follow the entries: a 4-byte signature and a 4-byte size.
    # The index ends with a checksum of everything before it.
    while offset + 8 <= len(data) - hash_size:
        if data[offset : offset + 4] == b"link":
            return None
        offset += 8 + int.from_bytes(data[offset + 4 : offset + 8], "big")
    return found


def _varint(data: bytes, offset: int, *, limit: int) -> tuple[int | None, int]:
    """Decode the variable-length integer git's index version 4 uses.

    Returns the value (None if the data ends first, or the value passes
    ``limit``) and the offset after it. The value only grows with each byte,
    so stopping at the limit keeps a long run of continuation bytes from
    building an ever larger number.
    """
    value = -1
    while offset < len(data):
        byte = data[offset]
        offset += 1
        value = ((value + 1) << 7) | (byte & 0x7F)
        if value > limit:
            return None, offset
        if not byte & 0x80:
            return value, offset
    return None, offset
