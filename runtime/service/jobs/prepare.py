"""prepare_commit — pre-commit content hygiene for vault markdown.

For each input file it may change only these top-level frontmatter keys:

1. `entry_id`        — resolved when it is `PENDING` (content_id.entry_id_for)
2. `word_count`      — recalculated from the body
3. `embedded_assets` — re-detected from the body, unless the stored list holds
                       dicts (`{description, path}`), which are never rewritten
4. `content_hash`    — `kind: source` only: `sha256(body.strip())`, the
                       schema's "content address of the node body"
5. `edited_at`       — `kind: source` only: one `clock.stamp()` entry is
                       appended when the body really changed, i.e. the stored
                       content_hash is a body hash that no longer matches

A missing content_hash, or a legacy one (frontmatter-JSON hash, or the
unstripped body hash), is a baseline: it is rewritten to the body hash with no
edited_at. Other kinds (claims, entities) keep their own content_hash
convention and never get edited_at here.

Preservation: the file is patched as text. The body and every other key
block keep their exact bytes; only the blocks above are replaced, or inserted
at their sorted position. A second run is a no-op.

Without `paths`, nothing runs unless `scan_all=True` is passed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

from ...structure import resolver as _structure
from ...util import clock as _clock
from ...util import config as _config
from . import content_id as _content_id


def _vault_root() -> Path:
    return _config.vault_root()   # the ONE accessor (RFC 0001 §6 / #98)


_FM_RE = re.compile(r"\A---\n(.*?\n)---\n(.*)\Z", re.DOTALL)
_TOP_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):", re.MULTILINE)
_WORD_RX = re.compile(r"\w+", re.UNICODE)
_ASSET_RX = re.compile(
    r"!\[[^\]]*\]\(([^)\s]+)\)"             # markdown image
    r"|<img[^>]+src=\"([^\"]+)\""             # html img
)


def _word_count(body: str) -> int:
    # Strip code blocks before counting so we don't credit pasted source.
    stripped = re.sub(r"```.*?```", " ", body, flags=re.S)
    return len(_WORD_RX.findall(stripped))


def _detect_assets(body: str) -> list[str]:
    found: list[str] = []
    for m in _ASSET_RX.finditer(body):
        url = m.group(1) or m.group(2)
        if url and url not in found:
            found.append(url)
    return found


def body_hash(body: str) -> str:
    return "sha256:" + hashlib.sha256(body.strip().encode("utf-8")).hexdigest()


def _legacy_hashes(fm: dict[str, Any], body: str) -> set[str]:
    """Hashes an older writer may have stored for this exact body."""
    out = {"sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()}
    payload = {k: v for k, v in fm.items() if k != "content_hash"}
    try:
        out.add("sha256:" + hashlib.sha256(json.dumps(
            payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest())
    except (TypeError, ValueError):
        pass   # e.g. an unquoted timestamp loaded as datetime
    return out


# ── text-level frontmatter patching ───────────────────────────────────────


def _split_blocks(fm_text: str) -> list[tuple[str | None, str]]:
    """Ordered (key, exact text) blocks; a leading comment/blank run is
    (None, text). Each block runs to the next top-level key."""
    starts = [(m.start(), m.group(1)) for m in _TOP_KEY_RE.finditer(fm_text)]
    blocks: list[tuple[str | None, str]] = []
    if not starts:
        return [(None, fm_text)] if fm_text else []
    if starts[0][0] > 0:
        blocks.append((None, fm_text[: starts[0][0]]))
    for i, (pos, key) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(fm_text)
        blocks.append((key, fm_text[pos:end]))
    return blocks


def _dump_key(key: str, value: Any) -> str:
    return yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True,
                          width=1_000_000)


def _own_and_tail(block: str) -> tuple[str, str]:
    """Split a key block into its value lines and the trailing run of blank
    or comment lines that only sit next to it."""
    lines = block.splitlines(keepends=True)
    end = 1
    while end < len(lines) and lines[end][:1] in (" ", "\t", "-"):
        end += 1
    return "".join(lines[:end]), "".join(lines[end:])


def _set_block(blocks: list[tuple[str | None, str]], key: str,
               text: str) -> None:
    for i, (k, t) in enumerate(blocks):
        if k == key:
            _, tail = _own_and_tail(t)
            blocks[i] = (key, text + tail)
            return
    keys = [k for k, _ in blocks if k is not None]
    if keys == sorted(keys):
        for i, (k, _) in enumerate(blocks):
            if k is not None and k > key:
                blocks.insert(i, (key, text))
                return
    if blocks and not blocks[-1][1].endswith("\n"):
        k, t = blocks[-1]
        blocks[-1] = (k, t + "\n")
    blocks.append((key, text))


def _append_stamp(blocks: list[tuple[str | None, str]], current: Any,
                  stamp: dict[str, str]) -> None:
    item = yaml.safe_dump([stamp], sort_keys=False, allow_unicode=True,
                          width=1_000_000)
    for i, (k, t) in enumerate(blocks):
        if k != "edited_at":
            continue
        first = t.partition("\n")[0]
        if isinstance(current, list) and current and first.strip() == "edited_at:":
            # block-style list: append after its last content line, keep the
            # trailing comment/blank lines where they were
            lines = t.splitlines(keepends=True)
            last = max(j for j, ln in enumerate(lines)
                       if ln.strip() and not ln.lstrip().startswith("#"))
            blocks[i] = (k, "".join(lines[: last + 1]) + item
                         + "".join(lines[last + 1:]))
        else:
            prior = current if isinstance(current, list) else []
            blocks[i] = (k, _dump_key("edited_at", [*prior, stamp]))
        return
    _set_block(blocks, "edited_at", _dump_key("edited_at", [stamp]))


def _plan(path: Path, text: str) -> tuple[list[str], str] | None:
    """(changed keys, new text) — or None when the file is not a
    frontmatter document this job can patch safely."""
    m = _FM_RE.match(text)
    if not m:
        return None
    fm_text, body = m.group(1), m.group(2)
    try:
        fm = yaml.safe_load(fm_text)
    except yaml.YAMLError:
        return None
    if not isinstance(fm, dict):
        return None

    blocks = _split_blocks(fm_text)
    changed: list[str] = []

    if str(fm.get("entry_id", "")).strip().upper() == "PENDING":
        _set_block(blocks, "entry_id",
                   _dump_key("entry_id", _content_id.entry_id_for(fm, path)))
        changed.append("entry_id")

    wc = _word_count(body)
    if fm.get("word_count") != wc:
        _set_block(blocks, "word_count", _dump_key("word_count", wc))
        changed.append("word_count")

    old_assets = fm.get("embedded_assets")
    rewritable = old_assets is None or (
        isinstance(old_assets, list)
        and all(isinstance(a, str) for a in old_assets))
    if rewritable:
        assets = _detect_assets(body)
        if old_assets != assets:
            _set_block(blocks, "embedded_assets",
                       _dump_key("embedded_assets", assets))
            changed.append("embedded_assets")

    if fm.get("kind") == "source":
        new_hash = body_hash(body)
        stored = fm.get("content_hash")
        if stored != new_hash:
            edited = (isinstance(stored, str) and stored
                      and stored not in _legacy_hashes(fm, body))
            _set_block(blocks, "content_hash",
                       _dump_key("content_hash", new_hash))
            changed.append("content_hash")
            if edited:
                _append_stamp(blocks, fm.get("edited_at"), _clock.stamp())
                changed.append("edited_at")

    if not changed:
        return [], text
    new_fm = "".join(t for _, t in blocks)
    return changed, f"---\n{new_fm}---\n{body}"


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.prepare.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def prepare_commit(*, paths: list[str] | None = None, dry_run: bool = False,
                   scan_all: bool = False) -> dict[str, Any]:
    vault = _vault_root()
    targets: list[Path]
    if paths:
        targets = [Path(p) for p in paths]
    elif scan_all:
        # canonical content root (provenance) from the resolver; legacy raw/
        # only for an un-renamed vault.
        canonical = vault / _structure.content_root()
        scan_root = canonical if canonical.exists() else (
            vault / _structure.legacy_content_root())
        targets = sorted(scan_root.rglob("*.md")) if scan_root.exists() else []
    else:
        raise ValueError(
            "prepare_commit needs explicit paths; pass scan_all=True to run "
            "over the whole content root.")

    modified: list[dict[str, Any]] = []
    skipped: list[str] = []
    for p in targets:
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        plan = _plan(p, text)
        if plan is None:
            skipped.append(str(p))
            continue
        keys, new_text = plan
        if keys:
            modified.append({"path": str(p), "fields": keys})
            if not dry_run:
                _atomic_write(p, new_text)

    return {
        "vault": str(vault),
        "scanned": len(targets),
        "modified": modified,
        "skipped": skipped,
        "dry_run": dry_run,
    }
