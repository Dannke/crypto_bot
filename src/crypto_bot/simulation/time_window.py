"""UTC time bounds shared by historical-data commands."""
from datetime import UTC, datetime, timedelta


def _utc_datetime(value: str, option: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{option} expects an ISO date or datetime, got {value!r}") from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def resolve_utc_window(
    start: str | None, end: str | None, *, default_days: int,
) -> tuple[int, int]:
    """Return epoch milliseconds. Unqualified dates and datetimes denote UTC."""
    finish = datetime.now(UTC) if end is None else _utc_datetime(end, "--end")
    begin = finish - timedelta(days=default_days) if start is None else _utc_datetime(start, "--start")
    start_ms, end_ms = int(begin.timestamp() * 1000), int(finish.timestamp() * 1000)
    if end_ms <= start_ms:
        raise ValueError("--end must be later than --start (millisecond precision)")
    return start_ms, end_ms
