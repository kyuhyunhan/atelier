"""prepare_commit — pre-commit content hygiene for vault markdown.

For each input file it may change only these top-level frontmatter keys:

1. `entry_id`        — resolved when it is `PENDING` (content_id.entry_id_for)
2. `word_count`      — recalculated from the body
3. `embedded_assets` — re-detected from the body, unless the stored list holds
                       dicts (`{description, path}`), which are never rewritten
   2 and 3 only where the node's schema spec lists the key: a claim or
   entity never gets them.
4. `content_hash`    — sources only: `source_hash.source_body_hash(body)`,
                       the schema's "content address of the node body"
5. `edited_at`       — sources only: one `clock.stamp()` entry is appended
                       when the body really changed, i.e. the stored
                       content_hash no longer matches the body

A source is a node with `kind: source` (the schema's class field). Other
kinds (claims, entities) and legacy pages with no `kind` keep their own
content_hash convention and never get edited_at here. Keys 4 and 5 are managed
only inside the content root (structure.yaml `roots`, the same scope as
`scan_all`), so a template or scratch copy elsewhere never gets a hash that
new notes could inherit.

Writers that change a body and re-derive its hash in the same write (e.g.
claims_io.refresh_operational_source_body, which records `revised_at`) own
that history; prepare stamps only edits it can see as a hash mismatch.

Known limit: the migration marker travels with the vault, but the hash rule
lives in each machine's engine. An older engine that writes another hash
convention after the marker exists makes its sources look edited. Upgrade
every engine before migrating.

Edit detection needs every source on the body hash, which the one-time
migration (scripts/migrate_source_content_hash) guarantees and records with a
vault marker (`source_hash.migrated`). Until the marker exists, a mismatch may
be an older writer's convention, so it is only a baseline: the hash is
rewritten and nothing is stamped. A missing content_hash, or the hash of a
blank body with no edited_at history (a fresh scaffold such as new_doc's), is
always a baseline: the first fill is authoring. After the marker, a mismatch
is an edit only if git history proves the stored hash was once this file's
body hash (some committed version of it hashes to it); a new file, a copy of
another note, or a hash written by another tool never matches and is a
baseline. Autosync committing an edit before prepare runs does not hide it:
the version before the edit is still in history. Without git the plain
mismatch rule applies. History follows renames (committed, or still
uncommitted: a work-tree deletion whose HEAD body had the stored hash) but
never crosses a copy or an add, so a duplicated note is judged only by its
own versions; merge commits are read too. A path git ignores falls back to
the plain rule.

Known limits of judging by history (each needs an unusual sequence):
- of two edits made before any commit, only the first is stamped;
- a copy made while its original is moved, both before a commit, can look
  like a rename and be stamped;
- a rename that git sees as delete + add (a big rewrite of a short note in
  one commit) starts a new history, so that edit is a baseline;
- a source inside a nested repository or submodule uses the plain rule,
  and so does a source in a folder git ignores (a new one there with a
  foreign hash is stamped);
- an uncommitted rename onto a name an older, deleted file once had reads
  that file's history and is a baseline. A non-blank placeholder (e.g. youtube's
"(no captions available)") is real content, so replacing it is an edit.
An existing `edited_at` that is not a block list is never rewritten: the file
is skipped instead.

Fences: an optional UTF-8 BOM, `---` with optional trailing spaces, LF or
CRLF, a closing fence at EOF; an empty frontmatter is no mapping and is
skipped. Paths are compared as given: on a case-insensitive filesystem the
vault path in config must match the case of the paths passed in.

Preservation: the file is patched as text. Top-level key positions come from
the YAML parser, not a regex. The body, the fences, the line endings and every
other key block keep their exact bytes; only the blocks above are replaced, or
inserted at their sorted position. Before writing, the new frontmatter is
parsed and must equal the old one plus exactly the planned changes; otherwise
the file is not written and is reported in `skipped`. A frontmatter with mixed
line endings, an unreadable file, or a file that changes while prepare runs is
skipped. Writes are atomic and keep the file's mode; a symlink's target is
updated in place of the link. A second run is a no-op.

`paths=None` runs nothing unless `scan_all=True`; `paths=[]` is a no-op.
Relative paths resolve against the vault root; a path outside the vault is
never written (CLAUDE.md rule 7), only reported in `skipped`.
"""
from __future__ import annotations

