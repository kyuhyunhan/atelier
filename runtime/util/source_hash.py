"""The content address of a `kind: source` node: its body.

base.yaml defines a source's content_hash as the "content address of the
node body". This module is the one definition; every source writer
(prepare, youtube, operational sources) and the migration use it.

Line endings are normalized first, so an LF and a CRLF checkout of the same
text share one hash.

`migrated(vault)` says whether the vault has run the one-time migration that
moved every source to this hash. prepare_commit stamps `edited_at` on a hash
mismatch only after that; before it, a mismatch may be an older writer's
convention, not an edit.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

MARKER_NAME = "source-content-hash.yaml"


def source_body_hash(body: str) -> str:
    text = body.replace("\r\n", "\n").strip()
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def marker_path(vault: Path) -> Path:
    from ..structure import resolver as _structure
    return vault / _structure.graph_root() / "meta" / MARKER_NAME


def migrated(vault: Path) -> bool:
    return marker_path(vault).is_file()
