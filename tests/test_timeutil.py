from __future__ import annotations

import datetime as dt

import pytest

from tripswap.errors import GtfsError
from tripswap.timeutil import (
    build_service_dates,
    format_gtfs_date,
    format_gtfs_time,
    get_zoneinfo,
    parse_gtfs_date,
    parse_gtfs_time,
    parse_iso_date,
    timestamp_to_local_date,
)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("00:00:00", 0),
        ("7:05:09", 25509),
        ("07:05:09", 25509),
        ("23:59:59", 86399),
        ("24:00:00", 86400),
        ("24:10:00", 87000),
        ("25:00:30", 90030),
        ("100:00:00", 360000),
    ],
)
def test_parse_gtfs_time_extended_hours(text, seconds):
    assert parse_gtfs_time(text) == seconds
    assert format_gtfs_time(seconds).endswith(f"{seconds % 3600 // 60:02d}:{seconds % 60:02d}")
    assert parse_gtfs_time(format_gtfs_time(seconds)) == seconds


@pytest.mark.parametrize("bad", ["", "7:5:00", "07:60:00", "07:00:60", "-1:00:00", "07:00", "aa:00:00"])
def test_parse_gtfs_time_rejects_invalid(bad):
    with pytest.raises(GtfsError):
        parse_gtfs_time(bad)


def test_parse_dates():
    assert parse_gtfs_date("20261102") == dt.date(2026, 11, 2)
    assert parse_iso_date("2026-11-02") == dt.date(2026, 11, 2)
    assert format_gtfs_date(dt.date(2026, 11, 2)) == "20261102"
    for bad in ("2026-11-02", "2026112", "20261302", "20260230", ""):
        with pytest.raises(GtfsError):
            parse_gtfs_date(bad)
    with pytest.raises(GtfsError):
        parse_iso_date("20261102")


def _cal(service_id="WKDY", days="1111100", start="20261001", end="20261012"):
    flags = list(days)
    return {
        "service_id": service_id,
        "monday": flags[0],
        "tuesday": flags[1],
        "wednesday": flags[2],
        "thursday": flags[3],
        "friday": flags[4],
        "saturday": flags[5],
        "sunday": flags[6],
        "start_date": start,
        "end_date": end,
    }


def test_service_dates_weekday_pattern_and_exceptions():
    cal = [_cal()]
    exceptions = [
        {"service_id": "WKDY", "date": "20261003", "exception_type": "1"},  # add Saturday
        {"service_id": "WKDY", "date": "20261005", "exception_type": "2"},  # remove Monday
        {"service_id": "ONLY_EXC", "date": "20261007", "exception_type": "1"},
    ]
    dates = build_service_dates(cal, exceptions)
    wkdy = sorted(dates["WKDY"])
    assert dt.date(2026, 10, 1) in wkdy  # Thursday
    assert dt.date(2026, 10, 2) in wkdy  # Friday
    assert dt.date(2026, 10, 3) in wkdy  # added Saturday
    assert dt.date(2026, 10, 5) not in wkdy  # removed Monday
    assert dt.date(2026, 10, 10) not in wkdy  # Saturday
    assert dates["ONLY_EXC"] == frozenset({dt.date(2026, 10, 7)})


def test_service_dates_exception_add_then_remove_last_wins():
    cal = [_cal(start="20261005", end="20261005")]
    exceptions = [
        {"service_id": "WKDY", "date": "20261005", "exception_type": "2"},
        {"service_id": "WKDY", "date": "20261005", "exception_type": "1"},
    ]
    assert build_service_dates(cal, exceptions)["WKDY"] == frozenset({dt.date(2026, 10, 5)})


def test_service_dates_reject_bad_inputs():
    with pytest.raises(GtfsError):
        build_service_dates([_cal(days="1211100")], [])
    with pytest.raises(GtfsError):
        build_service_dates([_cal(start="20261010", end="20261001")], [])
    with pytest.raises(GtfsError):
        build_service_dates([], [{"service_id": "X", "date": "20261001", "exception_type": "3"}])
    with pytest.raises(GtfsError):
        build_service_dates([_cal(start="20260101", end="20261231")], [], max_days=30)


def test_timezone_conversion_and_validation():
    # 2026-11-02 02:30 UTC is still Sunday 2026-11-01 in New York (EST, UTC-5).
    assert timestamp_to_local_date(1793586600, "America/New_York") == dt.date(2026, 11, 1)
    assert timestamp_to_local_date(1793586600, "UTC") == dt.date(2026, 11, 2)
    assert get_zoneinfo("UTC").key == "UTC"
    with pytest.raises(GtfsError):
        get_zoneinfo("Not/AZone")