import functools
import os
import re
from pathlib import Path
from typing import Any

import yaml

from ...structure import resolver as _structure
from ...util import atomic_write as _atomic
from ...util import clock as _clock
from ...util import config as _config
from ...util import source_hash as _source_hash
from . import content_id as _content_id


def _vault_root() -> Path:
    return _config.vault_root()   # the ONE accessor (RFC 0001 §6 / #98)


_FM_RE = re.compile(
    r"\A(\ufeff?---[ \t]*\r?\n)((?:.*?\r?\n)?)(---[ \t]*(?:\r?\n|\Z))(.*)\Z",
    re.DOTALL)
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


body_hash = _source_hash.source_body_hash


@functools.lru_cache(maxsize=1)
def _source_kind() -> str:
    """The class value of a Source node, read from the schema data
    (graph.overlay.yaml `page_types.source.kind`), not hard-coded."""
    from ...lint import validate_v4 as _schema
    spec = (_schema._load_overlay("graph").get("page_types") or {}).get(
        "source") or {}
    return str(spec.get("kind") or "source")


@functools.lru_cache(maxsize=1)
def _kind_fields() -> dict[str, frozenset[str]]:
    """Per graph class (`kind` value): the fields its schema spec lists,
    read from graph.overlay.yaml (required + optional), not hard-coded."""
    from ...lint import validate_v4 as _schema
    out: dict[str, frozenset[str]] = {}
    specs = _schema._load_overlay("graph").get("page_types") or {}
    for spec in specs.values():
        if isinstance(spec, dict) and spec.get("kind"):
            out[str(spec["kind"])] = frozenset(
                (spec.get("required_fields") or [])
                + (spec.get("optional_fields") or []))
    return out


def _allows(fm: dict[str, Any], key: str) -> bool:
    """May prepare write `key` on this node? A graph class only gets the
    hygiene keys its spec lists (a claim or entity has no word_count);
    a page outside the graph classes keeps the old behaviour."""
    fields = _kind_fields().get(str(fm.get("kind")))
    return fields is None or key in fields


def is_source(fm: dict[str, Any]) -> bool:
    """A v7 Source node: the schema classes nodes by their `kind` field."""
    return fm.get("kind") == _source_kind()


def in_content_root(rel: Path | None) -> bool:
    """Inside the content root (structure.yaml roots), where sources are
    ingested and kept — the scope of source hashing and edit detection."""
    if rel is None or not rel.parts:
        return False
    roots = {str(_structure.content_root()).strip("/"),
             str(_structure.legacy_content_root()).strip("/")}
    return rel.parts[0] in roots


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


class _Skip(Exception):
    """The file cannot be patched safely; the message says why."""


def _append_stamp(blocks: Blocks, current: Any, stamp: dict[str, str]) -> None:
    """Add one stamp, keeping every existing stamp's bytes. Only an absent or
    empty history is (re)written; any other non-list or flow-style history is
    left alone and the file is skipped."""
    item = yaml.safe_dump([stamp], sort_keys=False, allow_unicode=True,
                          width=1_000_000)
    for i, (k, t) in enumerate(blocks):
        if k != "edited_at":
            continue
        own, tail = _own_and_tail(t)
        if current is None or current == []:
            blocks[i] = (k, _dump_key("edited_at", [stamp]) + tail)
            return
        if not isinstance(current, list):
            raise _Skip("edited_at is not a list")
        own_lines = own.splitlines(keepends=True)
        indent = next((m.group(1) for ln in own_lines[1:]
                       if (m := _ITEM_RE.match(ln))), None)
        if indent is None:
            raise _Skip("edited_at is not a block-style list")
        # append at the existing item indentation
        item_text = "".join(indent + ln for ln in item.splitlines(keepends=True))
        if not own.endswith("\n"):
            own += "\n"
        blocks[i] = (k, own + item_text + tail)
        return
    _set_block(blocks, "edited_at", _dump_key("edited_at", [stamp]))


