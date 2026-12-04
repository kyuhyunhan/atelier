"""prepare_commit must never damage a vault file.

For every corpus shape and every scenario:
  P1  body bytes unchanged
  P2  every top-level frontmatter key outside the allowed set keeps its exact
      text block (no re-dump, no re-quoting, no comment loss, same order)
  P3  allowed keys change only under their rule
  P4  a second run is a byte-identical no-op
  P5  dry_run writes nothing and reports the same files as a real run
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from runtime.service.jobs import prepare as _prep
from runtime.util import clock as _clock

from .prepare_support import Case, body_hash, check_preserved, corpus, key_blocks, split

ALLOWED = {"word_count", "embedded_assets", "entry_id", "content_hash",
           "edited_at"}
FIXED_NOW = datetime(2026, 12, 4, 17, 18, 35, tzinfo=UTC)   # 18:18:35 Berlin


@pytest.fixture
def berlin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_clock, "_configured_tz", lambda: "Europe/Berlin")
    monkeypatch.setattr(_clock, "_utcnow", lambda: FIXED_NOW)


def _place(vault: Path, case: Case) -> Path:
    sub = "graph/atomic" if case.kind == "claim" else "raw/personal/notes"
    p = vault / sub / case.filename
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(case.text.encode("utf-8"))
    return p


CASES = corpus()


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_p1_p2_only_allowed_keys_change(atelier_env: dict, berlin: None,
                                        case: Case) -> None:
    p = _place(atelier_env["wiki"], case)
    _prep.prepare_commit(paths=[str(p)])
    after = p.read_text(encoding="utf-8")
    assert check_preserved(case.text, after, ALLOWED) == []


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_p3_allowed_keys_follow_their_rules(atelier_env: dict, berlin: None,
                                            case: Case) -> None:
    p = _place(atelier_env["wiki"], case)
    _prep.prepare_commit(paths=[str(p)])
    after = p.read_text(encoding="utf-8")
    fb, body = split(case.text)
    fa, _ = split(after)
    before, now = yaml.safe_load(fb), yaml.safe_load(fa)
    kb, ka = key_blocks(fb), key_blocks(fa)

    # entry_id: changes only when it was PENDING
    if str(before.get("entry_id")) != "PENDING":
        assert ka.get("entry_id") == kb.get("entry_id")
    else:
        assert now["entry_id"] != "PENDING"

    # embedded_assets: a list holding any dict is never rewritten
    old_assets = before.get("embedded_assets")
    if isinstance(old_assets, list) and any(isinstance(a, dict)
                                            for a in old_assets):
        assert ka["embedded_assets"] == kb["embedded_assets"]

    # content_hash: sources end on the body hash; other kinds are untouched
    if case.kind == "source":
        assert now["content_hash"] == body_hash(body)
    else:
        assert ka["content_hash"] == kb["content_hash"]

    # edited_at: never added before the migration marker exists, whatever
    # the stored hash convention (no body change happened)
    if "edited_at" in kb:
        assert ka["edited_at"] == kb["edited_at"]
    else:
        assert "edited_at" not in ka


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_p4_second_run_is_noop(atelier_env: dict, berlin: None,
                               case: Case) -> None:
    p = _place(atelier_env["wiki"], case)
    _prep.prepare_commit(paths=[str(p)])
    once = p.read_bytes()
    out = _prep.prepare_commit(paths=[str(p)])
    assert p.read_bytes() == once
    assert out["modified"] == []


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_p5_dry_run_writes_nothing_and_matches(atelier_env: dict,
                                               berlin: None,
                                               case: Case) -> None:
    p = _place(atelier_env["wiki"], case)
    dry = _prep.prepare_commit(paths=[str(p)], dry_run=True)
    assert p.read_bytes() == case.text.encode("utf-8")
    real = _prep.prepare_commit(paths=[str(p)])
    assert [m["path"] for m in dry["modified"]] == \
           [m["path"] for m in real["modified"]]


def test_scan_all_requires_explicit_opt_in(atelier_env: dict) -> None:
    with pytest.raises(ValueError, match="paths"):
        _prep.prepare_commit()


def test_scan_all_opt_in_still_preserves(atelier_env: dict,
                                         berlin: None) -> None:
    vault = atelier_env["wiki"]
    placed = {_place(vault, c): c for c in CASES if c.kind == "source"}
    _prep.prepare_commit(scan_all=True)
    for p, c in placed.items():
        assert check_preserved(c.text, p.read_text(encoding="utf-8"),
                               ALLOWED) == [], c.name


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_after_migration_only_a_non_body_hash_is_an_edit(atelier_env: dict,
                                                        berlin: None,
                                                        case: Case) -> None:
    """Why the migration must run first: once the marker exists, any stored
    hash other than the body hash means the body changed."""
    from .prepare_support import mark_migrated
    mark_migrated(atelier_env["wiki"])
    p = _place(atelier_env["wiki"], case)
    _prep.prepare_commit(paths=[str(p)])
    after = p.read_text(encoding="utf-8")
    assert check_preserved(case.text, after, ALLOWED) == []
    kb, ka = key_blocks(split(case.text)[0]), key_blocks(split(after)[0])
    stamped = ka.get("edited_at") != kb.get("edited_at")
    assert stamped == (case.kind == "source"
                       and case.hash_shape in {"fm_json", "raw_body", "unknown"})
