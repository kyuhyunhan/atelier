"""edited_at rules: stamp a real body edit once, never a metadata touch."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from runtime.service.jobs import prepare as _prep
from runtime.util import clock as _clock

from .prepare_support import (
    body_hash,
    check_preserved,
    corpus,
    fm_json_hash,
    key_blocks,
    mark_migrated,
    raw_body_hash,
    split,
)

WINTER = datetime(2026, 12, 4, 17, 18, 35, tzinfo=UTC)
SUMMER = datetime(2026, 7, 1, 8, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _migrated(atelier_env: dict) -> None:
    """Edit detection is on in this module (the migration has run)."""
    mark_migrated(atelier_env["wiki"])


def _set(monkeypatch: pytest.MonkeyPatch, tz: str | None,
         now: datetime = WINTER) -> None:
    monkeypatch.setattr(_clock, "_configured_tz", lambda: tz)
    monkeypatch.setattr(_clock, "_utcnow", lambda: now)


def _src(vault: Path, name: str, content_hash: str | None, body: str,
         extra: str = "", word_count: int = 1) -> Path:
    fm = ("entry_id: 44444444-5555-5666-8777-888888888888\n"
          "kind: source\nschema_version: 7\n"
          + (f"content_hash: {content_hash}\n" if content_hash else "")
          + extra + f"title: t\nword_count: {word_count}\n")
    p = vault / "raw" / "personal" / "diary" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\n{fm}---\n{body}", encoding="utf-8")
    return p


def _fm(p: Path) -> dict:
    return yaml.safe_load(split(p.read_text(encoding="utf-8"))[0])


def test_new_file_gets_hash_baseline_and_no_edited_at(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    p = _src(atelier_env["wiki"], "new.md", None, "alpha beta\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["content_hash"] == body_hash("alpha beta\n")
    assert "edited_at" not in fm


def test_word_count_only_change_gets_no_edited_at(atelier_env, monkeypatch):
    """The 2026-12-04 incident: word_count recalculated on a fresh file."""
    _set(monkeypatch, "Europe/Berlin")
    body = "alpha beta gamma\n"
    p = _src(atelier_env["wiki"], "wc.md", body_hash(body), body, word_count=271)
    out = _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert out["modified"], "word_count should still be fixed"
    assert fm["word_count"] == 3
    assert "edited_at" not in fm


def test_body_edit_appends_exactly_one_berlin_stamp(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    p = _src(atelier_env["wiki"], "edit.md", body_hash("old body\n"),
             "new body text\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["edited_at"] == [{"value": "2026-12-04T18:18:35+01:00",
                                "precision": "second",
                                "timezone": "Europe/Berlin"}]
    assert fm["content_hash"] == body_hash("new body text\n")
    # and the edit is consumed: a second run adds nothing
    _prep.prepare_commit(paths=[str(p)])
    assert len(_fm(p)["edited_at"]) == 1


def test_whitespace_only_edge_change_is_not_an_edit(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    p = _src(atelier_env["wiki"], "ws.md", body_hash("same\n"), "\n\nsame\n\n")
    _prep.prepare_commit(paths=[str(p)])
    assert "edited_at" not in _fm(p)


def test_summer_stamp_uses_dst_offset(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin", SUMMER)
    p = _src(atelier_env["wiki"], "dst.md", body_hash("a\n"), "b\n")
    _prep.prepare_commit(paths=[str(p)])
    stamp = _fm(p)["edited_at"][0]
    assert stamp["value"] == "2026-07-01T10:00:00+02:00"
    assert stamp["timezone"] == "Europe/Berlin"


def test_no_configured_tz_writes_true_utc(atelier_env, monkeypatch):
    _set(monkeypatch, None)
    p = _src(atelier_env["wiki"], "utc.md", body_hash("a\n"), "b\n")
    _prep.prepare_commit(paths=[str(p)])
    stamp = _fm(p)["edited_at"][0]
    assert stamp["value"] == "2026-12-04T17:18:35+00:00"
    assert stamp["timezone"] == "UTC"


def test_append_keeps_existing_stamps_byte_identical(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    old = ("edited_at:\n- value: 2026-04-04T10:00:00+02:00\n"
           "  precision: second\n  timezone: CEST\n")
    p = _src(atelier_env["wiki"], "app.md", body_hash("a\n"), "b\n", extra=old)
    before = p.read_text(encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    after = p.read_text(encoding="utf-8")
    assert key_blocks(split(after)[0])["edited_at"].startswith(old)
    assert len(_fm(p)["edited_at"]) == 2
    assert check_preserved(before, after, {"edited_at", "content_hash",
                                           "word_count", "embedded_assets"}) == []


@pytest.mark.parametrize("legacy", ["fm_json", "raw_body", "unknown"])
def test_before_migration_any_mismatch_rebaselines_silently(
        atelier_env, monkeypatch, legacy):
    from runtime.util import source_hash as _sh
    _sh.marker_path(atelier_env["wiki"]).unlink()
    _set(monkeypatch, "Europe/Berlin")
    body = "legacy body\n"
    p = _src(atelier_env["wiki"], f"{legacy}.md", "PLACEHOLDER", body)
    fm = _fm(p)
    h = {"fm_json": fm_json_hash(fm), "raw_body": raw_body_hash(body),
         "unknown": "sha256:" + "f" * 64}[legacy]
    p.write_text(p.read_text(encoding="utf-8").replace("PLACEHOLDER", h),
                 encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["content_hash"] == body_hash(body)
    assert "edited_at" not in fm


def test_new_stamp_lands_at_sorted_position(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    p = atelier_env["wiki"] / "raw" / "pos.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        f"---\ncontent_hash: {body_hash('a')}\ndomain: personal\n"
        "embedded_assets: []\nentry_id: x\nkind: source\ntitle: t\n"
        "word_count: 1\n---\nb\n", encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    keys = list(key_blocks(split(p.read_text(encoding="utf-8"))[0]))
    assert keys.index("edited_at") == keys.index("embedded_assets") - 1


def test_claim_never_gets_edited_at_or_new_hash(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    claim = next(c for c in corpus() if c.kind == "claim")
    p = atelier_env["wiki"] / "graph" / "atomic" / claim.filename
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(claim.text.replace("Do the thing.", "Do another thing."),
                 encoding="utf-8")
    before = p.read_text(encoding="utf-8")
    _prep.prepare_commit(paths=[str(p)])
    kb = key_blocks(split(before)[0])
    ka = key_blocks(split(p.read_text(encoding="utf-8"))[0])
    assert ka["content_hash"] == kb["content_hash"]
    assert "edited_at" not in ka


def test_after_migration_a_mismatch_is_an_edit(atelier_env, monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    p = _src(atelier_env["wiki"], "post.md", "sha256:" + "e" * 64, "body\n")
    out = _prep.prepare_commit(paths=[str(p)])
    assert out["edit_detection"] is True
    assert len(_fm(p)["edited_at"]) == 1


def test_crlf_checkout_of_lf_hashed_body_is_not_an_edit(atelier_env,
                                                         monkeypatch):
    _set(monkeypatch, "Europe/Berlin")
    lf_body = "line one\nline two\n"
    p = _src(atelier_env["wiki"], "crlf.md", body_hash(lf_body), "x")
    text = p.read_text(encoding="utf-8").replace("x", "")
    p.write_bytes((text + lf_body.replace("\n", "\r\n")).encode("utf-8"))
    _prep.prepare_commit(paths=[str(p)])
    assert "edited_at" not in _fm(p)


@pytest.mark.parametrize("history", [
    "edited_at: '2026-01-01T00:00:00+01:00'\n",
    "edited_at: {value: '2026-01-01T00:00:00+01:00'}\n",
    "edited_at: [{value: '2026-01-01T00:00:00+01:00'}]\n",
])
def test_unusual_history_is_never_rewritten(atelier_env, monkeypatch, history):
    _set(monkeypatch, "Europe/Berlin")
    p = _src(atelier_env["wiki"], "hist.md", body_hash("old\n"), "new\n",
             extra=history)
    before = p.read_bytes()
    out = _prep.prepare_commit(paths=[str(p)])
    assert p.read_bytes() == before
    assert out["skipped"] and out["modified"] == []
