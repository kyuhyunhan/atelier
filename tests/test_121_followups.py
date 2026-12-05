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
