from datetime import UTC, datetime


def utc_now() -> datetime:
    """Current time as an aware UTC datetime. SQLModel rejects naive datetimes for datetime fields."""
    return datetime.now(UTC)
