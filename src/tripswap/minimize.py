"""Greedy schedule-pair and realtime-message repro minimization.

The minimizer removes trips, stop_times, routes, stops, services and frequency
rows from an old/new GTFS pair (and compacts calendars to the service dates that
matter) while preserving both the message-level and per-entity classifications
produced by the evaluator.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from google.transit import gtfs_realtime_pb2 as rt

from .errors import GtfsError
from .evaluate import FeedEvaluation, evaluate_feed
from .gtfs import GtfsTables, Schedule
from .rt import decode_feed_message
from .timeutil import format_gtfs_date, parse_iso_date


@dataclass
class MinimizationResult:
    target_status: str
    old_before: dict[str, int]
    old_after: dict[str, int]
    new_before: dict[str, int]
    new_after: dict[str, int]
    message_sha256: str
    minimized_message_sha256: str
    old_tables: GtfsTables
    new_tables: GtfsTables
    message_bytes: bytes
    evaluation_before: dict[str, Any] = field(default_factory=dict)
    evaluation_after: dict[str, Any] = field(default_factory=dict)
    passes: int = 0

    def summary_dict(self) -> dict[str, Any]:
        return {
            "target_status": self.target_status,
            "old_before": dict(self.old_before),
            "old_after": dict(self.old_after),
            "new_before": dict(self.new_before),
            "new_after": dict(self.new_after),
            "old_total_rows": sum(self.old_before.values()),
            "old_total_rows_after": sum(self.old_after.values()),
            "new_total_rows": sum(self.new_before.values()),
            "new_total_rows_after": sum(self.new_after.values()),
            "message_sha256": self.message_sha256,
            "minimized_message_sha256": self.minimized_message_sha256,
            "passes": self.passes,
            "evaluation_before": self.evaluation_before,
            "evaluation_after": self.evaluation_after,
        }


def referenced_trip_ids(feed: rt.FeedMessage) -> set[str]:
    trip_ids: set[str] = set()
    for entity in feed.entity:
        if entity.HasField("trip_update"):
            if entity.trip_update.trip.HasField("trip_id") and entity.trip_update.trip.trip_id.strip():
                trip_ids.add(entity.trip_update.trip.trip_id.strip())
        elif entity.HasField("alert"):
            for selector in entity.alert.informed_entity:
                if (
                    selector.HasField("trip")
                    and selector.trip.HasField("trip_id")
                    and selector.trip.trip_id.strip()
                ):
                    trip_ids.add(selector.trip.trip_id.strip())
        elif entity.HasField("vehicle"):
            if entity.vehicle.HasField("trip") and entity.vehicle.trip.HasField("trip_id") and entity.vehicle.trip.trip_id.strip():
                trip_ids.add(entity.vehicle.trip.trip_id.strip())
    return trip_ids


def _as_message_bytes(message: Any) -> tuple[bytes, rt.FeedMessage]:
    if isinstance(message, (bytes, bytearray, memoryview)):
        raw = bytes(message)
        feed = decode_feed_message(raw)
        return raw, feed
    if isinstance(message, rt.FeedMessage):
        feed = message
        raw = feed.SerializeToString()
        return raw, decode_feed_message(raw)
    raise TypeError("message must be bytes or a gtfs_realtime_pb2.FeedMessage")


def _evaluate_tables(
    old_tables: GtfsTables,
    new_tables: GtfsTables,
    message_bytes: bytes,
    service_date: dt.date | None,
) -> FeedEvaluation | None:
    try:
        with Schedule.from_tables(old_tables, label="old") as old_schedule:
            with Schedule.from_tables(new_tables, label="new") as new_schedule:
                return evaluate_feed(message_bytes, old_schedule, new_schedule, service_date=service_date)
    except (GtfsError, Exception):
        return None


def minimize_repro(
    old_tables: GtfsTables | dict[str, Any],
    new_tables: GtfsTables | dict[str, Any],
    message: Any,
    *,
    service_date: str | dt.date | None = None,
    target_status: str | None = None,
    max_passes: int = 4,
) -> MinimizationResult:
    """Minimize a schedule pair while preserving the realtime evaluation verdict."""
    if not isinstance(old_tables, GtfsTables):
        old_tables = GtfsTables.from_dict(old_tables)
    else:
        old_tables = old_tables.copy()
    if not isinstance(new_tables, GtfsTables):
        new_tables = GtfsTables.from_dict(new_tables)
    else:
        new_tables = new_tables.copy()
    message_bytes, feed = _as_message_bytes(message)
    explicit_date = parse_iso_date(service_date) if isinstance(service_date, str) else service_date

    original = _evaluate_tables(old_tables.copy(), new_tables.copy(), message_bytes, explicit_date)
    if original is None:
        raise GtfsError("input schedule pair cannot be loaded or evaluated")
    observed = original.message_status
    if target_status is not None and observed != target_status:
        raise ValueError(f"input message status is {observed}, not requested target {target_status}")
    target_entity_statuses = [entity.status for entity in original.entities]
    target_message_status = observed

    old_counts_before = old_tables.row_counts()
    new_counts_before = new_tables.row_counts()
    protected_trips = referenced_trip_ids(feed)
    pinned_dates: list[dt.date] = sorted(
        {entity.service_date for entity in original.entities if entity.service_date is not None}
    )

    def holds(a: GtfsTables, b: GtfsTables) -> bool:
        evaluation = _evaluate_tables(a, b, message_bytes, explicit_date)
        if evaluation is None:
            return False
        if evaluation.message_status != target_message_status:
            return False
        return [entity.status for entity in evaluation.entities] == target_entity_statuses

    current = {"old": old_tables, "new": new_tables}
    passes = 0
    changed = True
    while changed and passes < max_passes:
        changed = False
        passes += 1
        for side in ("old", "new"):
            tables = current[side]
            other = current["new" if side == "old" else "old"]

            # 1. Unreferenced trips.
            trips = tables.trips
            for index in range(len(trips) - 1, -1, -1):
                trip_id = trips[index].get("trip_id", "")
                if trip_id in protected_trips:
                    continue
                trial = trips[:index] + trips[index + 1 :]
                previous = tables.trips
                tables.trips = trial
                if holds(*((tables, other) if side == "old" else (other, tables))):
                    trips = trial
                    changed = True
                else:
                    tables.trips = previous

            # 2. Stop_times, keeping at least one row per remaining trip.
            remaining_trip_ids = {row.get("trip_id", "") for row in tables.trips}
            counts = Counter(
                row.get("trip_id", "") for row in tables.stop_times if row.get("trip_id", "") in remaining_trip_ids
            )
            stop_times = tables.stop_times
            for index in range(len(stop_times) - 1, -1, -1):
                row = stop_times[index]
                trip_id = row.get("trip_id", "")
                if trip_id in remaining_trip_ids and counts.get(trip_id, 0) <= 1:
                    continue
                trial = stop_times[:index] + stop_times[index + 1 :]
                previous = tables.stop_times
                tables.stop_times = trial
                if holds(*((tables, other) if side == "old" else (other, tables))):
                    stop_times = trial
                    counts[trip_id] -= 1
                    changed = True
                else:
                    tables.stop_times = previous

            # 3. Routes not used by remaining trips.
            used_routes = {row.get("route_id", "") for row in tables.trips}
            routes = tables.routes
            for index in range(len(routes) - 1, -1, -1):
                route_id = routes[index].get("route_id", "")
                if route_id in used_routes:
                    continue
                trial = routes[:index] + routes[index + 1 :]
                previous = tables.routes
                tables.routes = trial
                if holds(*((tables, other) if side == "old" else (other, tables))):
                    routes = trial
                    changed = True
                else:
                    tables.routes = previous

            # 4. Stops not used by remaining stop_times.
            used_stops = {row.get("stop_id", "") for row in tables.stop_times}
            stops = tables.stops
            for index in range(len(stops) - 1, -1, -1):
                stop_id = stops[index].get("stop_id", "")
                if stop_id in used_stops:
                    continue
                trial = stops[:index] + stops[index + 1 :]
                previous = tables.stops
                tables.stops = trial
                if holds(*((tables, other) if side == "old" else (other, tables))):
                    stops = trial
                    changed = True
                else:
                    tables.stops = previous

            # 5. Frequencies (rows belonging to removed trips or unneeded for the verdict).
            freqs = tables.frequencies
            for index in range(len(freqs) - 1, -1, -1):
                trial = freqs[:index] + freqs[index + 1 :]
                previous = tables.frequencies
                tables.frequencies = trial
                if holds(*((tables, other) if side == "old" else (other, tables))):
                    freqs = trial
                    changed = True
                else:
                    tables.frequencies = previous

            # 6. Services not used by remaining trips, then calendar compaction to pinned dates.
            used_services = {row.get("service_id", "") for row in tables.trips}
            for table_name in ("calendar", "calendar_dates"):
                rows = getattr(tables, table_name)
                for index in range(len(rows) - 1, -1, -1):
                    service_id = rows[index].get("service_id", "")
                    if service_id in used_services:
                        continue
                    trial = rows[:index] + rows[index + 1 :]
                    previous = getattr(tables, table_name)
                    setattr(tables, table_name, trial)
                    if holds(*((tables, other) if side == "old" else (other, tables))):
                        rows = trial
                        changed = True
                    else:
                        setattr(tables, table_name, previous)

            if pinned_dates and used_services:
                # Compact each used service's calendar to the pinned service dates that matter for this message.
                try:
                    with Schedule.from_tables(tables) as tmp_schedule:
                        service_dates = dict(tmp_schedule.service_dates)
                except GtfsError:
                    service_dates = {}
                for service_id in sorted(used_services):
                    current_cal = [row for row in tables.calendar if row.get("service_id") == service_id]
                    current_dates = [row for row in tables.calendar_dates if row.get("service_id") == service_id]
                    active_dates = service_dates.get(service_id, frozenset())
                    replacement_dates = [
                        {"service_id": service_id, "date": format_gtfs_date(day), "exception_type": "1"}
                        for day in pinned_dates
                        if day in active_dates
                    ]
                    if current_dates == replacement_dates and not current_cal:
                        continue
                    previous_cal = tables.calendar
                    previous_dates = tables.calendar_dates
                    tables.calendar = [row for row in tables.calendar if row.get("service_id") != service_id]
                    tables.calendar_dates = [
                        row for row in tables.calendar_dates if row.get("service_id") != service_id
                    ] + replacement_dates
                    if holds(*((tables, other) if side == "old" else (other, tables))):
                        changed = True
                    else:
                        tables.calendar = previous_cal
                        tables.calendar_dates = previous_dates

    final = _evaluate_tables(old_tables.copy(), new_tables.copy(), message_bytes, explicit_date)
    if final is None or final.message_status != target_message_status or [
        e.status for e in final.entities
    ] != target_entity_statuses:
        raise RuntimeError("internal error: minimized schedules no longer reproduce the target status")

    return MinimizationResult(
        target_status=target_message_status,
        old_before=old_counts_before,
        old_after=old_tables.row_counts(),
        new_before=new_counts_before,
        new_after=new_tables.row_counts(),
        message_sha256=original.message_sha256,
        minimized_message_sha256=final.message_sha256,
        old_tables=old_tables,
        new_tables=new_tables,
        message_bytes=message_bytes,
        evaluation_before=original.to_dict(),
        evaluation_after=final.to_dict(),
        passes=passes,
    )
