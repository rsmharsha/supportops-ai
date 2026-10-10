from datetime import UTC, datetime


def utc_now() -> datetime:
    """Current time as an aware UTC datetime, cut to whole seconds.

    SQLModel rejects naive datetimes. Microseconds are dropped because MySQL rounds them while the log cuts them off,
    which would let the same event show different seconds in the database and in the log.
    """
    return datetime.now(UTC).replace(microsecond=0)
