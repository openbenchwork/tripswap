from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tripswap.gtfs import Schedule, gtfs_zip_bytes
from tripswap.timeutil import format_gtfs_time, parse_gtfs_time

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_DIR = REPO_ROOT / "fixtures" / "corpus"


def make_tables(
    trips: list[dict[str, Any]],
    *,
    services: dict[str, str | None] | None = None,
    calendar_dates: list[tuple[str, str, int]] | None = None,
    frequencies: list[tuple[str, str, str, int, int]] | None = None,
    extra_routes: list[str] | None = None,
    extra_stops: list[str] | None = None,
    feed_version: str | None = "old-1",
    timezone: str = "UTC",
    start_date: str = "20261001",
    end_date: str = "20261231",
) -> dict[str, Any]:
    if services is None:
        services = {"WKDY": "weekday", "WKEND": "weekend", "DAILY": "daily"}
    calendar = []
    for service_id, kind in services.items():
        if kind is None:
            continue
        if kind == "weekday":
            flags = [1, 1, 1, 1, 1, 0, 0]
        elif kind == "weekend":
            flags = [0, 0, 0, 0, 0, 1, 1]
        elif kind == "daily":
            flags = [1, 1, 1, 1, 1, 1, 1]
        else:
            raise ValueError(kind)
        calendar.append(
            {
                "service_id": service_id,
                "monday": str(flags[0]),
                "tuesday": str(flags[1]),
                "wednesday": str(flags[2]),
                "thursday": str(flags[3]),
                "friday": str(flags[4]),
                "saturday": str(flags[5]),
                "sunday": str(flags[6]),
                "start_date": start_date,
                "end_date": end_date,
            }
        )
    used_routes: list[str] = []
    for spec in trips:
        if spec["route_id"] not in used_routes:
            used_routes.append(spec["route_id"])
    for route_id in extra_routes or []:
        if route_id not in used_routes:
            used_routes.append(route_id)
    used_stops: list[str] = []
    for spec in trips:
        for stop_id in spec["stops"]:
            if stop_id not in used_stops:
                used_stops.append(stop_id)
    for stop_id in extra_stops or []:
        if stop_id not in used_stops:
            used_stops.append(stop_id)
    trip_rows = []
    stop_time_rows = []
    for spec in trips:
        trip_rows.append(
            {
                "route_id": spec["route_id"],
                "service_id": spec["service_id"],
                "trip_id": spec["trip_id"],
                "trip_headsign": spec.get("trip_headsign", ""),
                "direction_id": spec.get("direction_id", "0"),
            }
        )
        sequences = spec.get("sequences") or list(range(1, len(spec["stops"]) + 1))
        for stop_id, seq, time_spec in zip(spec["stops"], sequences, spec["times"], strict=True):
            if isinstance(time_spec, (tuple, list)):
                arrival, departure = time_spec
            else:
                arrival = departure = time_spec
            stop_time_rows.append(
                {
                    "trip_id": spec["trip_id"],
                    "arrival_time": arrival,
                    "departure_time": departure,
                    "stop_id": stop_id,
                    "stop_sequence": str(seq),
                }
            )
    return {
        "agency": [
            {
                "agency_id": "A1",
                "agency_name": "Test Transit",
                "agency_url": "https://example.org",
                "agency_timezone": timezone,
            }
        ],
        "routes": [
            {"route_id": rid, "agency_id": "A1", "route_short_name": rid, "route_long_name": f"Route {rid}", "route_type": "3"}
            for rid in used_routes
        ],
        "trips": trip_rows,
        "stops": [
            {"stop_id": sid, "stop_name": f"Stop {sid}", "stop_lat": "42.0", "stop_lon": "-71.0", "location_type": "0", "parent_station": ""}
            for sid in used_stops
        ],
        "stop_times": stop_time_rows,
        "calendar": calendar,
        "calendar_dates": [
            {"service_id": sid, "date": date, "exception_type": str(exc)} for sid, date, exc in (calendar_dates or [])
        ],
        "frequencies": [
            {"trip_id": tid, "start_time": start, "end_time": end, "headway_secs": str(headway), "exact_times": str(exact)}
            for tid, start, end, headway, exact in (frequencies or [])
        ],
        "feed_info": [
            {
                "feed_publisher_name": "Test Transit",
                "feed_publisher_url": "https://example.org",
                "feed_lang": "en",
                "feed_start_date": start_date,
                "feed_end_date": end_date,
                "feed_version": feed_version or "",
            }
        ],
    }


def trip(
    trip_id: str,
    start: str = "07:00:00",
    *,
    stops: tuple[str, ...] = ("S1", "S2", "S3"),
    route: str = "R1",
    service: str = "WKDY",
    direction: str = "0",
    step: int = 600,
    sequences: list[int] | None = None,
    times: list[Any] | None = None,
) -> dict[str, Any]:
    if times is None:
        start_seconds = parse_gtfs_time(start)
        times = [
            (lambda text: (text, text))(format_gtfs_time(start_seconds + i * step)) for i in range(len(stops))
        ]
    return {
        "trip_id": trip_id,
        "route_id": route,
        "service_id": service,
        "direction_id": direction,
        "stops": list(stops),
        "times": times,
        "sequences": sequences,
    }


@pytest.fixture(scope="session")
def corpus_dir() -> Path:
    return CORPUS_DIR


@pytest.fixture(scope="session")
def corpus(corpus_dir: Path):
    from tripswap.corpus import load_corpus

    return load_corpus(corpus_dir)


@pytest.fixture()
def swapped_schedules():
    old_tables = make_tables([trip("t1", "07:00:00"), trip("t2", "08:00:00")], feed_version="old-1")
    new_tables = make_tables([trip("t1", "08:00:00"), trip("t2", "07:00:00")], feed_version="new-2")
    with Schedule.from_tables(old_tables, label="old", digest="a" * 64) as old:
        with Schedule.from_tables(new_tables, label="new", digest="b" * 64) as new:
            yield old, new


def zip_bytes(tables: dict[str, Any]) -> bytes:
    from tripswap.gtfs import GtfsTables

    return gtfs_zip_bytes(GtfsTables.from_dict(tables))