def _plan(path: Path, text: str, migrated: bool, managed: bool = True,
          history: Any = lambda stored: None) -> tuple[list[str], str]:
    """(changed keys, new text). Raises _Skip when the file must be left
    alone."""
    m = _FM_RE.match(text)
    if not m:
        raise _Skip("no frontmatter")
    open_fence, fm_raw, close_fence, body = m.groups()
    crlf = "\r\n" in fm_raw
    if crlf and "\n" in fm_raw.replace("\r\n", ""):
        raise _Skip("mixed line endings in frontmatter")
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
    if _allows(fm, "word_count") and fm.get("word_count") != wc:
        put("word_count", wc)

    old_assets = fm.get("embedded_assets")
    if _allows(fm, "embedded_assets") and (
            old_assets is None or (isinstance(old_assets, list) and all(
                isinstance(a, str) for a in old_assets))):
        assets = _detect_assets(body)
        if old_assets != assets:
            put("embedded_assets", assets)

    if managed and is_source(fm):
        new_hash = body_hash(body)
        stored = fm.get("content_hash")
        if stored != new_hash:
            # a fresh blank scaffold (blank-body hash, no edit history)
            # being filled is authoring; refilling a body that an earlier
            # edit cleared is still an edit
            fresh_scaffold = (stored == _source_hash.EMPTY_BODY_HASH
                              and not fm.get("edited_at"))
            edited = (migrated and isinstance(stored, str) and bool(stored)
                      and not fresh_scaffold
                      and history(stored) is not False)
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


