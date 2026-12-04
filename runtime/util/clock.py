"""The one clock for frontmatter timestamps.

Every `{value, precision, timezone}` entry the engine writes comes from
`stamp()`, so the value's UTC offset and the `timezone` label always agree.
The zone is `vault.timezone` from config (an IANA name such as
Europe/Berlin). Without it, the value is true UTC and the label is "UTC".
"""
from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _configured_tz() -> str | None:
    from . import config as _config
    try:
        return _config.load().timezone
    except FileNotFoundError:
        return None


def _zone() -> tuple[tzinfo, str]:
    name = _configured_tz()
    if not name:
        return UTC, "UTC"
    return ZoneInfo(name), name


def now() -> datetime:
    zone, _ = _zone()
    return _utcnow().astimezone(zone)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def stamp() -> dict[str, str]:
    zone, label = _zone()
    value = _utcnow().astimezone(zone).isoformat(timespec="seconds")
    return {"value": value, "precision": "second", "timezone": label}
