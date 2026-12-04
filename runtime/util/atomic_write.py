"""Replace a vault file's text safely — the one writer for in-place rewrites.

- atomic: a temp file next to the real target, then os.replace
- a symlink is followed: the target is rewritten, the link stays a link
- the target's permission bits are kept
- the temp file never outlives the call
- `expect` (a stat taken before the caller read the file) guards against a
  concurrent save: if the target's mtime or size moved, Changed is raised and
  nothing is written
"""
from __future__ import annotations

import os
from pathlib import Path


class Changed(Exception):
    """The file changed between the caller's read and this write."""


def replace_text(path: Path, text: str, expect: os.stat_result) -> None:
    target = path.resolve()
    tmp = target.with_name(f".{target.name}.atelier.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.chmod(tmp, expect.st_mode & 0o7777)
        now = target.stat()
        if (now.st_mtime_ns, now.st_size) != (expect.st_mtime_ns,
                                               expect.st_size):
            raise Changed(str(target))
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
