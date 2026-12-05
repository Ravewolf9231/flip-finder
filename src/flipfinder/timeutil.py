"""UTC timestamps as ISO-8601 text, the format stored in the database."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

FMT = "%Y-%m-%dT%H:%M:%SZ"


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(FMT)


def parse(text: str) -> datetime:
    """Accepts '2026-12-04', '2026-12-04T18:30:00Z', '2026-12-04T18:30:00.000Z', '+00:00' offsets."""
    t = text.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(t)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def days_ago(days: float, ref: datetime | None = None) -> str:
    return iso((ref or now()) - timedelta(days=days))


def days_between(a: str, b: str) -> float:
    return (parse(b) - parse(a)).total_seconds() / 86400
