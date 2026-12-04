"""Shadow run: the source-hash migration + prepare_commit on a COPY of a vault.

Never writes to the real vault. Copies every markdown file of the vault (the
same set the migration scans; .git and other skipped dirs excluded) to a temp
dir, runs both steps there, and checks every file against its original:

  migration  only the content_hash line may change (one line per file)
  prepare    only word_count / embedded_assets / entry_id / content_hash /
             edited_at may change, under their rules; no file may gain an
             edited_at (no body changed); dict embedded_assets stay as they are
  both       body bytes identical; schema validation finds nothing new;
             a second prepare run is a no-op

Exit code 0 only when every check passes. Prints a JSON summary.

    python -m scripts.shadow_prepare.run --vault <path-to-vault>
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

import yaml

from runtime.lint import validate_v4 as _validate
from runtime.service.jobs import prepare as _prep
from scripts.migrate_source_content_hash import migrate as _mig
from tests.prepare_support import check_preserved, key_blocks, split

_ALLOWED = {"word_count", "embedded_assets", "entry_id", "content_hash",
            "edited_at"}

def _relink(link: Path, vault: Path, dst: Path, copied: set[Path]) -> Path:
    """Where the copy of `link` must point so the migration judges it as it
    judges the real one: a copied or missing in-vault target → inside the
    copy (so a dangling link stays dangling); a target the
    copy does not hold (not markdown, skipped dir) → the real file, which
    then sits outside the copy and is never written; else as is."""
    raw = Path(os.readlink(link))
    real = (link.parent / raw).resolve() if not raw.is_absolute() \
        else raw.resolve()
    try:
        rel = real.relative_to(vault.resolve())
    except ValueError:
        return raw                               # out of the vault: as is
    # a dangling target stays dangling inside the copy (same "unreadable")
    return dst / rel if rel in copied or not real.exists() else real


def _copy_markdown(vault: Path, dst: Path) -> None:
    """Mirror every path the migration scans, symlinks as symlinks, so the
    migration gives the copy the same verdict as the real vault (a dangling
    link stays dangling; a link out of the vault still points out of it)."""
    files = _mig._files(vault)
    copied = {f.relative_to(vault) for f in files if not f.is_symlink()}
    for src in files:
        out = dst / src.relative_to(vault)
        out.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            out.symlink_to(_relink(src, vault, dst, copied))
        elif src.is_dir():
            out.mkdir(exist_ok=True)
        else:
            shutil.copy2(src, out)


def _content_roots() -> set[str]:
    from runtime.structure import resolver as _structure
    return {_structure.content_root(), _structure.legacy_content_root()}


def _snapshot(root: Path) -> dict[Path, str]:
    # bytes-faithful: no newline translation, so a line-ending change shows
    # surrogateescape: a non-UTF-8 note (a migration warning) still compares
    return {p.relative_to(root): p.read_bytes().decode("utf-8",
                                                      "surrogateescape")
            for p in sorted(root.rglob("*.md")) if p.is_file()}


def _utf8(path: Path) -> bool:
    try:
        path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return True


def _findings(root: Path, rels: list[Path]) -> Counter[str]:
    # the validator reads text strictly; non-UTF-8 notes are migration
    # warnings already, so they are left out of the before/after compare
    paths = [root / r for r in rels if _utf8(root / r)]
    found = _validate.validate_paths(paths, vault_root=root)
    # page_slug is vault-relative, so before/after compare across temp roots
    return Counter(f"{f.page_slug}|{f.rule_id}|{f.message}" for f in found)


def _check_prepare_rules(rel: Path, before: str, after: str) -> list[str]:
    if after == before:
        return []
    try:
        fb, _ = split(before)
        fa, _ = split(after)
    except AssertionError:
        return [f"{rel}: changed a file with no LF frontmatter"]
    out = [f"{rel}: {v}" for v in check_preserved(before, after, _ALLOWED)]
    kb, ka = key_blocks(fb), key_blocks(fa)
    old = yaml.safe_load(fb) or {}
    if "edited_at" in ka and ka.get("edited_at") != kb.get("edited_at"):
        out.append(f"{rel}: edited_at added or changed with no body edit")
    if str(old.get("entry_id", "")).strip().upper() != "PENDING" and \
            ka.get("entry_id") != kb.get("entry_id"):
        out.append(f"{rel}: entry_id changed")
    assets = old.get("embedded_assets")
    if isinstance(assets, list) and any(isinstance(a, dict) for a in assets) \
            and ka.get("embedded_assets") != kb.get("embedded_assets"):
        out.append(f"{rel}: dict embedded_assets rewritten")
    if not _prep.is_source(old) and \
            ka.get("content_hash") != kb.get("content_hash"):
        out.append(f"{rel}: non-source content_hash changed")
    return out


def run(vault: Path) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="shadow-prepare-"))
    try:
        _copy_markdown(vault, tmp)
        original = _snapshot(tmp)
        violations: list[str] = []

        # ── step 1: migration ────────────────────────────────────────────
        report = _mig.migrate(tmp, apply=True)
        violations += [f"migration error: {e}" for e in report.errors]
        if not report.marker:
            violations.append("migration wrote no marker")
        migrated = _snapshot(tmp)
        for rel, before in original.items():
            after = migrated[rel]
            if after == before:
                continue
            for v in check_preserved(before, after, {"content_hash"}):
                violations.append(f"migration {rel}: {v}")
            diff = [1 for a, b in zip(before.split("\n"), after.split("\n"),
                                      strict=False) if a != b]
            if len(diff) != 1 or before.count("\n") != after.count("\n"):
                violations.append(f"migration {rel}: not a one-line change")
        # nothing outside the trees we copied could change; check the set
        if set(migrated) != set(original):
            violations.append("migration: file set changed")

        # ── step 2: prepare over every content file ──────────────────────
        roots = _content_roots()
        content = [r for r in migrated if r.parts[0] in roots]
        # prepare must see the temp copy as THE vault: the outside-vault
        # guard and the migration marker are both resolved against it
        real_root = _prep._vault_root
        _prep._vault_root = lambda: tmp
        try:
            out = _prep.prepare_commit(paths=[str(tmp / r) for r in content])
            prepared = _snapshot(tmp)
            again = _prep.prepare_commit(
                paths=[str(tmp / r) for r in content])
        finally:
            _prep._vault_root = real_root
        changed_keys: Counter[str] = Counter()
        for m in out["modified"]:
            changed_keys.update(m["fields"])
        for rel in content:
            violations += _check_prepare_rules(rel, migrated[rel],
                                               prepared[rel])

        # ── step 3: idempotence ──────────────────────────────────────────
        if again["modified"]:
            violations.append(
                f"second prepare run modified {len(again['modified'])} files")

        # ── step 4: schema validation finds nothing new ──────────────────
        all_rels = sorted(original)
        orig_dir = Path(tempfile.mkdtemp(prefix="shadow-orig-"))
        try:
            _copy_markdown(vault, orig_dir)
            before_f = _findings(orig_dir, all_rels)
            after_f = _findings(tmp, all_rels)
        finally:
            shutil.rmtree(orig_dir, ignore_errors=True)
        new_findings = after_f - before_f
        violations += [f"new validation finding: {k}" for k in new_findings]

        return {
            "files": len(original),
            "content_files": len(content),
            "migration": {"changed": len(report.would_change),
                          "missing_hash": len(report.missing_hash),
                          "errors": len(report.errors),
                          "warnings": len(report.warnings),
                          "marker": bool(report.marker)},
            "prepare": {"modified": len(out["modified"]),
                        "skipped": len(out.get("skipped", [])),
                        "changed_keys": dict(changed_keys)},
            "validation": {"before": sum(before_f.values()),
                           "after": sum(after_f.values())},
            "violations": violations,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vault", type=Path, required=True)
    args = ap.parse_args(argv)
    result = run(args.vault.expanduser())
    shown = {**result, "violations": result["violations"][:50],
             "violation_count": len(result["violations"])}
    print(json.dumps(shown, ensure_ascii=False, indent=2))
    return 1 if result["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
