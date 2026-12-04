"""Replace a vault file's text safely — the one writer for in-place rewrites.

- atomic: a temp file next to the real target, then os.replace
- a symlink is followed: the target is rewritten, the link stays a link
- the target's permission bits are kept
- the temp file is unique per call and never outlives it
- a file with more than one hard link is refused (Linked), since a new
  inode would split the links
- a file the owner cannot write is refused (ReadOnly): replacing it through
  the directory would bypass the user's chmod
- not kept: owner/group, ACLs and extended attributes (new inode)
- `expect` (a stat taken before the caller read the file) guards against a
  concurrent save: if the target's mtime or size moved, Changed is raised and
  nothing is written
"""
from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


class Changed(Exception):
    """The file changed between the caller's read and this write."""


class Linked(Exception):
    """The file has more than one hard link."""


class ReadOnly(Exception):
    """The owner has no write permission on the file."""


def replace_text(path: Path, text: str, expect: os.stat_result) -> None:
    target = path.resolve()
    if expect.st_nlink > 1:
        raise Linked(str(target))
    if not expect.st_mode & stat.S_IWUSR:
        raise ReadOnly(str(target))
    # short fixed prefix: the temp name must not grow with the target's name
    # (a near-limit file name would hit ENAMETOOLONG)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".atelier-",
                                suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())   # data on disk before the rename
        os.chmod(tmp, expect.st_mode & 0o7777)
        now = target.stat()
        if (now.st_mtime_ns, now.st_size) != (expect.st_mtime_ns,
                                               expect.st_size):
            raise Changed(str(target))
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