def _hash_in_history(vault: Path, rel: Path, stored: str) -> bool | None:
    """Was `stored` ever the body hash of a committed version of this file?

    True: a real body edit happened since that version. False: no version
    ever had that body (a new file, a copy of another note, a hash from
    another writer) — a baseline. None: no git history to ask (not a repo,
    git missing): the caller keeps the plain mismatch rule.

    The whole history of the file is searched, across renames (`--follow`),
    with each commit's own repo-root path, so a vault that is a subfolder of
    its repository works too. All versions are read in one `cat-file` call.
    """
    import subprocess
    git = ["git", "-C", str(vault), "-c", "core.quotepath=off"]

    # read-only lookups must not take .git/index.lock (a git client running
    # at the same moment would fail)
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}

    def run(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.run([*git, *args], input=data, capture_output=True,
                              timeout=60, check=True, env=env).stdout

    try:
        # -z: raw NUL-terminated paths; :(literal): no glob matching;
        # --name-status: tells a rename (R) from a copy (C) or an add (A)
        # -m: merge commits are listed (a resolved conflict's body exists
        # only there); %P tells a merge from a plain commit
        log = run("log", "-z", "--follow", "-m", "--format=%x01%H%x02%P",
                  "--name-status", "--", f":(literal){rel.as_posix()}")
    except (OSError, subprocess.SubprocessError):
        try:                                 # only an unborn HEAD means
            run("rev-parse", "--is-inside-work-tree")   # "no version yet"
        except (OSError, subprocess.SubprocessError):
            return None
        try:
            run("rev-parse", "--verify", "-q", "HEAD")
        except (OSError, subprocess.SubprocessError):
            return False
        return None
    try:
        prefix = run("rev-parse", "--show-prefix").strip()
    except (OSError, subprocess.SubprocessError):
        return None
    current = prefix + rel.as_posix().encode("utf-8")   # repo-root path
    specs: list[bytes] = []
    for record in log.split(b"\x01")[1:]:
        head, _, rest = record.partition(b"\x00")
        sha, _, parents = head.partition(b"\x02")
        merge = len(parents.split()) > 1
        fields = rest.lstrip(b"\n").split(b"\x00")
        if not sha:
            continue
        if len(fields) < 2 or not fields[0]:
            specs.append(sha + b":" + current)   # no status: read in place
            continue
        status = fields[0][:1]
        if status == b"C" and not merge:
            break       # a copy: its first version IS the original's body
        path = fields[2] if status in (b"R", b"C") and len(fields) > 2 \
            else fields[1]
        specs.append(sha + b":" + path)
        if status == b"A" and not merge:   # the file began here
            break
        current = fields[1] if status == b"R" else path   # older name
    if not specs:
        try:                                  # git will never hold it:
            run("check-ignore", "-q", "--", rel.as_posix())
            return None                       # plain rule
        except subprocess.CalledProcessError:
            pass
        except (OSError, subprocess.SubprocessError):
            return None
        # no history under this path: maybe an uncommitted (staged or not)
        # rename — a file deleted since HEAD whose HEAD body had the hash
        try:
            gone = run("diff", "--name-only", "--no-renames",
                       "--diff-filter=D", "-z", "HEAD").split(b"\x00")
        except (OSError, subprocess.SubprocessError):
            return None
        specs = [b"HEAD:" + g for g in gone if g.endswith(b".md")]
        if not specs:
            return False
    try:
        out = run("cat-file", "--batch=%(objecttype) %(objectsize)",
                  data=b"\n".join(specs) + b"\n")
        pos = 0
        while pos < len(out):
            nl = out.index(b"\n", pos)
            header = out[pos:nl]
            pos = nl + 1
            if header.endswith(b" missing"):   # e.g. the commit deleting it
                continue
            kind, size = header.split(b" ")
            blob, pos = out[pos:pos + int(size)], pos + int(size) + 1
            if kind != b"blob":
                continue
            try:
                m = _FM_RE.match(blob.decode("utf-8"))
            except UnicodeDecodeError:
                continue
            if m and body_hash(m.group(4)) == stored:
                return True
    except (OSError, subprocess.SubprocessError, ValueError):
        return None                         # unparseable: plain rule
    return False


def _atomic_write(path: Path, text: str, expect: os.stat_result) -> None:
    try:
        _atomic.replace_text(path, text, expect)
    except _atomic.Changed as exc:
        raise _Skip("file changed while prepare was running") from exc
    except _atomic.Linked as exc:
        raise _Skip("file has more than one hard link") from exc
    except _atomic.ReadOnly as exc:
        raise _Skip("file is read-only") from exc
    except OSError as exc:
        raise _Skip(f"write failed: {exc.__class__.__name__}") from exc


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

    migrated = _source_hash.migrated(vault)
    modified: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    missing: list[str] = []
    for p in targets:
        if not p.exists():
            missing.append(str(p))
            continue
        rel = _rel(p, vault)
        if rel is None:
            skipped.append({"path": str(p), "reason": "outside the vault"})
            continue
        try:
            before = p.resolve().stat()
            with p.open(encoding="utf-8", newline="") as fh:
                text = fh.read()
        except (UnicodeDecodeError, OSError) as exc:
            skipped.append({"path": str(p),
                            "reason": f"unreadable: {exc.__class__.__name__}"})
            continue
        try:
            keys, new_text = _plan(
                p, text, migrated, in_content_root(rel),
                lambda stored, rel=rel: _hash_in_history(vault, rel, stored))
            if keys and not dry_run:
                _atomic_write(p, new_text, before)
        except _Skip as why:
            skipped.append({"path": str(p), "reason": str(why)})
            continue
        if keys:
            modified.append({"path": str(p), "fields": keys})

    return {
        "vault": str(vault),
        "scanned": len(targets),
        "modified": modified,
        "skipped": skipped,
        "missing": missing,
        "edit_detection": migrated,
        "dry_run": dry_run,
    }
