"""UTC clock for durable records."""

from datetime import UTC, datetime


def utcnow() -> str:
    """Return an offset-aware UTC timestamp for durable records."""
    return datetime.now(UTC).isoformat()
