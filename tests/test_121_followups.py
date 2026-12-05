"""Regression tests for the #121 follow-up issues (#122, #123, #124, #126)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from runtime.service.jobs import prepare as _prep

from .prepare_support import split


def _put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))
    return p


def _fm(p: Path) -> dict:
    return yaml.safe_load(split(p.read_text(encoding="utf-8"))[0])


# ── #123: hygiene keys only where the schema lists them ──────────────────

@pytest.mark.parametrize("kind", ["claim", "entity"])
def test_claim_and_entity_get_no_hygiene_keys(atelier_env, kind):
    text = (f"---\nkind: {kind}\ncontent_hash: sha256:abc\n---\n"
            "Some words here ![img](a.png)\n")
    p = _put(atelier_env["wiki"], f"graph/atomic/{kind}.md", text)
    res = _prep.prepare_commit(paths=[str(p)])
    assert res["modified"] == []
    assert p.read_text(encoding="utf-8") == text


def test_source_still_gets_hygiene_keys(atelier_env):
    p = _put(atelier_env["wiki"], "raw/s.md",
             "---\nkind: source\n---\nSome words here ![img](a.png)\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["word_count"] == 6          # Some, words, here, img, a, png
    assert fm["embedded_assets"] == ["a.png"]


def test_kindless_legacy_page_keeps_old_behaviour(atelier_env):
    p = _put(atelier_env["wiki"], "raw/legacy.md",
             "---\ntitle: t\n---\none two\n")
    _prep.prepare_commit(paths=[str(p)])
    fm = _fm(p)
    assert fm["word_count"] == 2 and fm["embedded_assets"] == []


# ── #124: every vault timestamp follows vault.timezone ──────────────────

@pytest.mark.parametrize("mod", [
    "runtime.service.learnings.claims_io",
    "runtime.service.learnings.review",
    "runtime.service.learnings.principles",
    "runtime.service.learnings.absorb_claude",
])
def test_learning_writers_use_vault_timezone(monkeypatch, mod):
    import importlib
    from datetime import UTC, datetime

    from runtime.util import clock as _clock
    monkeypatch.setattr(_clock, "_configured_tz", lambda: "Asia/Tokyo")
    monkeypatch.setattr(_clock, "_utcnow",
                        lambda: datetime(2026, 3, 1, 0, 0, tzinfo=UTC))
    assert importlib.import_module(mod)._now_iso() == \
        "2026-03-01T09:00:00+09:00"


# ── #126: a non-UTF-8 note is a finding, not a crash ────────────────────

def test_validate_reports_non_utf8_and_keeps_going(tmp_path):
    from runtime.lint import validate_v4 as _v
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"---\ntitle: \xff\xfe\n---\nbody\n")
    good = tmp_path / "good.md"
    good.write_text("---\nschema_version: 0\n---\nbody\n", encoding="utf-8")
    findings = _v.validate_paths([bad, good], vault_root=tmp_path)
    by_page = {f.page_slug: f.message for f in findings}
    assert "not valid UTF-8" in by_page["bad.md"]
    assert "good.md" in by_page            # the run went on past the bad file
