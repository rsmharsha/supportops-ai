from datetime import UTC, datetime


def utc_now() -> datetime:
    """Current UTC time without tzinfo, because MySQL DATETIME columns do not store a time zone."""
    return datetime.now(UTC).replace(tzinfo=None)
