"""One-time migration: every `kind: source` content_hash → sha256(body.strip()).

The schema defines a source's content_hash as the content address of its body
(base.yaml), and prepare_commit now detects real edits by comparing against
it. Older writers stored other hashes (frontmatter JSON, unstripped body,
unknown). This rewrites them to the body hash so prepare starts from a clean
baseline and never mistakes them for edits.

Safety properties:
- **One line per file.** Only the `content_hash:` line changes. The file is
  patched as text; the YAML is never re-dumped.
- **Verified before write.** Every new text is checked: the same number of
  lines, exactly one differing line (the hash line), the frontmatter still
  parses, and every other key loads to the same value. Any failure is an
  error, and that file is left untouched.
- **Ambiguity is an error, not a guess.** For a file that is (or, when it
  cannot be parsed, looks like) a `kind: source` node: two `content_hash:`
  lines, a hash key not on a plain `content_hash:` line, unparseable YAML,
  an unclosed fence or non-UTF-8 bytes → an error, and no marker is
  written. The same problems in any other file are only warnings: an
  unrelated note can never block the migration.
- **Sources only** (prepare.is_source: `kind: source`, the schema's class
  field) inside the content root (prepare.in_content_root, the scope prepare
  manages). Claims, entities, kindless legacy pages and templates elsewhere
  are left alone.
- **Safe writes** (runtime.util.atomic_write): atomic, a symlink's target is
  rewritten and the link kept, the mode is kept, a file that changed since
  it was read is not written. A symlink whose target is outside the vault
  is never followed for writing.
- **No edited_at.** A hash fix is not an edit.
- **Idempotent + reversible via git.** A second run changes nothing.
- **Marker.** A clean `--apply` (no errors) writes
  `<graph_root>/meta/source-content-hash.yaml`. prepare_commit stamps
  `edited_at` on a hash mismatch only once that marker exists.

Dry-run by default; pass --apply to write.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from runtime.service.jobs.prepare import _FM_RE, in_content_root, is_source
from runtime.util import atomic_write as _atomic
from runtime.util import clock as _clock
from runtime.util import source_hash as _source_hash
from runtime.util.source_hash import source_body_hash as body_hash

_HASH_LINE_RE = re.compile(r"^content_hash:[^\r\n]*(?=\r?\n|\Z)", re.MULTILINE)
_SKIP_DIRS = {".git", "node_modules", ".obsidian"}
def _frontmatter_bytes(raw: bytes) -> bytes:
    """The bytes between the opening fence and the next fence line — never
    the body. When the fence never closes, only the lines up to the first
    blank line count: a YAML block has no blank line, a body usually does."""
    if not raw.startswith(b"---"):
        return b""
    m = re.search(rb"\r?\n---[ \t]*(\r?\n|\Z)", raw)
    if m:
        return raw[: m.start()]
    blank = re.search(rb"\r?\n[ \t]*\r?\n", raw)
    return raw[: blank.start()] if blank else raw


_KIND_SOURCE_RE = re.compile(rb"^kind:[ \t]*['\"]?source['\"]?[ \t]*\r?$",
                             re.MULTILINE)


@dataclass
class Report:
    applied: bool
    scanned: int = 0
    would_change: list[str] = field(default_factory=list)
    missing_hash: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    marker: str | None = None


def _files(vault: Path) -> list[Path]:
    return sorted(p for p in vault.rglob("*.md")
                  if not (_SKIP_DIRS & set(p.relative_to(vault).parts)))


def _verify(old: str, new: str, want: str) -> str | None:
    """None when `new` is `old` with only the hash line changed to `want`."""
    lo, ln = old.split("\n"), new.split("\n")
    if len(lo) != len(ln):
        return "line count changed"
    diff = [(a, b) for a, b in zip(lo, ln, strict=True) if a != b]
    if len(diff) != 1 or not diff[0][0].startswith("content_hash:") \
            or diff[0][1].rstrip("\r") != f"content_hash: {want}":
        return f"unexpected diff: {diff!r}"
    mo, mn = _FM_RE.match(old), _FM_RE.match(new)
    if not mo or not mn or mo.group(4) != mn.group(4) \
            or mo.group(1) != mn.group(1) or mo.group(3) != mn.group(3):
        return "body or fence changed"
    fo, fn = yaml.safe_load(mo.group(2)), yaml.safe_load(mn.group(2))
    if fn.get("content_hash") != want:
        return "hash did not land"
    fo.pop("content_hash", None)
    fn.pop("content_hash", None)
    if fo != fn:
        return "another key changed value"
    return None


def _marker_time() -> str:
    # taken before any write: a config problem must not stop the run halfway
    try:
        return _clock.now_iso()
    except (ValueError, OSError):
        return datetime.now(UTC).isoformat(timespec="seconds")


def migrate(vault: Path, *, apply: bool = False) -> Report:
    report = Report(applied=apply)
    stamp_time = _marker_time()
    root = vault.resolve()
    for p in _files(vault):
        report.scanned += 1
        # scope by the RESOLVED path, exactly as prepare does
        try:
            rel = p.resolve().relative_to(root)
        except ValueError:
            # prepare never writes there either: a warning, never a blocker
            report.warnings.append(f"{p}: symlink to a file outside the vault")
            continue
        managed = in_content_root(rel)
        if p.is_dir():
            report.warnings.append(f"{p}: a directory, not a file")
            continue
        try:
            before = p.stat()
            raw = p.read_bytes()
        except OSError as exc:      # broken symlink, permissions, cloud stub
            # inside the content root it may be a source that would keep a
            # stale hash: block the marker
            (report.errors if managed else report.warnings).append(
                f"{p}: unreadable: {exc.__class__.__name__}")
            continue
        looks_source = managed and bool(
            _KIND_SOURCE_RE.search(_frontmatter_bytes(raw)))

        def problem(msg: str, path: Path = p, src: bool = looks_source) -> None:
            (report.errors if src else report.warnings).append(f"{path}: {msg}")

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            problem("not UTF-8")
            continue
        if not text.startswith("---"):
            continue
        m = _FM_RE.match(text)
        if not m:
            problem("frontmatter fence not closed")
            continue
        open_fence, fm_text, close_fence, body = m.groups()
        try:
            fm = yaml.safe_load(fm_text)
        except yaml.YAMLError as exc:
            problem(f"yaml error: {exc.__class__.__name__}")
            continue
        if not isinstance(fm, dict) or not is_source(fm) or not managed:
            continue
        lines = _HASH_LINE_RE.findall(fm_text)
        if not lines:
            if "content_hash" in fm:
                report.errors.append(
                    f"{p}: content_hash is not on a plain `content_hash:` line")
            else:
                report.missing_hash.append(str(p))
            continue
        if len(lines) > 1:
            report.errors.append(f"{p}: {len(lines)} content_hash lines")
            continue
        want = body_hash(body)
        if fm.get("content_hash") == want:
            continue
        new_fm = _HASH_LINE_RE.sub(f"content_hash: {want}", fm_text, count=1)
        new_text = open_fence + new_fm + close_fence + body
        problem = _verify(text, new_text, want)
        if problem:
            report.errors.append(f"{p}: {problem}")
            continue
        if apply:
            try:
                _atomic.replace_text(p, new_text, before)
            except (_atomic.Changed, _atomic.Linked, _atomic.ReadOnly,
                    OSError) as exc:
                report.errors.append(
                    f"{p}: not written: {exc.__class__.__name__}")
                continue
        report.would_change.append(str(p))
    if apply and not report.errors:
        marker = _source_hash.marker_path(vault)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(yaml.safe_dump({
            "version": _source_hash.HASH_VERSION,
            "migrated_at": stamp_time,
            "changed": len(report.would_change),
        }, sort_keys=True), encoding="utf-8")
        report.marker = str(marker)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vault", type=Path, required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    report = migrate(args.vault.expanduser(), apply=args.apply)
    summary = {k: (len(v) if isinstance(v, list) else v)
               for k, v in asdict(report).items()}
    print(json.dumps(summary, ensure_ascii=False))
    for e in report.errors:
        print("ERROR", e, file=sys.stderr)
    for w in report.warnings:
        print("WARN ", w, file=sys.stderr)
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
