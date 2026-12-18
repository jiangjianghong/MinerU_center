"""Timezone helpers used by persistence and API serialization."""

from datetime import datetime, timezone

UTC = timezone.utc


def utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_utc_iso(value: datetime | str | None) -> str | None:
    parsed = _parse_utc(value)
    if parsed is None:
        return None
    return parsed.isoformat().replace("+00:00", "Z")


def to_official_iso(value: datetime | str | None) -> str | None:
    parsed = _parse_utc(value)
    if parsed is None:
        return None
    return parsed.isoformat()
