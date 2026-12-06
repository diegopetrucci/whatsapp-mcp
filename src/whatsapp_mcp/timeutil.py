"""Core Data timestamp conversion."""

from datetime import UTC, datetime, timedelta

CORE_DATA_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)


def core_data_to_iso(seconds: float | None) -> str | None:
    """Convert seconds since 2001-01-01 UTC to ISO-8601 UTC (``...Z``); None passes through."""
    if seconds is None:
        return None
    try:
        dt = CORE_DATA_EPOCH + timedelta(seconds=seconds)
    except OverflowError, ValueError:
        return None
    return dt.isoformat().replace("+00:00", "Z")


def iso_to_core_data(value: str) -> float:
    """Parse ISO-8601 (``Z``/offset; naive means UTC) to Core Data seconds. Raises ValueError."""
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return (dt - CORE_DATA_EPOCH).total_seconds()
