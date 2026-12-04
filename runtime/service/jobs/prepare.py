"""prepare_commit — pre-commit content hygiene for vault markdown.

For each input file it may change only these top-level frontmatter keys:

1. `entry_id`        — resolved when it is `PENDING` (content_id.entry_id_for)
2. `word_count`      — recalculated from the body
3. `embedded_assets` — re-detected from the body, unless the stored list holds
                       dicts (`{description, path}`), which are never rewritten
4. `content_hash`    — sources only: `sha256(body.strip())`, the schema's
                       "content address of the node body"
5. `edited_at`       — sources only: one `clock.stamp()` entry is appended
                       when the body really changed, i.e. the stored
                       content_hash is a body hash that no longer matches

A source is `kind: source`, or a doc with no `kind` under the content root
(schema-4 personal docs). A missing content_hash, or a legacy one (frontmatter
JSON, unstripped body, a youtube body without its title line), is a baseline:
it is rewritten to the body hash with no edited_at. Other kinds (claims,
entities) keep their own content_hash convention and never get edited_at here.

Preservation: the file is patched as text. Top-level key positions come from
the YAML parser, not a regex. The body, the fences, the line endings and every
other key block keep their exact bytes; only the blocks above are replaced, or
inserted at their sorted position. Before writing, the new frontmatter is
parsed and must equal the old one plus exactly the planned changes; otherwise
the file is not written and is reported in `skipped`. A second run is a no-op.

`paths=None` runs nothing unless `scan_all=True`; `paths=[]` is a no-op.
Relative paths resolve against the vault root.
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


_FM_RE = re.compile(
    r"\A(---[ \t]*\r?\n)(.*?\r?\n)(---[ \t]*(?:\r?\n|\Z))(.*)\Z", re.DOTALL)
_WORD_RX = re.compile(r"\w+", re.UNICODE)
_ASSET_RX = re.compile(
    r"!\[[^\]]*\]\(([^)\s]+)\)"             # markdown image
    r"|<img[^>]+src=\"([^\"]+)\""             # html img
)
_ITEM_RE = re.compile(r"^([ \t]*)- ")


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


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def body_hash(body: str) -> str:
    return _sha(body.strip())


def _content_roots() -> set[str]:
    return {str(_structure.content_root()).strip("/"),
            str(_structure.legacy_content_root()).strip("/")}


def is_source(fm: dict[str, Any], rel_path: Path | None) -> bool:
    """`kind: source`, or no `kind` and the file sits under the content root."""
    kind = fm.get("kind")
    if kind is not None:
        return kind == "source"
    if rel_path is None or not rel_path.parts:
        return False
    return rel_path.parts[0] in _content_roots()


def _legacy_hashes(fm: dict[str, Any], body: str) -> set[str]:
    """Hashes an older writer may have stored for this exact body."""
    out = {_sha(body)}
    # youtube before the body-hash fix: the transcript without `# title\n\n`
    if body.startswith("# ") and "\n\n" in body:
        rest = body.split("\n\n", 1)[1]
        out |= {_sha(rest), _sha(rest.strip())}
    payload = {k: v for k, v in fm.items() if k != "content_hash"}
    try:
        out.add(_sha(json.dumps(payload, sort_keys=True, ensure_ascii=False)))
    except (TypeError, ValueError):
        pass   # e.g. an unquoted timestamp loaded as datetime
    return out


# ── text-level frontmatter patching ───────────────────────────────────────


Blocks = list[tuple[str | None, str]]


def _split_blocks(fm_text: str) -> Blocks | None:
    """Ordered (key, exact text) blocks, with key lines taken from the YAML
    parser. A leading comment/blank run is (None, text). None when the
    frontmatter is not a plain block mapping."""
    try:
        node = yaml.compose(fm_text)
    except yaml.YAMLError:
        return None
    if node is None:
        return []
    if not isinstance(node, yaml.MappingNode) or node.flow_style:
        return None
    starts: list[tuple[int, str]] = []
    for key_node, _ in node.value:
        if key_node.start_mark.column != 0 or not isinstance(
                key_node, yaml.ScalarNode):
            return None
        starts.append((key_node.start_mark.line, str(key_node.value)))
    lines = fm_text.splitlines(keepends=True)
    blocks: Blocks = []
    if starts and starts[0][0] > 0:
        blocks.append((None, "".join(lines[: starts[0][0]])))
    for i, (line, key) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(lines)
        blocks.append((key, "".join(lines[line:end])))
    return blocks


def _own_and_tail(block: str) -> tuple[str, str]:
    """Split a key block into its value lines and the trailing run of blank
    or column-0 comment lines that only sit after it."""
    lines = block.splitlines(keepends=True)
    end = len(lines)
    while end > 1 and (not lines[end - 1].strip()
                       or lines[end - 1].startswith("#")):
        end -= 1
    return "".join(lines[:end]), "".join(lines[end:])


def _dump_key(key: str, value: Any) -> str:
    return yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True,
                          width=1_000_000)


def _set_block(blocks: Blocks, key: str, text: str) -> None:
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


def _append_stamp(blocks: Blocks, current: Any, stamp: dict[str, str]) -> None:
    item = yaml.safe_dump([stamp], sort_keys=False, allow_unicode=True,
                          width=1_000_000)
    for i, (k, t) in enumerate(blocks):
        if k != "edited_at":
            continue
        own, tail = _own_and_tail(t)
        own_lines = own.splitlines(keepends=True)
        indent = next((m.group(1) for ln in own_lines[1:]
                       if (m := _ITEM_RE.match(ln))), None)
        if (isinstance(current, list) and current and indent is not None
                and own_lines[0].strip() == "edited_at:"):
            # block-style list: append at the existing item indentation
            item_text = "".join(indent + ln
                                for ln in item.splitlines(keepends=True))
            if not own.endswith("\n"):
                own += "\n"
            blocks[i] = (k, own + item_text + tail)
        else:
            prior = current if isinstance(current, list) else []
            blocks[i] = (k, _dump_key("edited_at", [*prior, stamp]) + tail)
        return
    _set_block(blocks, "edited_at", _dump_key("edited_at", [stamp]))


class _Skip(Exception):
    """The file cannot be patched safely; the message says why."""


def _plan(path: Path, rel: Path | None, text: str) -> tuple[list[str], str]:
    """(changed keys, new text). Raises _Skip when the file must be left
    alone."""
    m = _FM_RE.match(text)
    if not m:
        raise _Skip("no frontmatter")
    open_fence, fm_raw, close_fence, body = m.groups()
    crlf = "\r\n" in fm_raw
    fm_text = fm_raw.replace("\r\n", "\n") if crlf else fm_raw
    try:
        fm = yaml.safe_load(fm_text)
    except yaml.YAMLError as exc:
        raise _Skip(f"yaml error: {exc.__class__.__name__}") from exc
    if not isinstance(fm, dict):
        raise _Skip("frontmatter is not a mapping")
    blocks = _split_blocks(fm_text)
    if blocks is None:
        raise _Skip("frontmatter is not a plain block mapping")

    expected = dict(fm)
    changed: list[str] = []

    def put(key: str, value: Any) -> None:
        _set_block(blocks, key, _dump_key(key, value))
        expected[key] = value
        changed.append(key)

    if str(fm.get("entry_id", "")).strip().upper() == "PENDING":
        put("entry_id", _content_id.entry_id_for(fm, path))

    wc = _word_count(body)
    if fm.get("word_count") != wc:
        put("word_count", wc)

    old_assets = fm.get("embedded_assets")
    if old_assets is None or (isinstance(old_assets, list) and all(
            isinstance(a, str) for a in old_assets)):
        assets = _detect_assets(body)
        if old_assets != assets:
            put("embedded_assets", assets)

    if is_source(fm, rel):
        new_hash = body_hash(body)
        stored = fm.get("content_hash")
        if stored != new_hash:
            edited = (isinstance(stored, str) and bool(stored)
                      and stored not in _legacy_hashes(fm, body))
            put("content_hash", new_hash)
            if edited:
                stamp = _clock.stamp()
                prior = fm.get("edited_at")
                _append_stamp(blocks, prior, stamp)
                expected["edited_at"] = [
                    *(prior if isinstance(prior, list) else []), stamp]
                changed.append("edited_at")

    if not changed:
        return [], text
    new_fm = "".join(t for _, t in blocks)
    try:
        got = yaml.safe_load(new_fm)
    except yaml.YAMLError as exc:
        raise _Skip("patched frontmatter does not parse") from exc
    if got != expected:
        raise _Skip("patched frontmatter does not match the plan")
    if crlf:
        new_fm = new_fm.replace("\n", "\r\n")
    return changed, open_fence + new_fm + close_fence + body


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.prepare.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _rel(path: Path, vault: Path) -> Path | None:
    try:
        return path.resolve().relative_to(vault.resolve())
    except ValueError:
        return None


def prepare_commit(*, paths: list[str] | None = None, dry_run: bool = False,
                   scan_all: bool = False) -> dict[str, Any]:
    vault = _vault_root()
    targets: list[Path]
    if paths is not None:
        targets = [p if p.is_absolute() else vault / p
                   for p in (Path(x).expanduser() for x in paths)]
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
    skipped: list[dict[str, str]] = []
    missing: list[str] = []
    for p in targets:
        if not p.exists():
            missing.append(str(p))
            continue
        with p.open(encoding="utf-8", newline="") as fh:
            text = fh.read()
        try:
            keys, new_text = _plan(p, _rel(p, vault), text)
        except _Skip as why:
            skipped.append({"path": str(p), "reason": str(why)})
            continue
        if keys:
            modified.append({"path": str(p), "fields": keys})
            if not dry_run:
                _atomic_write(p, new_text)

    return {
        "vault": str(vault),
        "scanned": len(targets),
        "modified": modified,
        "skipped": skipped,
        "missing": missing,
        "dry_run": dry_run,
    }
