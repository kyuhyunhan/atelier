"""One clock for every frontmatter timestamp: the value's offset and the
`timezone` label always agree."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from runtime.util import clock as _clock
from runtime.util import config as _config

WINTER = datetime(2026, 12, 4, 17, 18, 35, tzinfo=UTC)
SUMMER = datetime(2026, 7, 1, 8, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize("now,value", [
    (WINTER, "2026-12-04T18:18:35+01:00"),
    (SUMMER, "2026-07-01T10:00:00+02:00"),
])
def test_stamp_paris(monkeypatch, now, value):
    monkeypatch.setattr(_clock, "_configured_tz", lambda: "Europe/Paris")
    monkeypatch.setattr(_clock, "_utcnow", lambda: now)
    assert _clock.stamp() == {"value": value, "precision": "second",
                              "timezone": "Europe/Paris"}
    assert _clock.now_iso() == value


def test_stamp_without_config_is_true_utc(monkeypatch):
    monkeypatch.setattr(_clock, "_configured_tz", lambda: None)
    monkeypatch.setattr(_clock, "_utcnow", lambda: WINTER)
    assert _clock.stamp() == {"value": "2026-12-04T17:18:35+00:00",
                              "precision": "second", "timezone": "UTC"}


def _cfg(tmp_path: Path, vault_extra: dict) -> Path:
    data = {"vault": {"local": str(tmp_path / "v"), **vault_extra}}
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


def test_config_reads_vault_timezone(tmp_path, monkeypatch):
    monkeypatch.setattr(_config, "SECRETS_ENV", tmp_path / "none.env")
    cfg = _config.load(_cfg(tmp_path, {"timezone": "America/New_York"}))
    assert cfg.timezone == "America/New_York"


def test_config_timezone_defaults_to_none(tmp_path, monkeypatch):
    monkeypatch.setattr(_config, "SECRETS_ENV", tmp_path / "none.env")
    assert _config.load(_cfg(tmp_path, {})).timezone is None


def test_config_rejects_unknown_timezone(tmp_path, monkeypatch):
    monkeypatch.setattr(_config, "SECRETS_ENV", tmp_path / "none.env")
    with pytest.raises(ValueError, match="timezone"):
        _config.load(_cfg(tmp_path, {"timezone": "Mars/Olympus"}))


def _offset_matches_label(entry: dict) -> bool:
    from zoneinfo import ZoneInfo
    v = datetime.fromisoformat(entry["value"])
    tz = UTC if entry["timezone"] == "UTC" else ZoneInfo(entry["timezone"])
    return v.utcoffset() == v.astimezone(tz).utcoffset()


def test_new_doc_raw_created_at_label_matches_offset(atelier_env, monkeypatch):
    from runtime.service.jobs import new_doc as _nd
    monkeypatch.setattr(_clock, "_configured_tz", lambda: "Europe/Paris")
    monkeypatch.setattr(_clock, "_utcnow", lambda: WINTER)
    out = _nd.new_doc(template="raw", name="clock-check", fields={})
    text = Path(out["path"]).read_text(encoding="utf-8")
    fm = yaml.safe_load(text.split("---", 2)[1])
    entry = fm["created_at"][0]
    assert entry["timezone"] == "Europe/Paris"
    assert _offset_matches_label(entry)


def test_youtube_fallback_created_at_and_body_hash(atelier_env, monkeypatch):
    from runtime.service.jobs import youtube as _yt

    from .prepare_support import body_hash, split
    from .test_prepare_and_youtube import _FAKE_METADATA, _FAKE_VTT
    monkeypatch.setattr(_clock, "_configured_tz", lambda: "Europe/Paris")
    monkeypatch.setattr(_clock, "_utcnow", lambda: WINTER)
    meta = {**_FAKE_METADATA, "upload_date": None}
    out = _yt.youtube_ingest(url="https://youtube.com/watch?v=abc123",
                             metadata_runner=lambda url: meta,
                             text_fetcher=lambda url: _FAKE_VTT)
    fm_text, body = split(Path(out["path"]).read_text(encoding="utf-8"))
    fm = yaml.safe_load(fm_text)
    entry = fm["created_at"][0]
    assert entry == {"value": "2026-12-04T18:18:35+01:00",
                     "precision": "second", "timezone": "Europe/Paris"}
    assert fm["content_hash"] == body_hash(body)


def test_youtube_upload_date_stays_true_utc(atelier_env):
    from runtime.service.jobs import youtube as _yt

    from .test_prepare_and_youtube import _FAKE_METADATA, _FAKE_VTT
    out = _yt.youtube_ingest(url="https://youtube.com/watch?v=abc123",
                             metadata_runner=lambda url: _FAKE_METADATA,
                             text_fetcher=lambda url: _FAKE_VTT)
    fm = yaml.safe_load(Path(out["path"]).read_text(encoding="utf-8")
                        .split("---", 2)[1])
    entry = fm["created_at"][0]
    assert entry["timezone"] == "UTC" and entry["value"].endswith("+00:00")
