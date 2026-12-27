#!/usr/bin/env python3
"""Generate the deterministic TripSwap fixture corpus (>=30 silent-retarget fixtures + clean controls).

Run from the repository root:

    uv run python experiments/generate_fixtures.py
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Any

from tripswap.timeutil import format_gtfs_time, parse_gtfs_time

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "fixtures" / "corpus"

OLD_VERSION = "old-2026-10-20"
NEW_VERSION = "new-2026-11-01"
SHARED_VERSION = "2026-11-01"
CAL_START = "20261001"
CAL_END = "20261231"
MONDAY = "2026-11-02"
SUNDAY = "2026-11-01"
TUESDAY = "2026-11-03"
WEDNESDAY = "2026-11-04"

STOP_NAMES = {
    "S1": "Central",
    "S2": "Riverside",
    "S3": "Airport",
    "S4": "Museum",
    "S5": "Harbor",
    "S6": "University",
    "S7": "Stadium",
    "S8": "Library",
}


def ts(iso: str) -> int:
    return int(dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


TS_MONDAY = ts("2026-11-02T06:00:00Z")


def date_gtfs(iso: str) -> str:
    return dt.date.fromisoformat(iso).strftime("%Y%m%d")


def mk_trip(
    trip_id: str,
    *,
    start: str = "07:00:00",
    stops: tuple[str, ...] = ("S1", "S2", "S3"),
    route: str = "R1",
    service: str = "WKDY",
    direction: str = "0",
    step: int = 600,
    dwell: int = 0,
    sequences: list[int] | None = None,
    times: list[Any] | None = None,
    headsign: str | None = None,
) -> dict[str, Any]:
    if times is None:
        start_seconds = parse_gtfs_time(start)
        times = []
        for index in range(len(stops)):
            arrival = format_gtfs_time(start_seconds + index * step)
            departure = format_gtfs_time(start_seconds + index * step + dwell)
            times.append((arrival, departure))
    return {
        "trip_id": trip_id,
        "route_id": route,
        "service_id": service,
        "direction_id": direction,
        "trip_headsign": headsign if headsign is not None else STOP_NAMES.get(stops[-1], stops[-1]),
        "stops": list(stops),
        "times": times,
        "sequences": sequences,
    }


def make_tables(
    trips: list[dict[str, Any]],
    *,
    services: dict[str, str | None] | None = None,
    calendar_dates: list[tuple[str, str, int]] | None = None,
    extra_routes: list[str] | None = None,
    extra_stops: list[str] | None = None,
    frequencies: list[tuple[str, str, str, int, int]] | None = None,
    feed_version: str | None = OLD_VERSION,
    timezone: str = "UTC",
    start_date: str = CAL_START,
    end_date: str = CAL_END,
    drop_agency: bool = False,
) -> dict[str, Any]:
    if services is None:
        services = {"WKDY": "weekday", "WKEND": "weekend", "DAILY": "daily"}
    calendar: list[dict[str, str]] = []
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
            raise ValueError(f"unknown service kind {kind!r}")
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
    cal_dates = [
        {"service_id": sid, "date": date_gtfs(day), "exception_type": str(exc)}
        for sid, day, exc in (calendar_dates or [])
    ]
    used_routes: list[str] = []
    for spec in trips:
        if spec["route_id"] not in used_routes:
            used_routes.append(spec["route_id"])
    for route_id in extra_routes or []:
        if route_id not in used_routes:
            used_routes.append(route_id)
    route_rows = [
        {
            "route_id": route_id,
            "agency_id": "A1",
            "route_short_name": route_id.replace("R", ""),
            "route_long_name": f"Route {route_id}",
            "route_type": "3",
        }
        for route_id in used_routes
    ]
    used_stops: list[str] = []
    for spec in trips:
        for stop_id in spec["stops"]:
            if stop_id not in used_stops:
                used_stops.append(stop_id)
    for stop_id in extra_stops or []:
        if stop_id not in used_stops:
            used_stops.append(stop_id)
    stop_rows = []
    for index, stop_id in enumerate(used_stops):
        stop_rows.append(
            {
                "stop_id": stop_id,
                "stop_name": STOP_NAMES.get(stop_id, f"Stop {stop_id}"),
                "stop_lat": f"{42.30 + index * 0.01:.4f}",
                "stop_lon": f"{-71.10 + index * 0.01:.4f}",
                "location_type": "0",
                "parent_station": "",
            }
        )
    trip_rows: list[dict[str, str]] = []
    stop_time_rows: list[dict[str, str]] = []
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
        assert len(sequences) == len(spec["stops"]) == len(spec["times"])
        for stop_id, seq, time_spec in zip(spec["stops"], sequences, spec["times"], strict=True):
            if isinstance(time_spec, (tuple, list)):
                arrival, departure = time_spec[0], time_spec[1]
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
    freq_rows = [
        {
            "trip_id": trip_id,
            "start_time": start,
            "end_time": end,
            "headway_secs": str(headway),
            "exact_times": str(exact),
        }
        for trip_id, start, end, headway, exact in (frequencies or [])
    ]
    tables: dict[str, Any] = {
        "agency": []
        if drop_agency
        else [
            {
                "agency_id": "A1",
                "agency_name": "Tripswap Test Transit",
                "agency_url": "https://example.org",
                "agency_timezone": timezone,
            }
        ],
        "routes": route_rows,
        "trips": trip_rows,
        "stops": stop_rows,
        "stop_times": stop_time_rows,
        "calendar": calendar,
        "calendar_dates": cal_dates,
        "frequencies": freq_rows,
        "feed_info": [
            {
                "feed_publisher_name": "Tripswap Test Transit",
                "feed_publisher_url": "https://example.org",
                "feed_lang": "en",
                "feed_start_date": CAL_START,
                "feed_end_date": CAL_END,
                "feed_version": feed_version if feed_version is not None else "",
            }
        ],
    }
    return tables


# ----------------------------------------------------------------------------- realtime helpers
def rt_header(
    *,
    feed_version: str | None = OLD_VERSION,
    timestamp: int | None = TS_MONDAY,
) -> dict[str, Any]:
    header: dict[str, Any] = {"gtfs_realtime_version": "2.0", "incrementality": "FULL_DATASET"}
    if timestamp is not None:
        header["timestamp"] = timestamp
    if feed_version:
        header["feed_version"] = feed_version
    return header


def rt(
    entities: list[dict[str, Any]],
    *,
    feed_version: str | None = OLD_VERSION,
    timestamp: int | None = TS_MONDAY,
) -> dict[str, Any]:
    return {"header": rt_header(feed_version=feed_version, timestamp=timestamp), "entities": entities}


def trip_desc(
    trip_id: str,
    *,
    sr: str | None = None,
    route_id: str | None = None,
    direction_id: int | None = None,
    start_date: str | None = None,
    start_time: str | None = None,
) -> dict[str, Any]:
    trip: dict[str, Any] = {"trip_id": trip_id}
    if sr is not None:
        trip["schedule_relationship"] = sr
    if route_id is not None:
        trip["route_id"] = route_id
    if direction_id is not None:
        trip["direction_id"] = direction_id
    if start_date is not None:
        trip["start_date"] = date_gtfs(start_date)
    if start_time is not None:
        trip["start_time"] = start_time
    return trip


def tu_entity(
    trip_id: str,
    *,
    sr: str | None = None,
    route_id: str | None = None,
    direction_id: int | None = None,
    start_date: str | None = None,
    start_time: str | None = None,
    stop_updates: list[dict[str, Any]] | None = None,
    delay: int | None = None,
    entity_id: str = "e1",
) -> dict[str, Any]:
    tu: dict[str, Any] = {
        "trip": trip_desc(
            trip_id,
            sr=sr,
            route_id=route_id,
            direction_id=direction_id,
            start_date=start_date,
            start_time=start_time,
        )
    }
    if stop_updates is not None:
        tu["stop_time_updates"] = stop_updates
    if delay is not None:
        tu["delay"] = delay
    return {"id": entity_id, "trip_update": tu}


def delay_stu(*, stop_sequence: int | None = None, stop_id: str | None = None, delay: int = 300) -> dict[str, Any]:
    stu: dict[str, Any] = {"arrival_delay": delay, "departure_delay": delay}
    if stop_sequence is not None:
        stu["stop_sequence"] = stop_sequence
    if stop_id is not None:
        stu["stop_id"] = stop_id
    return stu


def skip_stu(*, stop_sequence: int | None = None, stop_id: str | None = None) -> dict[str, Any]:
    stu: dict[str, Any] = {"schedule_relationship": "SKIPPED"}
    if stop_sequence is not None:
        stu["stop_sequence"] = stop_sequence
    if stop_id is not None:
        stu["stop_id"] = stop_id
    return stu


def swapped_pair(
    *,
    old_version: str | None = OLD_VERSION,
    new_version: str | None = NEW_VERSION,
    extra_trips: bool = False,
    timezone: str = "UTC",
) -> tuple[dict[str, Any], dict[str, Any]]:
    old_trips = [mk_trip("t1", start="07:00:00"), mk_trip("t2", start="08:00:00")]
    new_trips = [mk_trip("t1", start="08:00:00"), mk_trip("t2", start="07:00:00")]
    if extra_trips:
        old_trips.append(mk_trip("t3", start="12:00:00"))
        new_trips.append(mk_trip("t3", start="12:00:00"))
    return (
        make_tables(old_trips, feed_version=old_version, timezone=timezone),
        make_tables(new_trips, feed_version=new_version, timezone=timezone),
    )


# ----------------------------------------------------------------------------- fixture registry
FIXTURES: list[dict[str, Any]] = []


def add_fixture(
    fixture_id: str,
    category: str,
    description: str,
    old: dict[str, Any],
    new: dict[str, Any],
    rt_spec: dict[str, Any],
    expected: dict[str, Any],
    *,
    service_date: str | None = None,
) -> None:
    FIXTURES.append(
        {
            "id": fixture_id,
            "category": category,
            "description": description,
            "service_date": service_date,
            "old": old,
            "new": new,
            "rt": rt_spec,
            "expected": expected,
        }
    )


def build_fixtures() -> None:
    # ---------------------------------------------------------------- swapped IDs
    old, new = swapped_pair()
    add_fixture(
        "swap_cancel_t1",
        "swapped_ids",
        "Gist scenario: old t1 07:00 and t2 08:00 swap IDs; CANCELED t1 is valid in both but cancels a different train.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "ambiguous_match": False,
         "feed_version_relation": "matches_old_only"},
        service_date=MONDAY,
    )
    add_fixture(
        "swap_cancel_t1_with_start_date",
        "swapped_ids",
        "Swapped IDs with TripDescriptor.start_date; both schedules serve the date, CANCELED t1 still points to 08:00 in new.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "ambiguous_match": False},
    )
    add_fixture(
        "swap_cancel_t1_full_descriptor_rejects",
        "swapped_ids",
        "Same swap, but RT includes route_id, direction_id, start_date and start_time=07:00:00 from old; new rejects E023.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", route_id="R1", direction_id=0, start_date=MONDAY, start_time="07:00:00")]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    add_fixture(
        "swap_delay_stop_sequence_t1",
        "swapped_ids",
        "Swapped IDs with a +300s delay update at stop_sequence 2; sequence 2 is 07:10 in old and 08:10 in new.",
        old,
        new,
        rt([tu_entity("t1", stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
        service_date=MONDAY,
    )
    add_fixture(
        "swap_skip_stop_by_id_t1",
        "swapped_ids",
        "Swapped IDs with a SKIPPED stop_id=S2 update; S2 exists in both trips but at 07:10 vs 08:10.",
        old,
        new,
        rt([tu_entity("t1", stop_updates=[skip_stu(stop_id="S2")])]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
        service_date=MONDAY,
    )
    add_fixture(
        "swap_alert_trip_t1",
        "swapped_ids",
        "Alert informed_entity referencing trip t1 in the swapped pair; the alert attaches to a different journey in new.",
        old,
        new,
        rt([{"id": "a1", "alert": {"informed_entities": [{"trip": {"trip_id": "t1"}}], "header_text": "Service alert", "description_text": "Planned works"}}],
           feed_version=None),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "feed_version_relation": "absent"},
        service_date=MONDAY,
    )
    add_fixture(
        "swap_vehicle_trip_t1",
        "swapped_ids",
        "VehiclePosition with trip t1, stop_id S2 and current_stop_sequence 2; applies to 07:10 in old and 08:10 in new.",
        old,
        new,
        rt([{"id": "v1", "vehicle": {"trip": {"trip_id": "t1"}, "stop_id": "S2", "current_stop_sequence": 2, "timestamp": TS_MONDAY}}],
           feed_version=NEW_VERSION),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "feed_version_relation": "matches_new_only"},
        service_date=MONDAY,
    )

    # ---------------------------------------------------------------- reused IDs / direction / route
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"), route="R1"),
                       mk_trip("t2", start="08:00:00", stops=("S1", "S2", "S3"), route="R1")])
    new = make_tables([mk_trip("t1", start="17:00:00", stops=("S4", "S5"), route="R2"),
                       mk_trip("t2", start="08:00:00", stops=("S1", "S2", "S3"), route="R1")])
    add_fixture(
        "reused_id_different_route_no_route_hint",
        "reused_ids",
        "t1 was route R1 at 07:00 and is reused for route R2 at 17:00; RT without route_id is valid in both.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED")], feed_version=None),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "feed_version_relation": "absent"},
        service_date=MONDAY,
    )
    add_fixture(
        "reused_id_old_route_hint",
        "reused_ids",
        "Same reuse, RT carries route_id=R1 from old; new rejects with E035 trip/route mismatch.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", route_id="R1")]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
        service_date=MONDAY,
    )
    add_fixture(
        "reused_id_new_route_hint",
        "reused_ids",
        "Same reuse, RT carries route_id=R2 from new; old rejects with E035 -> valid in new only.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", route_id="R2")]),
        {"message_status": "VALID_NEW_ONLY", "entity_statuses": ["VALID_NEW_ONLY"], "valid_old": False, "valid_new": True},
        service_date=MONDAY,
    )
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"), direction="0")])
    new = make_tables([mk_trip("t1", start="07:00:00", stops=("S3", "S2", "S1"), direction="1")])
    add_fixture(
        "direction_change_journey_reversed",
        "reused_ids",
        "Trip t1 changes direction and reverses its stop order while keeping clock times; CANCELED without direction_id silently retargets.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
        service_date=MONDAY,
    )
    add_fixture(
        "direction_change_with_direction_hint",
        "reused_ids",
        "Same reversal, RT carries old direction_id=0; new rejects with E024 direction mismatch.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", direction_id=0)]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
        service_date=MONDAY,
    )
    old = make_tables([mk_trip("t1", start="07:00:00", headsign="Old headsign"), mk_trip("t2", start="08:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00", headsign="Old headsign"), mk_trip("t2", start="08:00:00", headsign="New headsign")])
    add_fixture(
        "headsign_only_change_is_equivalent",
        "clean_controls",
        "Unchanged journey for t2 with only trip_headsign metadata edited (headsign is not part of the journey signature) remains EQUIVALENT.",
        old,
        new,
        rt([tu_entity("t2", sr="CANCELED")]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"]},
        service_date=MONDAY,
    )

    # ---------------------------------------------------------------- service-day exceptions
    old, new = swapped_pair()
    for tables in (old, new):
        tables["calendar_dates"].append({"service_id": "WKDY", "date": date_gtfs(SUNDAY), "exception_type": "1"})
    add_fixture(
        "exception_added_swap_on_special_date",
        "service_day_exceptions",
        "WKDY service gets a calendar_dates exception adding Sunday 2026-11-01; both schedules active only via the exception, t1 swapped.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=SUNDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    old = make_tables([mk_trip("t1", start="07:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00")], calendar_dates=[("WKDY", SUNDAY, 1)])
    add_fixture(
        "exception_sunday_added_only_new",
        "service_day_exceptions",
        "Only new adds Sunday 2026-11-01 to WKDY via calendar_dates; the CANCELED update with that start_date is invalid in old.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=SUNDAY)]),
        {"message_status": "VALID_NEW_ONLY", "entity_statuses": ["VALID_NEW_ONLY"], "valid_old": False, "valid_new": True},
    )
    old = make_tables([mk_trip("t1", start="07:00:00")], calendar_dates=[("WKDY", TUESDAY, 2)])
    new = make_tables([mk_trip("t1", start="08:00:00")])
    add_fixture(
        "exception_removed_only_old",
        "service_day_exceptions",
        "Old removes Tuesday 2026-11-03 from WKDY via exception_type=2; CANCELED t1 with start_date 2026-11-03 is invalid in old, valid in new.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=TUESDAY)]),
        {"message_status": "VALID_NEW_ONLY", "entity_statuses": ["VALID_NEW_ONLY"], "valid_old": False, "valid_new": True},
    )
    add_fixture(
        "exception_removed_date_other_day_silent",
        "service_day_exceptions",
        "Same pair evaluated on Wednesday 2026-11-04 (active in both): CANCELED t1 is valid in both and silently retargets 07:00 -> 08:00.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=WEDNESDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    old = make_tables([mk_trip("t1", start="24:10:00", service="WKEND")])
    new = make_tables([mk_trip("t1", start="24:40:00", service="WKEND")])
    add_fixture(
        "late_night_weekend_after_midnight",
        "service_day_exceptions",
        "Sunday 2026-11-01 WKEND trips departing 24:10 vs 24:40 (after-midnight times on the Sunday service day); CANCELED t1 silently retargets.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=SUNDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )

    # ---------------------------------------------------------------- extended hours >24:00:00
    old = make_tables([mk_trip("t1", start="23:50:00", stops=("S1", "S2")),
                       mk_trip("t2", start="24:10:00", stops=("S1", "S2"))])
    new = make_tables([mk_trip("t1", start="24:10:00", stops=("S1", "S2")),
                       mk_trip("t2", start="23:50:00", stops=("S1", "S2"))])
    add_fixture(
        "after_midnight_swap_cancel",
        "extended_hours",
        "23:50 and 24:10 trips swap IDs; numeric parsing treats 24:10 as 87000s, so CANCELED t1 retargets by +1200s.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "after_midnight_swap_delay",
        "extended_hours",
        "Same after-midnight swap with a +300s delay at stop_sequence 2.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "after_midnight_start_time_matches_old_only",
        "extended_hours",
        "Same after-midnight swap with TripDescriptor.start_time=23:50:00; valid in old, new first arrival 24:10 -> E023.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY, start_time="23:50:00")]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    add_fixture(
        "after_midnight_skip_stop_by_id",
        "extended_hours",
        "Same after-midnight swap with SKIPPED stop_id=S2; both valid, scheduled stop times 24:00 vs 24:20 differ.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[skip_stu(stop_id="S2")])]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    old = make_tables([mk_trip("t1", start="25:00:00", stops=("S1", "S2"))])
    new = make_tables([mk_trip("t1", start="01:00:00", stops=("S1", "S2"))])
    add_fixture(
        "clock_time_reused_after_midnight",
        "extended_hours",
        "Old trip departs 25:00:00 (90000s) and new trip with same ID departs 01:00:00 (3600s): same clock display, different service-day anchor.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )

    # ---------------------------------------------------------------- stop sequence changes
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"),
                               times=["07:00:00", "07:10:00", "07:20:00"])])
    new = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S4", "S2", "S3"),
                               times=["07:00:00", "07:05:00", "07:10:00", "07:20:00"])])
    add_fixture(
        "stop_inserted_cancel",
        "stop_sequence_changes",
        "New inserts stop S4 after S1 (sequences shift); CANCELED t1 valid in both but journey stop list differs.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "stop_inserted_stu_sequence_maps_different_stop",
        "stop_sequence_changes",
        "Same insertion; RT delay at stop_sequence 2 (no stop_id) targets S2@07:10 in old and S4@07:05 in new.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "stop_inserted_stu_stop_and_sequence_mismatch",
        "stop_sequence_changes",
        "Same insertion; RT supplies stop_sequence=2 AND stop_id=S2: valid in old, new rejects E045 because seq 2 is S4.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=2, stop_id="S2", delay=300)])]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"),
                               times=["07:00:00", "07:10:00", "07:20:00"])])
    new = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S3"),
                               times=["07:00:00", "07:20:00"])])
    add_fixture(
        "stop_removed_cancel_still_silent",
        "stop_sequence_changes",
        "New removes stop S2; CANCELED t1 without stop references is valid in both and silently refers to the shorter journey.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "stop_removed_stu_by_stop_id",
        "stop_sequence_changes",
        "Same removal; RT skips stop_id=S2 for t1: valid in old, new rejects E045 (S2 not served by t1).",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[skip_stu(stop_id="S2")])]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"), sequences=[1, 2, 3],
                               times=["07:00:00", "07:10:00", "07:20:00"])])
    new = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"),
                               sequences=[1, 3, 5], times=["07:00:00", "07:10:00", "07:20:00"])])
    add_fixture(
        "sequence_renumbered_cancel",
        "stop_sequence_changes",
        "Same stops and times, but stop_sequence numbers change from 1,2,3 to 1,3,5; semantic signature includes sequence keys.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "sequence_renumbered_stu_unknown_in_new",
        "stop_sequence_changes",
        "Same renumbering; RT delay at stop_sequence 2 is valid in old and E051 unknown in new.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2", "S3"),
                               times=["07:00:00", "07:10:00", "07:20:00"])])
    new = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S3", "S2"),
                               times=["07:00:00", "07:10:00", "07:20:00"])])
    add_fixture(
        "stop_reordered_cancel",
        "stop_sequence_changes",
        "Stops S2 and S3 swap order; CANCELED t1 is valid in both and silently refers to a different stop order.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "stop_reordered_stu_sequence",
        "stop_sequence_changes",
        "Same reorder; RT delay at stop_sequence 2 targets S2@07:10 in old and S3@07:10 in new.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )

    # ---------------------------------------------------------------- ambiguous matches
    old = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t2", start="08:00:00")])
    new = make_tables([mk_trip("t1", start="08:00:00"), mk_trip("t2", start="07:00:00"), mk_trip("t9", start="07:00:00")])
    add_fixture(
        "ambiguous_duplicate_new_trip_cancel",
        "ambiguous_matches",
        "Old t1's 07:00 journey matches both new t2 and new t9; CANCELED t1 still silently retargets to new t1 (08:00), and the match is ambiguous.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "ambiguous_match": True},
    )
    old = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t9", start="07:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t9", start="07:00:00")])
    add_fixture(
        "ambiguous_duplicate_same_semantics_control",
        "clean_controls",
        "Two identical trips (t1, t9) exist in both schedules with unchanged times; CANCELED t1 is EQUIVALENT but flagged ambiguous_match.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"], "ambiguous_match": True},
    )
    old = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t9", start="07:00:00")])
    new = make_tables([mk_trip("t1", start="08:00:00"), mk_trip("t9", start="07:00:00")])
    add_fixture(
        "ambiguous_old_duplicate_referenced",
        "ambiguous_matches",
        "Old t1 and t9 are identical at 07:00; new keeps t9 at 07:00 but reuses t1 at 08:00. CANCELED t1 silently retargets with ambiguous_match.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "ambiguous_match": True},
    )
    old = make_tables([mk_trip("t1", start="07:00:00")])
    new = make_tables([mk_trip("t5", start="07:00:00", service="DAILY")])
    add_fixture(
        "renamed_id_with_different_calendar_not_silent",
        "clean_controls",
        "Old t1 (WKDY) is gone; new t5 has the same layout on DAILY. RT for t1 is invalid in new (E003) -> VALID_OLD_ONLY, not a silent retarget.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )

    # ---------------------------------------------------------------- frequencies
    freq_stops = mk_trip("f1", start="00:00:00", stops=("S1", "S2", "S3"),
                         times=["00:00:00", "00:10:00", "00:20:00"])
    old = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 1)])
    new = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 900, 1)])
    add_fixture(
        "frequency_headway_change_cancel",
        "frequencies",
        "Frequency trip f1 changes headway 600s -> 900s; CANCELED with start_time 06:30:00 (aligned in both) is valid in both and retargets.",
        old,
        new,
        rt([tu_entity("f1", sr="CANCELED", start_date=MONDAY, start_time="06:30:00")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    add_fixture(
        "frequency_exact_times_alignment_old_only",
        "frequencies",
        "Same headway change; start_time 06:10:00 is aligned to old headway 600s but not new 900s -> E019 in new.",
        old,
        new,
        rt([tu_entity("f1", sr="CANCELED", start_date=MONDAY, start_time="06:10:00")]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    old = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 1)])
    new = make_tables([freq_stops], frequencies=[("f1", "07:00:00", "10:00:00", 600, 1)])
    add_fixture(
        "frequency_window_change_stale_start_time",
        "frequencies",
        "Frequency window moves 06:00-09:00 -> 07:00-10:00; start_time 06:30:00 is valid in old only (outside new window).",
        old,
        new,
        rt([tu_entity("f1", sr="CANCELED", start_date=MONDAY, start_time="06:30:00")]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    add_fixture(
        "frequency_window_change_overlap_silent",
        "frequencies",
        "Same window move; start_time 07:30:00 lies in both windows and is aligned in both -> SILENT_RETARGET.",
        old,
        new,
        rt([tu_entity("f1", sr="CANCELED", start_date=MONDAY, start_time="07:30:00")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    old = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 0)])
    new = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 900, 0)])
    add_fixture(
        "frequency_inexact_cancel_silent",
        "frequencies",
        "exact_times=0 frequency trip changes headway 600s -> 900s; start_time 06:07:00 is valid in both windows and silently retargets.",
        old,
        new,
        rt([tu_entity("f1", sr="CANCELED", start_date=MONDAY, start_time="06:07:00")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    old = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 0)])
    new = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 0)])
    add_fixture(
        "frequency_explicit_scheduled_relationship_invalid",
        "clean_controls",
        "exact_times=0 frequency trip with explicitly populated schedule_relationship=SCHEDULED triggers E013 in both schedules.",
        old,
        new,
        rt([tu_entity("f1", sr="SCHEDULED", start_date=MONDAY, start_time="06:07:00",
                      stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "INVALID_BOTH", "entity_statuses": ["INVALID_BOTH"], "valid_old": False, "valid_new": False},
    )
    old = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 1)])
    new = make_tables([freq_stops], frequencies=[("f1", "06:00:00", "09:00:00", 600, 1)])
    add_fixture(
        "frequency_unchanged_control",
        "clean_controls",
        "Unchanged exact_times=1 frequency trip with aligned start_time 06:30:00 -> EQUIVALENT.",
        old,
        new,
        rt([tu_entity("f1", sr="CANCELED", start_date=MONDAY, start_time="06:30:00")]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"]},
    )

    # ---------------------------------------------------------------- stop_time_update and other controls
    old = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t2", start="08:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t2", start="08:00:00")])
    add_fixture(
        "delay_equivalent_control",
        "clean_controls",
        "Identical schedules, SCHEDULED TripUpdate with +300s delay at stop_sequence 2 -> EQUIVALENT.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=2, delay=300)])]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"]},
        service_date=MONDAY,
    )
    add_fixture(
        "skip_equivalent_control",
        "clean_controls",
        "Identical schedules, SKIPPED stop_sequence 2 -> EQUIVALENT.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[skip_stu(stop_sequence=2)])]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"]},
    )
    add_fixture(
        "delay_unknown_sequence_invalid_both",
        "clean_controls",
        "Identical schedules, delay at stop_sequence 9 which does not exist in the 3-stop trip -> E051 invalid in both.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY, stop_updates=[delay_stu(stop_sequence=9, delay=300)])]),
        {"message_status": "INVALID_BOTH", "entity_statuses": ["INVALID_BOTH"], "valid_old": False, "valid_new": False},
    )
    add_fixture(
        "scheduled_update_without_stop_updates_invalid",
        "clean_controls",
        "SCHEDULED TripUpdate with no stop_time_updates violates E041 in both schedules.",
        old,
        new,
        rt([tu_entity("t1", start_date=MONDAY)]),
        {"message_status": "INVALID_BOTH", "entity_statuses": ["INVALID_BOTH"], "valid_old": False, "valid_new": False},
    )
    old = make_tables([mk_trip("t1", start="07:00:00")], extra_routes=["R2"])
    new = make_tables([mk_trip("t1", start="07:00:00")])
    add_fixture(
        "alert_route_only_old_only",
        "clean_controls",
        "Alert informed_entity with route_id=R2 only: R2 exists in old but not new -> VALID_OLD_ONLY.",
        old,
        new,
        rt([{"id": "a1", "alert": {"informed_entities": [{"route_id": "R2"}], "header_text": "R2 alert", "description_text": "Detour"}}],
           feed_version=None),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
        service_date=MONDAY,
    )
    old = make_tables([mk_trip("t1", start="07:00:00")], extra_routes=["R2"])
    new = make_tables([mk_trip("t1", start="07:00:00")], extra_routes=["R2"])
    add_fixture(
        "alert_route_only_equivalent_control",
        "clean_controls",
        "Alert informed_entity with route_id=R2 only, present in both schedules -> EQUIVALENT.",
        old,
        new,
        rt([{"id": "a1", "alert": {"informed_entities": [{"route_id": "R2"}], "header_text": "R2 alert", "description_text": "Detour"}}],
           feed_version=None),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"]},
        service_date=MONDAY,
    )

    # ---------------------------------------------------------------- ID lifecycle / free trips
    old = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t2", start="08:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00")])
    add_fixture(
        "trip_removed_in_new",
        "clean_controls",
        "t2 exists in old only; CANCELED t2 is valid in old and E003 in new -> VALID_OLD_ONLY.",
        old,
        new,
        rt([tu_entity("t2", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    old = make_tables([mk_trip("t1", start="07:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00"), mk_trip("t3", start="09:00:00")])
    add_fixture(
        "trip_added_in_new",
        "clean_controls",
        "t3 exists in new only; CANCELED t3 is valid in new and E003 in old -> VALID_NEW_ONLY.",
        old,
        new,
        rt([tu_entity("t3", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "VALID_NEW_ONLY", "entity_statuses": ["VALID_NEW_ONLY"], "valid_old": False, "valid_new": True},
    )
    old = make_tables([mk_trip("t1", start="07:00:00", stops=("S1", "S2"), times=["07:00:00", "07:10:00"])])
    new = make_tables([mk_trip("t1_renamed", start="07:00:00", stops=("S1", "S2"), times=["07:00:00", "07:10:00"])])
    add_fixture(
        "renamed_trip_id_old_only",
        "clean_controls",
        "Semantically identical journey moved to trip_id t1_renamed; RT referencing old t1 is E003 in new (ID migration is not silent).",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "VALID_OLD_ONLY", "entity_statuses": ["VALID_OLD_ONLY"], "valid_old": True, "valid_new": False},
    )
    old, new = swapped_pair()
    add_fixture(
        "unknown_trip_invalid_both",
        "clean_controls",
        "CANCELED for unknown trip_id tx -> E003 in both schedules.",
        old,
        new,
        rt([tu_entity("tx", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "INVALID_BOTH", "entity_statuses": ["INVALID_BOTH"], "valid_old": False, "valid_new": False},
    )
    old, new = swapped_pair()
    add_fixture(
        "added_trip_unknown_equivalent_control",
        "clean_controls",
        "ADDED trip extra-1 on existing route R1 with explicit stop times is valid and identical in both schedules.",
        old,
        new,
        rt([tu_entity("extra-1", sr="ADDED", route_id="R1", start_date=MONDAY, start_time="10:00:00",
                      stop_updates=[
                          {"stop_sequence": 1, "stop_id": "S1", "arrival_time": 1793599200, "departure_time": 1793599200},
                          {"stop_sequence": 2, "stop_id": "S2", "arrival_time": 1793599800, "departure_time": 1793599800},
                      ])]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"]},
    )
    old, new = swapped_pair()
    add_fixture(
        "added_trip_existing_id_invalid_both",
        "clean_controls",
        "ADDED trip reuses static trip_id t1 that exists in both schedules -> E016 invalid in both.",
        old,
        new,
        rt([tu_entity("t1", sr="ADDED", route_id="R1", start_date=MONDAY, start_time="10:00:00",
                      stop_updates=[
                          {"stop_sequence": 1, "stop_id": "S1", "arrival_time": 1793599200, "departure_time": 1793599200},
                      ])]),
        {"message_status": "INVALID_BOTH", "entity_statuses": ["INVALID_BOTH"], "valid_old": False, "valid_new": False},
    )
    old = make_tables([mk_trip("t1", start="07:00:00")])
    new = make_tables([mk_trip("t1", start="07:00:00")], extra_routes=["R2"])
    add_fixture(
        "added_trip_route_only_in_new",
        "clean_controls",
        "ADDED trip extra-2 on route R2: R2 exists only in new, so old rejects E004 and new accepts -> VALID_NEW_ONLY.",
        old,
        new,
        rt([tu_entity("extra-2", sr="ADDED", route_id="R2", start_date=MONDAY, start_time="10:00:00",
                      stop_updates=[
                          {"stop_sequence": 1, "stop_id": "S1", "arrival_time": 1793599200, "departure_time": 1793599200},
                      ])]),
        {"message_status": "VALID_NEW_ONLY", "entity_statuses": ["VALID_NEW_ONLY"], "valid_old": False, "valid_new": True},
    )

    # ---------------------------------------------------------------- calendar-only, feed_version, timezone
    old = make_tables([mk_trip("t1", start="07:00:00", service="WKDY")], services={"WKDY": "weekday"})
    new = make_tables([mk_trip("t1", start="07:00:00", service="DAILY")], services={"DAILY": "daily"})
    add_fixture(
        "calendar_only_extra_dates_equivalent_on_date",
        "clean_controls",
        "Same journey on WKDY vs DAILY evaluated on Monday 2026-11-02: EQUIVALENT with calendar_mismatch flag.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)]),
        {"message_status": "EQUIVALENT", "entity_statuses": ["EQUIVALENT"], "calendar_mismatch": True},
    )
    add_fixture(
        "calendar_only_no_date_retargets",
        "service_day_exceptions",
        "Same calendar-only change with no start_date, no header timestamp and no --service-date: active-date sets differ, so effect differs (SILENT_RETARGET).",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED")], timestamp=None),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )
    old, new = swapped_pair(old_version=SHARED_VERSION, new_version=SHARED_VERSION)
    add_fixture(
        "feed_version_shared_between_schedules",
        "feed_version",
        "Both schedules carry the same feed_version 2026-11-01; RT header matches both (matches_both), yet CANCELED t1 silently retargets.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)], feed_version=SHARED_VERSION),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "feed_version_relation": "matches_both"},
    )
    old, new = swapped_pair()
    add_fixture(
        "header_feed_version_absent",
        "feed_version",
        "Swapped schedules carry distinct feed_version values but RT header omits feed_version -> relation absent; retarget still detected.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)], feed_version=None),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "feed_version_relation": "absent"},
    )
    old, new = swapped_pair(old_version=OLD_VERSION, new_version=NEW_VERSION)
    add_fixture(
        "header_feed_version_mismatch",
        "feed_version",
        "RT header carries a feed_version matching neither static schedule -> matches_neither; retarget still detected.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY)], feed_version="some-other-version"),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"], "feed_version_relation": "matches_neither"},
    )
    old = make_tables([mk_trip("t1", start="07:00:00", service="WKEND")],
                      services={"WKEND": "weekend"}, timezone="America/New_York", feed_version=OLD_VERSION)
    new = make_tables([mk_trip("t1", start="08:00:00", service="WKEND")],
                      services={"WKEND": "weekend"}, timezone="America/New_York", feed_version=NEW_VERSION)
    add_fixture(
        "timezone_header_timestamp_sunday",
        "service_day_exceptions",
        "Header timestamp 2026-11-02T02:30:00Z is Sunday 2026-11-01 21:30 in America/New_York; WKEND trips are active, so CANCELED t1 silently retargets.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED")], timestamp=ts("2026-11-02T02:30:00Z"), feed_version=OLD_VERSION),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
    )

    # ---------------------------------------------------------------- multi-entity / empty
    old, new = swapped_pair(extra_trips=True)
    add_fixture(
        "multi_entity_mixed_silent_and_equivalent",
        "multi_entity",
        "Message contains CANCELED t1 (silent retarget in swapped pair) and CANCELED t3 (identical journey); message status is SILENT_RETARGET.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED", start_date=MONDAY, entity_id="e1"),
            tu_entity("t3", sr="CANCELED", start_date=MONDAY, entity_id="e2")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET", "EQUIVALENT"]},
    )
    old, new = swapped_pair()
    add_fixture(
        "empty_feed_control",
        "clean_controls",
        "Structurally valid FeedMessage with zero entities -> EMPTY.",
        old,
        new,
        rt([]),
        {"message_status": "EMPTY", "entity_statuses": []},
    )

    # ---------------------------------------------------------------- bloated fixture for minimization demo
    old, new = swapped_pair()
    old = bloat_tables(old)
    new = bloat_tables(new)
    add_fixture(
        "swap_cancel_t1_bloated",
        "minimization",
        "Swapped pair padded with 26 unrelated trips, 3 routes, 8 stops, extra services and frequencies; minimization removes all noise.",
        old,
        new,
        rt([tu_entity("t1", sr="CANCELED")]),
        {"message_status": "SILENT_RETARGET", "entity_statuses": ["SILENT_RETARGET"]},
        service_date=MONDAY,
    )


def bloat_tables(base: dict[str, Any]) -> dict[str, Any]:
    tables = copy.deepcopy(base)
    tables["routes"].extend(
        {
            "route_id": route_id,
            "agency_id": "A1",
            "route_short_name": route_id,
            "route_long_name": f"Blvd route {route_id}",
            "route_type": "3",
        }
        for route_id in ("RX1", "RX2", "RX3")
    )
    tables["stops"].extend(
        {
            "stop_id": f"X{i}",
            "stop_name": f"Boulevard {i}",
            "stop_lat": f"{42.40 + i * 0.005:.4f}",
            "stop_lon": f"{-71.20 + i * 0.005:.4f}",
            "location_type": "0",
            "parent_station": "",
        }
        for i in range(1, 9)
    )
    tables["calendar"].extend(
        [
            {
                "service_id": "BLOAT_DAILY",
                "monday": "1", "tuesday": "1", "wednesday": "1", "thursday": "1", "friday": "1", "saturday": "1", "sunday": "1",
                "start_date": "20260101", "end_date": "20261231",
            },
            {
                "service_id": "BLOAT_WKEND",
                "monday": "0", "tuesday": "0", "wednesday": "0", "thursday": "0", "friday": "0", "saturday": "1", "sunday": "1",
                "start_date": "20260101", "end_date": "20261231",
            },
        ]
    )
    tables["calendar_dates"].extend(
        [
            {"service_id": "BLOAT_DAILY", "date": "20261111", "exception_type": "2"},
            {"service_id": "BLOAT_WKEND", "date": "20261102", "exception_type": "1"},
        ]
    )
    start = parse_gtfs_time("05:00:00")
    for index in range(24):
        trip_id = f"x{index:02d}"
        route_id = ("RX1", "RX2", "R1")[index % 3]
        service_id = ("BLOAT_DAILY", "BLOAT_WKEND", "WKDY")[index % 3]
        dep = format_gtfs_time(start + index * 1200)
        dep2 = format_gtfs_time(start + index * 1200 + 600)
        dep3 = format_gtfs_time(start + index * 1200 + 1200)
        tables["trips"].append(
            {
                "route_id": route_id,
                "service_id": service_id,
                "trip_id": trip_id,
                "trip_headsign": "Boulevard",
                "direction_id": str(index % 2),
            }
        )
        for seq, (stop_id, when) in enumerate(
            [("S1", dep), (f"X{(index % 8) + 1}", dep2), (f"X{((index + 3) % 8) + 1}", dep3)], start=1
        ):
            tables["stop_times"].append(
                {
                    "trip_id": trip_id,
                    "arrival_time": when,
                    "departure_time": when,
                    "stop_id": stop_id,
                    "stop_sequence": str(seq),
                }
            )
    tables["trips"].append(
        {"route_id": "RX3", "service_id": "BLOAT_DAILY", "trip_id": "xf", "trip_headsign": "Frequency", "direction_id": "0"}
    )
    for seq, (stop_id, when) in enumerate([("X1", "00:00:00"), ("X2", "00:10:00"), ("X3", "00:20:00")], start=1):
        tables["stop_times"].append(
            {"trip_id": "xf", "arrival_time": when, "departure_time": when, "stop_id": stop_id, "stop_sequence": str(seq)}
        )
    tables["frequencies"].extend(
        [
            {"trip_id": "xf", "start_time": "06:00:00", "end_time": "10:00:00", "headway_secs": "900", "exact_times": "1"},
            {"trip_id": "xf", "start_time": "15:00:00", "end_time": "18:00:00", "headway_secs": "600", "exact_times": "1"},
        ]
    )
    return tables


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="fixture output directory")
    args = parser.parse_args()
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    FIXTURES.clear()
    build_fixtures()
    manifest_items = []
    for fixture in sorted(FIXTURES, key=lambda f: f["id"]):
        path = out / f"{fixture['id']}.json"
        path.write_text(json.dumps(fixture, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        manifest_items.append(
            {
                "id": fixture["id"],
                "category": fixture["category"],
                "description": fixture["description"],
                "service_date": fixture["service_date"],
                "file": f"corpus/{fixture['id']}.json",
                "expected": fixture["expected"],
            }
        )
    manifest = {
        "schema_version": 1,
        "generator": "experiments/generate_fixtures.py",
        "count": len(manifest_items),
        "categories": sorted({item["category"] for item in manifest_items}),
        "fixtures": manifest_items,
    }
    manifest_path = out.parent / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(manifest_items)} fixtures to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
