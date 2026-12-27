"""GTFS date/time helpers, including >24:00:00 service-day times and exceptions."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import GtfsError

DAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_CALENDAR_DAYS = 3660


def parse_gtfs_time(value: str) -> int:
    """Parse ``H:MM:SS`` / ``HH:MM:SS`` (hours may exceed 24) into seconds."""
    text = (value or "").strip()
    if not text:
        raise GtfsError("empty GTFS time")
    parts = text.split(":")
    if len(parts) != 3:
        raise GtfsError(f"invalid GTFS time {value!r}: expected H:MM:SS")
    h_text, m_text, s_text = parts
    if not h_text.isdigit() or not m_text.isdigit() or not s_text.isdigit():
        raise GtfsError(f"invalid GTFS time {value!r}: non-numeric fields")
    if len(m_text) != 2 or len(s_text) != 2:
        raise GtfsError(f"invalid GTFS time {value!r}: minutes and seconds must be two digits")
    hours = int(h_text)
    minutes = int(m_text)
    seconds = int(s_text)
    if minutes > 59 or seconds > 59:
        raise GtfsError(f"invalid GTFS time {value!r}: minutes/seconds out of range")
    return hours * 3600 + minutes * 60 + seconds


def format_gtfs_time(seconds: int) -> str:
    """Format non-negative seconds since service-day midnight as ``HH:MM:SS`` (hours may exceed 23)."""
    if seconds < 0:
        raise ValueError(f"cannot format negative GTFS time: {seconds}")
    hours, rem = divmod(int(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def parse_gtfs_date(value: str) -> dt.date:
    """Parse a static-GTFS / GTFS-RT ``YYYYMMDD`` date."""
    text = (value or "").strip()
    if len(text) != 8 or not text.isdigit():
        raise GtfsError(f"invalid GTFS date {value!r}: expected YYYYMMDD")
    try:
        return dt.date(int(text[0:4]), int(text[4:6]), int(text[6:8]))
    except ValueError as exc:
        raise GtfsError(f"invalid GTFS date {value!r}: {exc}") from exc


def parse_iso_date(value: str) -> dt.date:
    """Parse an ISO ``YYYY-MM-DD`` date (CLI and fixture convenience)."""
    text = (value or "").strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise GtfsError(f"invalid ISO date {value!r}: expected YYYY-MM-DD")
    try:
        return dt.date.fromisoformat(text)
    except ValueError as exc:
        raise GtfsError(f"invalid ISO date {value!r}: {exc}") from exc


def format_gtfs_date(value: dt.date) -> str:
    return value.strftime("%Y%m%d")


def parse_exception_type(value: str) -> int:
    text = (value or "").strip()
    if text not in {"1", "2"}:
        raise GtfsError(f"invalid calendar_dates exception_type {value!r}: expected 1 or 2")
    return int(text)


def build_service_dates(
    calendar_rows: Iterable[Mapping[str, str]],
    calendar_dates_rows: Iterable[Mapping[str, str]],
    *,
    max_days: int = MAX_CALENDAR_DAYS,
) -> dict[str, frozenset[dt.date]]:
    """Resolve weekly calendar patterns plus calendar_dates exceptions into active dates.

    calendar_dates rows are applied in file order on top of the weekly pattern:
    exception_type 1 adds the date, exception_type 2 removes it. Calendar spans
    longer than ``max_days`` are rejected to keep memory bounded.
    """
    active: dict[str, set[dt.date]] = {}

    for row in calendar_rows:
        service_id = (row.get("service_id") or "").strip()
        if not service_id:
            raise GtfsError("calendar row missing service_id")
        start = parse_gtfs_date(row.get("start_date", ""))
        end = parse_gtfs_date(row.get("end_date", ""))
        if end < start:
            raise GtfsError(f"calendar {service_id!r}: end_date before start_date")
        if (end - start).days + 1 > max_days:
            raise GtfsError(f"calendar {service_id!r}: span exceeds {max_days} days")
        flags = []
        for day in DAY_FIELDS:
            raw = (row.get(day) or "").strip()
            if raw not in {"0", "1"}:
                raise GtfsError(f"calendar {service_id!r}: invalid {day} flag {raw!r}")
            flags.append(raw == "1")
        dates = active.setdefault(service_id, set())
        current = start
        one_day = dt.timedelta(days=1)
        while current <= end:
            if flags[current.weekday()]:
                dates.add(current)
            current += one_day

    for row in calendar_dates_rows:
        service_id = (row.get("service_id") or "").strip()
        if not service_id:
            raise GtfsError("calendar_dates row missing service_id")
        date = parse_gtfs_date(row.get("date", ""))
        exception_type = parse_exception_type(row.get("exception_type", ""))
        dates = active.setdefault(service_id, set())
        if exception_type == 1:
            dates.add(date)
        else:
            dates.discard(date)

    return {service_id: frozenset(dates) for service_id, dates in active.items()}


def get_zoneinfo(tz_name: str) -> ZoneInfo:
    name = (tz_name or "").strip() or "UTC"
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise GtfsError(f"unknown agency timezone {name!r}") from exc


def timestamp_to_local_date(timestamp: int, tz_name: str) -> dt.date:
    """Convert a POSIX timestamp to the service date in the agency's local timezone."""
    return dt.datetime.fromtimestamp(int(timestamp), tz=get_zoneinfo(tz_name)).date()
