"""One-time migration: every `kind: source` content_hash becomes the body
hash. The ONLY byte change allowed per file is the content_hash line."""
from __future__ import annotations

from pathlib import Path

import yaml

from scripts.migrate_source_content_hash import migrate as _mig

from .prepare_support import body_hash, check_preserved, corpus, split

CASES = corpus()


def _vault(tmp_path: Path) -> tuple[Path, dict[Path, str]]:
    vault = tmp_path / "vault"
    placed: dict[Path, str] = {}
    for c in CASES:
        sub = "graph/atomic" if c.kind == "claim" else "raw/personal/faith"
        p = vault / sub / c.filename
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(c.text.encode("utf-8"))
        placed[p] = c.text
    return vault, placed


def _changed_lines(a: str, b: str) -> list[tuple[str, str]]:
    la, lb = a.split("\n"), b.split("\n")
    assert len(la) == len(lb), "line count changed"
    return [(x, y) for x, y in zip(la, lb, strict=True) if x != y]


def test_dry_run_is_default_and_writes_nothing(tmp_path):
    vault, placed = _vault(tmp_path)
    report = _mig.migrate(vault)
    assert report.applied is False
    for p, text in placed.items():
        assert p.read_text(encoding="utf-8") == text
    assert report.would_change  # some corpus files are off-convention


def test_apply_changes_only_the_content_hash_line(tmp_path):
    vault, placed = _vault(tmp_path)
    report = _mig.migrate(vault, apply=True)
    assert report.errors == []
    for p, before in placed.items():
        after = p.read_text(encoding="utf-8")
        assert check_preserved(before, after, {"content_hash"}) == [], p.name
        diff = _changed_lines(before, after)
        assert len(diff) <= 1, p.name
        for old, new in diff:
            assert old.startswith("content_hash:")
            assert new.startswith("content_hash: sha256:")


def test_sources_end_on_body_hash_claims_untouched(tmp_path):
    vault, placed = _vault(tmp_path)
    _mig.migrate(vault, apply=True)
    for p, before in placed.items():
        fm_text, body = split(p.read_text(encoding="utf-8"))
        fm = yaml.safe_load(fm_text)
        if fm.get("kind") == "source" and "content_hash" in fm:
            assert fm["content_hash"] == body_hash(body), p.name
        if fm.get("kind") == "claim":
            assert p.read_text(encoding="utf-8") == before
        assert "edited_at" not in fm or "edited_at" in yaml.safe_load(
            split(before)[0])


def test_source_without_hash_is_reported_not_added(tmp_path):
    vault, placed = _vault(tmp_path)
    report = _mig.migrate(vault, apply=True)
    fresh = next(p for p in placed if p.name == "한글-파일명.md")
    assert fresh.read_text(encoding="utf-8") == placed[fresh]
    assert str(fresh) in report.missing_hash


def test_quoted_hash_value_is_replaced(tmp_path):
    p = tmp_path / "vault" / "raw" / "q.md"
    p.parent.mkdir(parents=True)
    text = "---\ncontent_hash: 'sha256:abc'\nkind: source\ntitle: q\n---\nbody\n"
    p.write_text(text, encoding="utf-8")
    _mig.migrate(tmp_path / "vault", apply=True)
    assert f"content_hash: {body_hash('body')}\n" in p.read_text(encoding="utf-8")


def test_second_apply_is_a_noop(tmp_path):
    vault, _ = _vault(tmp_path)
    _mig.migrate(vault, apply=True)
    snap = {p: p.read_bytes() for p in vault.rglob("*.md")}
    report = _mig.migrate(vault, apply=True)
    assert report.would_change == []
    assert {p: p.read_bytes() for p in vault.rglob("*.md")} == snap


def test_unparseable_file_is_reported_and_untouched(tmp_path):
    p = tmp_path / "vault" / "raw" / "bad.md"
    p.parent.mkdir(parents=True)
    text = "---\nkind: source\ncontent_hash: x\n  : : bad yaml [\n---\nbody\n"
    p.write_text(text, encoding="utf-8")
    report = _mig.migrate(tmp_path / "vault", apply=True)
    assert p.read_text(encoding="utf-8") == text
    assert any(str(p) in e for e in report.errors)


def test_two_hash_lines_is_an_error_not_a_guess(tmp_path):
    p = tmp_path / "vault" / "raw" / "dup.md"
    p.parent.mkdir(parents=True)
    text = "---\ncontent_hash: a\ncontent_hash: b\nkind: source\n---\nbody\n"
    p.write_text(text, encoding="utf-8")
    report = _mig.migrate(tmp_path / "vault", apply=True)
    assert p.read_text(encoding="utf-8") == text
    assert any(str(p) in e for e in report.errors)
