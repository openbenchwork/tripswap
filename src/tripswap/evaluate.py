"""Evaluate GTFS-Realtime protobuf messages against both an old and a new static schedule.

The core question is not only "does this update validate?" but "does it describe
the same passenger journey under both schedules?". A message that is valid in
both schedules but resolves to different journeys is classified as
``SILENT_RETARGET``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass, field
from typing import Any

from .errors import GtfsError, RtError
from .gtfs import Schedule, StopTime, TripSignature
from .matching import ScheduleDiff, compare_schedules
from .rt import decode_feed_message, stu_sr_name, trip_sr_name
from .timeutil import (
    format_gtfs_time,
    parse_gtfs_date,
    parse_gtfs_time,
    parse_iso_date,
    timestamp_to_local_date,
)

STATUS_SILENT_RETARGET = "SILENT_RETARGET"
STATUS_EQUIVALENT = "EQUIVALENT"
STATUS_VALID_OLD_ONLY = "VALID_OLD_ONLY"
STATUS_VALID_NEW_ONLY = "VALID_NEW_ONLY"
STATUS_INVALID_BOTH = "INVALID_BOTH"
STATUS_UNSUPPORTED = "UNSUPPORTED"
ENTITY_STATUSES = (
    STATUS_SILENT_RETARGET,
    STATUS_EQUIVALENT,
    STATUS_VALID_OLD_ONLY,
    STATUS_VALID_NEW_ONLY,
    STATUS_INVALID_BOTH,
    STATUS_UNSUPPORTED,
)
MESSAGE_STATUSES = (
    STATUS_SILENT_RETARGET,
    STATUS_EQUIVALENT,
    STATUS_VALID_OLD_ONLY,
    STATUS_VALID_NEW_ONLY,
    STATUS_INVALID_BOTH,
    "EMPTY",
    "DECODE_ERROR",
)

# Static trip-descriptor relationships that reference an existing GTFS trip.
STATIC_SRS = {"SCHEDULED", "CANCELED", "REPLACEMENT", "DUPLICATED", "DELETED"}
FREE_SRS = {"ADDED", "NEW"}
DUP_LIKE_SRS = {"DUPLICATED", "REPLACEMENT"}
NO_STU_REQUIRED_SRS = {"CANCELED", "DELETED", "DUPLICATED", "REPLACEMENT"}


@dataclass(frozen=True)
class TripRef:
    trip_id: str
    has_trip_id: bool
    route_id: str | None
    direction_id: int | None
    start_time: str | None
    start_date: str | None
    sr_number: int
    sr_name: str
    sr_explicit: bool


def trip_ref(desc: Any) -> TripRef:
    raw_trip_id = desc.trip_id if desc.HasField("trip_id") else ""
    trip_id = raw_trip_id.strip()
    route_id = desc.route_id.strip() if desc.HasField("route_id") and desc.route_id.strip() else None
    direction_id = int(desc.direction_id) if desc.HasField("direction_id") else None
    start_time = desc.start_time.strip() if desc.HasField("start_time") and desc.start_time.strip() else None
    start_date = desc.start_date.strip() if desc.HasField("start_date") and desc.start_date.strip() else None
    sr_number = int(desc.schedule_relationship)
    return TripRef(
        trip_id=trip_id,
        has_trip_id=bool(trip_id),
        route_id=route_id,
        direction_id=direction_id,
        start_time=start_time,
        start_date=start_date,
        sr_number=sr_number,
        sr_name=trip_sr_name(sr_number),
        sr_explicit=desc.HasField("schedule_relationship"),
    )


@dataclass
class SideResult:
    label: str
    valid: bool = True
    codes: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    service_date: dt.date | None = None
    schedule_relationship: str = ""
    trip_ids: tuple[str, ...] = ()
    effect_key: Any = None
    full_fingerprint: str = ""
    journey: dict[str, Any] = field(default_factory=dict)

    def add_error(self, code: str, message: str) -> None:
        self.valid = False
        if code not in self.codes:
            self.codes.append(code)
        self.messages.append(f"{code}: {message}")

    def add_warning(self, code: str, message: str) -> None:
        text = f"{code}: {message}"
        if text not in self.warnings:
            self.warnings.append(text)

    def merge(self, other: SideResult) -> None:
        if not other.valid:
            self.valid = False
        for code in other.codes:
            if code not in self.codes:
                self.codes.append(code)
        self.messages.extend(other.messages)
        self.warnings.extend(other.warnings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "valid": self.valid,
            "rule_codes": list(self.codes),
            "messages": list(self.messages),
            "warnings": list(self.warnings),
            "service_date": self.service_date.isoformat() if self.service_date else None,
            "schedule_relationship": self.schedule_relationship,
            "trip_ids": list(self.trip_ids),
            "journey": dict(self.journey),
        }


@dataclass
class EntityEvaluation:
    entity_id: str
    entity_type: str
    status: str
    trip_ids: list[str] = field(default_factory=list)
    schedule_relationship: str = ""
    service_date: dt.date | None = None
    old: SideResult | None = None
    new: SideResult | None = None
    ambiguous_match: bool = False
    calendar_mismatch: bool = False
    change_flags: list[str] = field(default_factory=list)
    departure_delta_seconds: int | None = None
    summary: str = ""
    detail: str = ""

    @property
    def valid_old(self) -> bool:
        return bool(self.old and self.old.valid)

    @property
    def valid_new(self) -> bool:
        return bool(self.new and self.new.valid)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type": self.entity_type,
            "status": self.status,
            "trip_ids": list(self.trip_ids),
            "schedule_relationship": self.schedule_relationship,
            "service_date": self.service_date.isoformat() if self.service_date else None,
            "valid_old": self.valid_old,
            "valid_new": self.valid_new,
            "ambiguous_match": self.ambiguous_match,
            "calendar_mismatch": self.calendar_mismatch,
            "change_flags": list(self.change_flags),
            "departure_delta_seconds": self.departure_delta_seconds,
            "summary": self.summary,
            "detail": self.detail,
            "old": self.old.to_dict() if self.old else None,
            "new": self.new.to_dict() if self.new else None,
        }


@dataclass
class FeedEvaluation:
    old_label: str
    new_label: str
    old_digest: str
    new_digest: str
    old_variant_digest: str
    new_variant_digest: str
    old_feed_version: str
    new_feed_version: str
    message_sha256: str = ""
    message_size: int = 0
    header: dict[str, Any] = field(default_factory=dict)
    header_warnings: list[str] = field(default_factory=list)
    feed_version_relation: str = "absent"
    explicit_service_date: dt.date | None = None
    source_name: str = ""
    entities: list[EntityEvaluation] = field(default_factory=list)
    message_status: str = "EMPTY"
    parse_error: str | None = None

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in ENTITY_STATUSES}
        for entity in self.entities:
            counts[entity.status] = counts.get(entity.status, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_schedule": {
                "label": self.old_label,
                "sha256": self.old_digest,
                "variant_digest": self.old_variant_digest,
                "feed_version": self.old_feed_version,
            },
            "new_schedule": {
                "label": self.new_label,
                "sha256": self.new_digest,
                "variant_digest": self.new_variant_digest,
                "feed_version": self.new_feed_version,
            },
            "message": {
                "sha256": self.message_sha256,
                "size_bytes": self.message_size,
                "header": dict(self.header),
                "header_warnings": list(self.header_warnings),
                "feed_version_relation": self.feed_version_relation,
                "explicit_service_date": self.explicit_service_date.isoformat()
                if self.explicit_service_date
                else None,
                "parse_error": self.parse_error,
            },
            "message_status": self.message_status,
            "counts": self.counts(),
            "entities": [entity.to_dict() for entity in self.entities],
        }


def _parse_optional_iso_date(value: str | dt.date | None) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.date):
        return value
    return parse_iso_date(str(value))


def _event_view(spec: tuple[tuple[str, int], ...] | None) -> dict[str, int] | None:
    if not spec:
        return None
    return {key: value for key, value in spec}


def _check_event(event: Any, side: SideResult, context: str) -> tuple[tuple[str, int], ...] | None:
    has_delay = event.HasField("delay")
    has_time = event.HasField("time")
    if not has_delay and not has_time:
        side.add_error("E044_STU_EVENT_MISSING_DELAY_OR_TIME", f"{context}: event has neither delay nor time")
        return None
    if has_delay and has_time:
        side.add_warning(
            "W_EVENT_DELAY_AND_TIME", f"{context}: both delay and time are set; time takes precedence per GTFS-RT"
        )
    if has_time and event.time < 0:
        side.add_error("E001_NOT_POSIX_TIME", f"{context}: negative event time {event.time}")
    parts: list[tuple[str, int]] = []
    if has_time:
        parts.append(("time", int(event.time)))
    if has_delay:
        parts.append(("delay", int(event.delay)))
    return tuple(parts)


def _journey_from_signature(
    schedule: Schedule, trip_id: str, sig: TripSignature, effective_date: dt.date | None
) -> dict[str, Any]:
    trip = schedule.trips[trip_id]
    first = sig.stop_times[0] if sig.stop_times else None
    last = sig.stop_times[-1] if sig.stop_times else None
    first_dep = -1
    first_arr = -1
    if first is not None:
        first_arr = first.arrival
        first_dep = first.departure if first.departure >= 0 else first.arrival
    last_arr = last.arrival if last is not None else -1
    return {
        "trip_id": trip_id,
        "route_id": sig.route_id,
        "direction_id": sig.direction_id,
        "service_id": sig.service_id,
        "service_date": effective_date.isoformat() if effective_date else None,
        "first_stop_id": first.stop_id if first else "",
        "first_stop_name": schedule.stop_name(first.stop_id) if first else "",
        "first_arrival": format_gtfs_time(first_arr) if first_arr >= 0 else "",
        "first_arrival_seconds": first_arr,
        "first_departure": format_gtfs_time(first_dep) if first_dep >= 0 else "",
        "first_departure_seconds": first_dep,
        "last_stop_id": last.stop_id if last else "",
        "last_stop_name": schedule.stop_name(last.stop_id) if last else "",
        "last_arrival": format_gtfs_time(last_arr) if last_arr >= 0 else "",
        "last_arrival_seconds": last_arr,
        "n_stops": len(sig.stop_times),
        "stop_ids": [st.stop_id for st in sig.stop_times],
        "stop_sequences": [st.stop_sequence for st in sig.stop_times],
        "headsign": trip.headsign,
        "frequencies": [f.to_dict() for f in sig.frequencies],
    }


def _resolve_static_trip(
    schedule: Schedule, ref: TripRef, default_date: dt.date | None, side: SideResult
) -> dict[str, Any]:
    """Validate a trip descriptor that is expected to reference a static trip."""
    sr = ref.sr_name
    trip = schedule.trips.get(ref.trip_id) if ref.trip_id else None
    if not ref.trip_id:
        side.add_error("E003_TRIP_NOT_FOUND", f"trip_id is missing (schedule {schedule.label})")
    elif trip is None:
        side.add_error("E003_TRIP_NOT_FOUND", f"trip_id {ref.trip_id!r} does not exist in schedule {schedule.label}")

    if ref.route_id is not None:
        if ref.route_id not in schedule.routes:
            side.add_error("E004_ROUTE_NOT_FOUND", f"route_id {ref.route_id!r} does not exist in schedule {schedule.label}")
        if trip is not None and ref.route_id != trip.route_id:
            side.add_error(
                "E035_TRIP_ROUTE_MISMATCH",
                f"trip {ref.trip_id!r} belongs to route {trip.route_id!r}, not {ref.route_id!r} in schedule {schedule.label}",
            )

    if ref.direction_id is not None and trip is not None:
        if trip.direction_id == "":
            side.add_warning(
                "W_DIRECTION_UNVERIFIED",
                f"trip {ref.trip_id!r} has no direction_id in schedule {schedule.label}; cannot verify {ref.direction_id}",
            )
        elif str(ref.direction_id) != trip.direction_id:
            side.add_error(
                "E024_DIRECTION_MISMATCH",
                f"direction_id {ref.direction_id} != static direction_id {trip.direction_id!r} in schedule {schedule.label}",
            )

    effective_date = default_date
    if ref.start_date is not None:
        try:
            parsed_date = parse_gtfs_date(ref.start_date)
        except GtfsError as exc:
            side.add_error("E021_INVALID_START_DATE", f"{exc} (schedule {schedule.label})")
        else:
            effective_date = parsed_date
            if trip is not None and parsed_date not in schedule.trip_active_dates(ref.trip_id):
                side.add_error(
                    "TS001_SERVICE_DATE_NOT_ACTIVE",
                    f"trip {ref.trip_id!r} is not active on {parsed_date.isoformat()} in schedule {schedule.label}",
                )

    start_time_seconds: int | None = None
    if ref.start_time is not None:
        try:
            start_time_seconds = parse_gtfs_time(ref.start_time)
        except GtfsError as exc:
            side.add_error("E020_INVALID_START_TIME", f"{exc} (schedule {schedule.label})")

    side.service_date = effective_date
    side.trip_ids = (ref.trip_id,) if ref.trip_id else ()
    side.schedule_relationship = sr
    side.journey = {
        "trip_id": ref.trip_id,
        "schedule_relationship": sr,
        "service_date": effective_date.isoformat() if effective_date else None,
    }

    if trip is None:
        return {"trip": None, "sig": None, "effective_date": effective_date, "start_time_seconds": start_time_seconds}

    sig = schedule.signature(ref.trip_id)
    journey = _journey_from_signature(schedule, ref.trip_id, sig, effective_date)
    journey["schedule_relationship"] = sr
    side.journey = journey

    freqs = sig.frequencies
    is_dup_like = sr in DUP_LIKE_SRS
    if freqs and not is_dup_like:
        has_freq0 = any(f.exact_times == 0 for f in freqs)
        if ref.start_time is None:
            side.add_error(
                "E006_FREQ_MISSING_START_TIME",
                f"frequency-based trip {ref.trip_id!r} requires TripDescriptor.start_time in schedule {schedule.label}",
            )
        if has_freq0:
            if ref.start_date is None:
                side.add_error(
                    "E006_FREQ_MISSING_START_DATE",
                    f"frequency-based exact_times=0 trip {ref.trip_id!r} requires TripDescriptor.start_date in schedule {schedule.label}",
                )
            if ref.sr_explicit and ref.sr_number == 0 and sr == "SCHEDULED":
                side.add_error(
                    "E013_FREQ0_SCHEDULED_RELATIONSHIP",
                    f"frequency-based exact_times=0 trip {ref.trip_id!r} must not use explicit SCHEDULED relationship",
                )
        elif effective_date is None:
            side.add_error(
                "E006_FREQ_MISSING_START_DATE",
                f"frequency-based trip {ref.trip_id!r} needs a service date (start_date, header timestamp, or --service-date)",
            )
        if start_time_seconds is not None:
            t = start_time_seconds
            windows = [f for f in freqs if f.start_time <= t < f.end_time]
            if not windows:
                side.add_error(
                    "E019_FREQ_START_TIME_OUT_OF_WINDOW",
                    f"start_time {ref.start_time} is outside all frequencies.txt windows for trip {ref.trip_id!r} in schedule {schedule.label}",
                )
            elif not any(
                f.exact_times == 0 or (t - f.start_time) % f.headway_secs == 0 for f in windows
            ):
                side.add_error(
                    "E019_FREQ_START_TIME_NOT_ALIGNED",
                    f"start_time {ref.start_time} is not aligned to headway_secs for trip {ref.trip_id!r} in schedule {schedule.label}",
                )
    elif ref.start_time is not None and start_time_seconds is not None and not is_dup_like:
        summary = schedule.summaries()[ref.trip_id]
        first = summary.first_arrival if summary.first_arrival >= 0 else summary.first_departure
        if first < 0:
            side.add_error(
                "E023_START_TIME_UNVERIFIABLE",
                f"trip {ref.trip_id!r} has no first arrival/departure time in schedule {schedule.label}",
            )
        elif start_time_seconds != first:
            side.add_error(
                "E023_START_TIME_MISMATCH",
                f"start_time {ref.start_time} does not match first GTFS arrival_time {format_gtfs_time(first)} in schedule {schedule.label}",
            )

    if effective_date is not None:
        active = effective_date in schedule.service_dates.get(trip.service_id, frozenset())
        date_key = effective_date.isoformat()
        if active:
            base_journey: Any = ("static", sr, sig.route_id, sig.stop_times, sig.frequencies, date_key)
        else:
            base_journey = ("static_inactive", sr, sig.route_id, sig.stop_times, sig.frequencies, date_key)
    else:
        base_journey = (
            "static",
            sr,
            sig.route_id,
            sig.stop_times,
            sig.frequencies,
            tuple(d.isoformat() for d in sig.active_dates),
        )
    if freqs or is_dup_like:
        base_journey = base_journey + (("start_time", start_time_seconds),)
    full_fp = hashlib.sha256(
        f"{sig.semantic_hash}|{sr}|{start_time_seconds}|{ref.start_date or ''}".encode()
    ).hexdigest()
    return {
        "trip": trip,
        "sig": sig,
        "effective_date": effective_date,
        "start_time_seconds": start_time_seconds,
        "base_journey": base_journey,
        "full_fp": full_fp,
    }


def _resolve_free_trip(
    schedule: Schedule, ref: TripRef, default_date: dt.date | None, side: SideResult
) -> dict[str, Any]:
    """Validate a free-form trip descriptor (ADDED, NEW, or UNSCHEDULED without a static trip)."""
    sr = ref.sr_name
    if sr in FREE_SRS and not ref.trip_id:
        side.add_error("TS002_ADDED_TRIP_ID_REQUIRED", f"{sr} trip requires trip_id (schedule {schedule.label})")
    if ref.trip_id and ref.trip_id in schedule.trips:
        side.add_error(
            "E016_ADDED_TRIP_EXISTS",
            f"{sr} trip_id {ref.trip_id!r} already exists in static schedule {schedule.label}",
        )
    if ref.route_id is not None and ref.route_id not in schedule.routes:
        side.add_error("E004_ROUTE_NOT_FOUND", f"route_id {ref.route_id!r} does not exist in schedule {schedule.label}")

    effective_date = default_date
    if ref.start_date is not None:
        try:
            effective_date = parse_gtfs_date(ref.start_date)
        except GtfsError as exc:
            side.add_error("E021_INVALID_START_DATE", f"{exc} (schedule {schedule.label})")
    if ref.start_time is not None:
        try:
            parse_gtfs_time(ref.start_time)
        except GtfsError as exc:
            side.add_error("E020_INVALID_START_TIME", f"{exc} (schedule {schedule.label})")

    side.service_date = effective_date
    side.trip_ids = (ref.trip_id,) if ref.trip_id else ()
    side.schedule_relationship = sr
    side.journey = {
        "trip_id": ref.trip_id,
        "schedule_relationship": sr,
        "route_id": ref.route_id or "",
        "direction_id": str(ref.direction_id) if ref.direction_id is not None else "",
        "service_date": effective_date.isoformat() if effective_date else None,
        "start_time": ref.start_time or "",
        "start_date": ref.start_date or "",
        "n_stops": 0,
    }
    base_journey = (
        "free",
        sr,
        ref.trip_id,
        ref.route_id or "",
        ref.direction_id,
        ref.start_time or "",
        ref.start_date or "",
        effective_date.isoformat() if effective_date else "",
    )
    return {"base_journey": base_journey, "effective_date": effective_date}


def _validate_static_stus(
    schedule: Schedule, sig: TripSignature, update: Any, side: SideResult, sr: str
) -> tuple[tuple[Any, ...], list[dict[str, Any]]]:
    by_seq: dict[int, StopTime] = {st.stop_sequence: st for st in sig.stop_times}
    by_stop: dict[str, list[StopTime]] = {}
    for st in sig.stop_times:
        by_stop.setdefault(st.stop_id, []).append(st)

    effect_items: list[tuple[Any, ...]] = []
    views: list[dict[str, Any]] = []
    prev_seq: int | None = None
    for index, stu in enumerate(update.stop_time_update):
        context = f"stop_time_update[{index}]"
        rel = stu_sr_name(int(stu.schedule_relationship))
        if rel.startswith("UNKNOWN_"):
            side.add_error("E_STU_UNKNOWN_RELATIONSHIP", f"{context}: unknown StopTimeUpdate schedule_relationship {rel}")
        has_seq = stu.HasField("stop_sequence")
        seq = int(stu.stop_sequence) if has_seq else None
        stop_text = stu.stop_id.strip() if stu.HasField("stop_id") and stu.stop_id.strip() else ""
        has_stop = bool(stop_text)
        resolved: StopTime | None = None
        if not has_seq and not has_stop:
            side.add_error("E040_STU_NO_STOP_REF", f"{context}: neither stop_sequence nor stop_id is provided")
        elif has_seq:
            assert seq is not None
            resolved = by_seq.get(seq)
            if resolved is None:
                side.add_error("E051_STU_UNKNOWN_SEQUENCE", f"{context}: stop_sequence {seq} not found in trip {sig.trip_id!r}")
            elif has_stop and stop_text != resolved.stop_id:
                side.add_error(
                    "E045_STU_STOP_SEQUENCE_MISMATCH",
                    f"{context}: stop_sequence {seq} is stop {resolved.stop_id!r}, not {stop_text!r}, in schedule {schedule.label}",
                )
        else:
            matches = by_stop.get(stop_text, [])
            if not matches:
                if stop_text in schedule.stops:
                    side.add_error(
                        "E045_STU_STOP_NOT_IN_TRIP",
                        f"{context}: stop_id {stop_text!r} is not served by trip {sig.trip_id!r} in schedule {schedule.label}",
                    )
                else:
                    side.add_error(
                        "E011_STU_UNKNOWN_STOP",
                        f"{context}: stop_id {stop_text!r} does not exist in stops.txt of schedule {schedule.label}",
                    )
            elif len(matches) > 1:
                side.add_error(
                    "E009_STOP_REPEATED_NEEDS_SEQUENCE",
                    f"{context}: stop_id {stop_text!r} is visited {len(matches)} times by trip {sig.trip_id!r}; stop_sequence is required",
                )
            else:
                resolved = matches[0]

        arrival_present = stu.HasField("arrival")
        departure_present = stu.HasField("departure")
        arrival_spec = _check_event(stu.arrival, side, f"{context}.arrival") if arrival_present else None
        departure_spec = _check_event(stu.departure, side, f"{context}.departure") if departure_present else None

        if rel == "NO_DATA":
            if arrival_present or departure_present:
                side.add_error("E042_NO_DATA_WITH_EVENTS", f"{context}: NO_DATA stop_time_update must not include arrival/departure")
        elif rel == "SCHEDULED":
            if not arrival_present and not departure_present:
                side.add_error("E043_STU_MISSING_EVENTS", f"{context}: SCHEDULED stop_time_update needs arrival or departure")
        elif rel == "UNSCHEDULED":
            if sr != "UNSCHEDULED":
                side.add_error(
                    "E013_STU_UNSCHEDULED_REQUIRES_TRIP_UNSCHEDULED",
                    f"{context}: StopTimeUpdate schedule_relationship=UNSCHEDULED requires TripDescriptor.schedule_relationship=UNSCHEDULED",
                )
        if (
            arrival_present
            and departure_present
            and stu.arrival.HasField("time")
            and stu.departure.HasField("time")
            and stu.departure.time < stu.arrival.time
        ):
            side.add_error("E025_DEPARTURE_BEFORE_ARRIVAL", f"{context}: departure time is before arrival time")

        if resolved is not None:
            if prev_seq is not None:
                if resolved.stop_sequence == prev_seq:
                    side.add_error("E036_DUPLICATE_STOP_SEQUENCE", f"{context}: repeated stop_sequence {resolved.stop_sequence}")
                elif resolved.stop_sequence < prev_seq:
                    side.add_error(
                        "E002_STU_NOT_SORTED",
                        f"{context}: stop_sequence {resolved.stop_sequence} follows {prev_seq}; updates must be strictly increasing",
                    )
            prev_seq = resolved.stop_sequence

        target_stop = resolved.stop_id if resolved else stop_text
        effect_items.append(
            (
                rel,
                resolved.stop_sequence if resolved else seq,
                target_stop,
                resolved.arrival if resolved else -1,
                resolved.departure if resolved else -1,
                arrival_spec,
                departure_spec,
            )
        )
        views.append(
            {
                "index": index,
                "schedule_relationship": rel,
                "stop_sequence": resolved.stop_sequence if resolved else seq,
                "stop_id": target_stop,
                "stop_name": schedule.stop_name(target_stop) if target_stop else "",
                "scheduled_arrival": format_gtfs_time(resolved.arrival) if resolved and resolved.arrival >= 0 else "",
                "scheduled_departure": format_gtfs_time(resolved.departure) if resolved and resolved.departure >= 0 else "",
                "arrival": _event_view(arrival_spec),
                "departure": _event_view(departure_spec),
            }
        )
    side.journey["stop_time_updates"] = views
    return tuple(effect_items), views


def _validate_free_stus(
    schedule: Schedule, update: Any, side: SideResult, sr: str
) -> tuple[tuple[Any, ...], list[dict[str, Any]]]:
    effect_items: list[tuple[Any, ...]] = []
    views: list[dict[str, Any]] = []
    prev_seq: int | None = None
    for index, stu in enumerate(update.stop_time_update):
        context = f"stop_time_update[{index}]"
        rel = stu_sr_name(int(stu.schedule_relationship))
        if rel.startswith("UNKNOWN_"):
            side.add_error("E_STU_UNKNOWN_RELATIONSHIP", f"{context}: unknown StopTimeUpdate schedule_relationship {rel}")
        has_seq = stu.HasField("stop_sequence")
        seq = int(stu.stop_sequence) if has_seq else None
        stop_text = stu.stop_id.strip() if stu.HasField("stop_id") and stu.stop_id.strip() else ""
        has_stop = bool(stop_text)
        if not has_seq and not has_stop:
            side.add_error("E040_STU_NO_STOP_REF", f"{context}: neither stop_sequence nor stop_id is provided")
        if has_stop and stop_text not in schedule.stops:
            side.add_error("E011_STU_UNKNOWN_STOP", f"{context}: stop_id {stop_text!r} does not exist in stops.txt of schedule {schedule.label}")

        arrival_present = stu.HasField("arrival")
        departure_present = stu.HasField("departure")
        if sr in {"NEW", "REPLACEMENT"} and (not has_seq or not has_stop or not arrival_present or not departure_present):
            side.add_error(
                "TS003_NEW_TRIP_STU_INCOMPLETE",
                f"{context}: {sr} trips require stop_sequence, stop_id, arrival and departure in every stop_time_update",
            )
        arrival_spec = _check_event(stu.arrival, side, f"{context}.arrival") if arrival_present else None
        departure_spec = _check_event(stu.departure, side, f"{context}.departure") if departure_present else None

        if rel == "NO_DATA":
            if arrival_present or departure_present:
                side.add_error("E042_NO_DATA_WITH_EVENTS", f"{context}: NO_DATA stop_time_update must not include arrival/departure")
        elif rel == "SCHEDULED":
            if not arrival_present and not departure_present:
                side.add_error("E043_STU_MISSING_EVENTS", f"{context}: SCHEDULED stop_time_update needs arrival or departure")
        elif rel == "UNSCHEDULED" and sr != "UNSCHEDULED":
            side.add_error(
                "E013_STU_UNSCHEDULED_REQUIRES_TRIP_UNSCHEDULED",
                f"{context}: StopTimeUpdate schedule_relationship=UNSCHEDULED requires TripDescriptor.schedule_relationship=UNSCHEDULED",
            )
        if (
            arrival_present
            and departure_present
            and stu.arrival.HasField("time")
            and stu.departure.HasField("time")
            and stu.departure.time < stu.arrival.time
        ):
            side.add_error("E025_DEPARTURE_BEFORE_ARRIVAL", f"{context}: departure time is before arrival time")
        if seq is not None:
            if prev_seq is not None:
                if seq == prev_seq:
                    side.add_error("E036_DUPLICATE_STOP_SEQUENCE", f"{context}: repeated stop_sequence {seq}")
                elif seq < prev_seq:
                    side.add_error("E002_STU_NOT_SORTED", f"{context}: stop_sequence {seq} follows {prev_seq}")
            prev_seq = seq

        effect_items.append((rel, seq, stop_text, arrival_spec, departure_spec))
        views.append(
            {
                "index": index,
                "schedule_relationship": rel,
                "stop_sequence": seq,
                "stop_id": stop_text,
                "stop_name": schedule.stop_name(stop_text) if stop_text else "",
                "arrival": _event_view(arrival_spec),
                "departure": _event_view(departure_spec),
            }
        )
    side.journey["stop_time_updates"] = views
    side.journey["n_stops"] = len(views)
    return tuple(effect_items), views


def _build_trip_update_side(schedule: Schedule, entity: Any, default_date: dt.date | None) -> SideResult:
    side = SideResult(label=schedule.label)
    update = entity.trip_update
    ref = trip_ref(update.trip)
    sr = ref.sr_name
    if sr.startswith("UNKNOWN_"):
        side.add_error("E_UNKNOWN_SCHEDULE_RELATIONSHIP", f"unknown TripDescriptor.schedule_relationship {sr}")
        return side
    delay_value = int(update.delay) if update.HasField("delay") else None
    if sr in FREE_SRS or (sr == "UNSCHEDULED" and (not ref.trip_id or ref.trip_id not in schedule.trips)):
        ctx = _resolve_free_trip(schedule, ref, default_date, side)
        stus_effect, _ = _validate_free_stus(schedule, update, side, sr)
        side.effect_key = ("trip_update", "free", ctx["base_journey"], stus_effect, delay_value)
        side.full_fingerprint = hashlib.sha256(repr(side.effect_key).encode()).hexdigest()
        return side

    ctx = _resolve_static_trip(schedule, ref, default_date, side)
    stus_effect: tuple[Any, ...] = ()
    if ctx["sig"] is not None:
        if sr in {"SCHEDULED", "UNSCHEDULED"} and len(update.stop_time_update) == 0:
            side.add_error(
                "E041_NO_STOP_TIME_UPDATES",
                f"TripUpdate with schedule_relationship={sr} needs at least one stop_time_update",
            )
        stus_effect, _ = _validate_static_stus(schedule, ctx["sig"], update, side, sr)
        if sr in {"CANCELED", "DELETED"}:
            # Trip-level cancellation/deletion takes precedence over stop_time_updates in GTFS-RT.
            stus_effect_effective: tuple[Any, ...] = ()
        else:
            stus_effect_effective = stus_effect
        side.effect_key = ("trip_update", "static", ctx["base_journey"], stus_effect_effective, delay_value)
        side.full_fingerprint = ctx["full_fp"]
    return side


def _build_alert_side(schedule: Schedule, entity: Any, default_date: dt.date | None) -> SideResult:
    side = SideResult(label=schedule.label)
    alert = entity.alert
    side.schedule_relationship = "ALERT"
    selectors = list(alert.informed_entity)
    if not selectors:
        side.add_error("E032_ALERT_NO_INFORMED_ENTITY", "alert has no informed_entity")
    selector_effects: list[tuple[Any, ...]] = []
    selector_views: list[dict[str, Any]] = []
    fingerprints: list[str] = []
    trip_ids: list[str] = []
    service_dates: list[dt.date] = []
    single_journey: dict[str, Any] | None = None
    for index, selector in enumerate(selectors):
        context = f"informed_entity[{index}]"
        selector_view: dict[str, Any] = {"index": index}
        sel_route = selector.route_id.strip() if selector.HasField("route_id") and selector.route_id.strip() else None
        sel_stop = selector.stop_id.strip() if selector.HasField("stop_id") and selector.stop_id.strip() else None
        sel_agency = selector.agency_id.strip() if selector.HasField("agency_id") and selector.agency_id.strip() else None
        sel_route_type = int(selector.route_type) if selector.HasField("route_type") else None
        sel_direction = int(selector.direction_id) if selector.HasField("direction_id") else None
        selector_effect: list[Any] = []
        has_specifier = False
        if selector.HasField("trip") and (
            selector.trip.HasField("trip_id")
            or selector.trip.HasField("route_id")
            or selector.trip.HasField("start_date")
            or selector.trip.HasField("start_time")
        ):
            ref = trip_ref(selector.trip)
            has_specifier = True
            selector_view["trip"] = ref.trip_id
            selector_effect.append(("trip_selector", ref.trip_id, sel_route or "", sel_stop or ""))
            if not ref.trip_id:
                side.add_error("E003_TRIP_NOT_FOUND", f"{context}: trip selector has no trip_id")
            elif ref.sr_name in FREE_SRS or (
                ref.sr_name == "UNSCHEDULED" and ref.trip_id not in schedule.trips
            ):
                free_ctx = _resolve_free_trip(schedule, ref, default_date, side)
                trip_ids.append(ref.trip_id)
                selector_effect.append(("free_trip", ref.sr_name, ref.trip_id, ref.route_id or "", ref.start_date or "", ref.start_time or ""))
                fingerprints.append(f"free|{ref.sr_name}|{ref.trip_id}|{ref.start_date}|{ref.start_time}")
                if free_ctx["effective_date"] is not None:
                    service_dates.append(free_ctx["effective_date"])
                single_journey = {
                    "trip_id": ref.trip_id,
                    "schedule_relationship": ref.sr_name,
                    "route_id": ref.route_id or "",
                    "service_date": free_ctx["effective_date"].isoformat() if free_ctx["effective_date"] else None,
                }
            else:
                nested = SideResult(label=schedule.label)
                ctx = _resolve_static_trip(schedule, ref, default_date, nested)
                side.merge(nested)
                trip_ids.append(ref.trip_id)
                if ctx["sig"] is not None:
                    if sel_route is not None and sel_route != ctx["sig"].route_id:
                        side.add_error(
                            "E030_ALERT_TRIP_ROUTE_MISMATCH",
                            f"{context}: route_id {sel_route!r} does not match trip route {ctx['sig'].route_id!r}",
                        )
                    if sel_stop is not None and sel_stop not in {st.stop_id for st in ctx["sig"].stop_times}:
                        side.add_error(
                            "E045_STU_STOP_NOT_IN_TRIP",
                            f"{context}: stop_id {sel_stop!r} is not served by trip {ref.trip_id!r}",
                        )
                    selector_effect.append(("trip_journey", ctx["base_journey"]))
                    fingerprints.append(ctx["full_fp"] or "")
                    if ctx["effective_date"] is not None:
                        service_dates.append(ctx["effective_date"])
                    single_journey = _journey_from_signature(schedule, ref.trip_id, ctx["sig"], ctx["effective_date"])
                    single_journey["schedule_relationship"] = ref.sr_name
        if not selector.HasField("trip") or not has_specifier:
            # Non-trip selector (or trip descriptor absent)
            if sel_route is not None:
                has_specifier = True
                if sel_route not in schedule.routes:
                    side.add_error("E004_ROUTE_NOT_FOUND", f"{context}: route_id {sel_route!r} not found in schedule {schedule.label}")
            if sel_stop is not None:
                has_specifier = True
                if sel_stop not in schedule.stops:
                    side.add_error("E011_STU_UNKNOWN_STOP", f"{context}: stop_id {sel_stop!r} not found in schedule {schedule.label}")
            if sel_agency is not None:
                has_specifier = True
                if schedule.agency_ids and sel_agency not in schedule.agency_ids:
                    side.add_error("E034_UNKNOWN_AGENCY", f"{context}: agency_id {sel_agency!r} not found in schedule {schedule.label}")
            if sel_route_type is not None:
                has_specifier = True
        if not has_specifier:
            side.add_error("E033_ALERT_SELECTOR_EMPTY", f"{context}: informed_entity has no specifier")
        selector_effect.extend(
            [
                ("selector_fields", sel_route or "", sel_stop or "", sel_agency or "", sel_route_type, sel_direction),
            ]
        )
        selector_effects.append(tuple(selector_effect))
        selector_view.update(
            {
                "route_id": sel_route or "",
                "stop_id": sel_stop or "",
                "agency_id": sel_agency or "",
            }
        )
        selector_views.append(selector_view)
        fingerprints.append(f"selector|{sel_route}|{sel_stop}|{sel_agency}|{sel_route_type}|{sel_direction}")
    side.trip_ids = tuple(trip_ids)
    side.service_date = service_dates[0] if service_dates else default_date
    side.effect_key = ("alert", tuple(selector_effects))
    side.full_fingerprint = hashlib.sha256("|".join(fingerprints).encode()).hexdigest() if fingerprints else ""
    if len(selector_views) == 1 and single_journey is not None:
        side.journey = {**single_journey, "selectors": selector_views}
    else:
        side.journey = {"trip_ids": trip_ids, "selectors": selector_views}
    return side


def _build_vehicle_side(schedule: Schedule, entity: Any, default_date: dt.date | None) -> SideResult:
    side = SideResult(label=schedule.label)
    vehicle = entity.vehicle
    side.schedule_relationship = "VEHICLE"
    stop_id = vehicle.stop_id.strip() if vehicle.HasField("stop_id") and vehicle.stop_id.strip() else None
    current_seq = int(vehicle.current_stop_sequence) if vehicle.HasField("current_stop_sequence") else None

    if vehicle.HasField("position"):
        position = vehicle.position
        if position.HasField("latitude") and not (-90.0 <= position.latitude <= 90.0):
            side.add_error("E026_INVALID_POSITION", f"latitude {position.latitude} out of range")
        if position.HasField("longitude") and not (-180.0 <= position.longitude <= 180.0):
            side.add_error("E026_INVALID_POSITION", f"longitude {position.longitude} out of range")

    trip_desc_present = vehicle.HasField("trip") and (
        vehicle.trip.HasField("trip_id")
        or vehicle.trip.HasField("route_id")
        or vehicle.trip.HasField("start_date")
        or vehicle.trip.HasField("start_time")
    )
    if trip_desc_present:
        ref = trip_ref(vehicle.trip)
        if not ref.trip_id:
            side.add_error("E003_TRIP_NOT_FOUND", "vehicle trip descriptor has no trip_id")
            side.effect_key = ("vehicle", "bad_trip", stop_id, current_seq)
            return side
        if ref.sr_name in FREE_SRS or (ref.sr_name == "UNSCHEDULED" and ref.trip_id not in schedule.trips):
            ctx = _resolve_free_trip(schedule, ref, default_date, side)
            side.effect_key = ("vehicle", "free", ctx["base_journey"], stop_id, current_seq)
            side.full_fingerprint = hashlib.sha256(repr(side.effect_key).encode()).hexdigest()
        else:
            ctx = _resolve_static_trip(schedule, ref, default_date, side)
            stop_effect: Any = None
            if ctx["sig"] is not None:
                sig = ctx["sig"]
                stop_ids = {st.stop_id for st in sig.stop_times}
                if stop_id is not None:
                    if stop_id not in schedule.stops:
                        side.add_error("E011_STU_UNKNOWN_STOP", f"stop_id {stop_id!r} not found in schedule {schedule.label}")
                    elif stop_id not in stop_ids:
                        side.add_error(
                            "E045_STU_STOP_NOT_IN_TRIP",
                            f"stop_id {stop_id!r} is not served by trip {ref.trip_id!r} in schedule {schedule.label}",
                        )
                    stop_effect = ("stop", stop_id, [st.stop_sequence for st in sig.stop_times if st.stop_id == stop_id])
                if current_seq is not None:
                    matching = [st for st in sig.stop_times if st.stop_sequence == current_seq]
                    if not matching:
                        side.add_error(
                            "E051_STU_UNKNOWN_SEQUENCE",
                            f"current_stop_sequence {current_seq} not found in trip {ref.trip_id!r} in schedule {schedule.label}",
                        )
                        seq_effect: Any = ("seq_missing", current_seq)
                    else:
                        seq_effect = ("seq", current_seq, matching[0].stop_id, matching[0].arrival, matching[0].departure)
                else:
                    seq_effect = None
                side.effect_key = ("vehicle", "static", ctx["base_journey"], stop_effect, seq_effect)
                side.full_fingerprint = ctx["full_fp"]
            else:
                side.effect_key = ("vehicle", "static_unknown", ref.trip_id, stop_id, current_seq)
        return side

    if stop_id is not None and stop_id not in schedule.stops:
        side.add_error("E011_STU_UNKNOWN_STOP", f"stop_id {stop_id!r} not found in schedule {schedule.label}")
    side.effect_key = ("vehicle", "no_trip", stop_id, current_seq)
    side.full_fingerprint = hashlib.sha256(repr(side.effect_key).encode()).hexdigest()
    side.journey = {"trip_id": "", "schedule_relationship": "VEHICLE", "stop_id": stop_id or "", "current_stop_sequence": current_seq}
    return side


def _entity_entity_type(entity: Any) -> str:
    if entity.HasField("trip_update"):
        return "trip_update"
    if entity.HasField("alert"):
        return "alert"
    if entity.HasField("vehicle"):
        return "vehicle"
    if entity.HasField("shape"):
        return "shape"
    if entity.HasField("stop"):
        return "stop"
    if hasattr(entity, "trip_modifications") and entity.HasField("trip_modifications"):
        return "trip_modifications"
    return "unknown"


def _departure_delta(old_side: SideResult | None, new_side: SideResult | None) -> int | None:
    if not old_side or not new_side:
        return None
    old_j = old_side.journey
    new_j = new_side.journey
    if "first_departure_seconds" not in old_j or "first_departure_seconds" not in new_j:
        return None
    a = int(old_j.get("first_departure_seconds", -1))
    b = int(new_j.get("first_departure_seconds", -1))
    if a < 0 or b < 0:
        return None
    return b - a


def _change_flags(old_side: SideResult | None, new_side: SideResult | None) -> list[str]:
    if not old_side or not new_side or old_side.effect_key == new_side.effect_key:
        return []
    flags: list[str] = []
    old_j = old_side.journey
    new_j = new_side.journey
    # Trip-update static journeys carry route/stop data directly; alerts/vehicles may wrap selectors.
    if "route_id" in old_j and "route_id" in new_j and old_j.get("route_id") != new_j.get("route_id"):
        flags.append("route_changed")
    if "stop_ids" in old_j and "stop_ids" in new_j:
        if old_j.get("stop_ids") != new_j.get("stop_ids"):
            flags.append("stops_changed")
        elif old_j.get("stop_sequences") != new_j.get("stop_sequences"):
            flags.append("stop_sequence_numbers_changed")
    if "first_departure" in old_j and "first_departure" in new_j and old_j.get("first_departure") != new_j.get("first_departure"):
        flags.append("first_departure_changed")
    if "n_stops" in old_j and "n_stops" in new_j and old_j.get("n_stops") != new_j.get("n_stops"):
        flags.append("stop_count_changed")
    if "service_date" in old_j and "service_date" in new_j and old_j.get("service_date") != new_j.get("service_date"):
        flags.append("service_date_changed")
    old_targets = old_j.get("stop_time_updates")
    new_targets = new_j.get("stop_time_updates")
    if old_targets != new_targets:
        if old_targets is not None or new_targets is not None:
            flags.append("stop_time_update_mapping_changed")
    if old_j.get("frequencies") != new_j.get("frequencies"):
        flags.append("frequencies_changed")
    if not flags:
        flags.append("journey_changed")
    return flags


def _build_summary(old_side: SideResult | None, new_side: SideResult | None, status: str) -> tuple[str, str]:
    old_j = old_side.journey if old_side else {}
    new_j = new_side.journey if new_side else {}
    if status == STATUS_SILENT_RETARGET:
        trip_id = old_j.get("trip_id") or new_j.get("trip_id") or (old_side.trip_ids[0] if old_side and old_side.trip_ids else "")
        rel = old_side.schedule_relationship if old_side else ""
        old_dep = old_j.get("first_departure", "")
        new_dep = new_j.get("first_departure", "")
        old_route = old_j.get("route_id", "")
        new_route = new_j.get("route_id", "")
        old_date = old_j.get("service_date") or ""
        summary = f"{rel} trip {trip_id}"
        if old_route or new_route:
            summary += f" route {old_route or '?'} -> {new_route or '?'}"
        if old_dep or new_dep:
            summary += f", first departure {old_dep or '?'} -> {new_dep or '?'}"
        if old_date:
            summary += f" on {old_date}"
        detail = "valid under both schedules but resolves to different journeys"
        return summary, detail
    if status == STATUS_EQUIVALENT:
        trip_id = old_j.get("trip_id") or (old_side.trip_ids[0] if old_side and old_side.trip_ids else "")
        return f"{old_side.schedule_relationship if old_side else ''} {trip_id}".strip(), "valid and equivalent under both schedules"
    if status in {STATUS_VALID_OLD_ONLY, STATUS_VALID_NEW_ONLY, STATUS_INVALID_BOTH}:
        invalid_side = new_side if status == STATUS_VALID_OLD_ONLY else old_side
        if status == STATUS_INVALID_BOTH:
            codes_old = ",".join(old_side.codes) if old_side else ""
            codes_new = ",".join(new_side.codes) if new_side else ""
            return "invalid under both schedules", f"old: [{codes_old}]; new: [{codes_new}]"
        codes = ",".join(invalid_side.codes) if invalid_side else ""
        where = "new" if status == STATUS_VALID_OLD_ONLY else "old"
        return f"invalid under {where} schedule", f"rule codes: {codes}"
    return "", ""


def _ambiguity(old: Schedule, new: Schedule, old_trip_ids: list[str], new_trip_ids: list[str], diff: ScheduleDiff | None) -> bool:
    if diff is None:
        return False
    ambiguous_old = set(diff.ambiguous_old_ids) | set(diff.duplicate_semantic_old_ids)
    ambiguous_new = set(diff.ambiguous_new_ids) | set(diff.duplicate_semantic_new_ids)
    for trip_id in old_trip_ids:
        if trip_id in ambiguous_old:
            return True
    for trip_id in new_trip_ids:
        if trip_id in ambiguous_new:
            return True
    # Same static trip ID may not exist in one of the schedules; also flag when its semantic
    # definition is duplicated in either feed.
    for trip_id in set(old_trip_ids) | set(new_trip_ids):
        if trip_id in ambiguous_new:
            return True
    return False


def _entity_trip_ids(entity: Any, entity_type: str) -> tuple[list[str], list[str]]:
    old_ids: list[str] = []
    new_ids: list[str] = []
    if entity_type == "trip_update":
        ref = trip_ref(entity.trip_update.trip)
        if ref.trip_id:
            old_ids.append(ref.trip_id)
            new_ids.append(ref.trip_id)
    elif entity_type == "alert":
        for selector in entity.alert.informed_entity:
            if selector.HasField("trip") and selector.trip.HasField("trip_id") and selector.trip.trip_id.strip():
                tid = selector.trip.trip_id.strip()
                old_ids.append(tid)
                new_ids.append(tid)
    elif entity_type == "vehicle":
        if entity.vehicle.HasField("trip") and entity.vehicle.trip.HasField("trip_id") and entity.vehicle.trip.trip_id.strip():
            tid = entity.vehicle.trip.trip_id.strip()
            old_ids.append(tid)
            new_ids.append(tid)
    return old_ids, new_ids


def evaluate_entity(
    entity: Any,
    old: Schedule,
    new: Schedule,
    *,
    explicit_service_date: dt.date | None = None,
    header_timestamp: int | None = None,
    diff: ScheduleDiff | None = None,
) -> EntityEvaluation:
    entity_id = entity.id or ""
    entity_type = _entity_entity_type(entity)
    if entity_type not in {"trip_update", "alert", "vehicle"}:
        return EntityEvaluation(
            entity_id=entity_id,
            entity_type=entity_type,
            status=STATUS_UNSUPPORTED,
            summary=f"unsupported entity type {entity_type}",
            detail="tripswap evaluates trip_update, alert and vehicle entities",
        )

    default_dates: dict[str, dt.date | None] = {}
    for schedule in (old, new):
        if explicit_service_date is not None:
            default_dates[schedule.label] = explicit_service_date
        elif header_timestamp:
            default_dates[schedule.label] = timestamp_to_local_date(header_timestamp, schedule.timezone)
        else:
            default_dates[schedule.label] = None

    builder = {
        "trip_update": _build_trip_update_side,
        "alert": _build_alert_side,
        "vehicle": _build_vehicle_side,
    }[entity_type]
    old_side = builder(old, entity, default_dates[old.label])
    new_side = builder(new, entity, default_dates[new.label])

    if old_side.valid and new_side.valid:
        if old_side.effect_key != new_side.effect_key:
            status = STATUS_SILENT_RETARGET
        else:
            status = STATUS_EQUIVALENT
    elif old_side.valid and not new_side.valid:
        status = STATUS_VALID_OLD_ONLY
    elif new_side.valid and not old_side.valid:
        status = STATUS_VALID_NEW_ONLY
    else:
        status = STATUS_INVALID_BOTH

    calendar_mismatch = bool(
        status == STATUS_EQUIVALENT
        and old_side.full_fingerprint
        and new_side.full_fingerprint
        and old_side.full_fingerprint != new_side.full_fingerprint
    )
    old_ids, new_ids = _entity_trip_ids(entity, entity_type)
    ambiguous = _ambiguity(old, new, old_ids, new_ids, diff) if status != STATUS_UNSUPPORTED else False
    flags = _change_flags(old_side, new_side)
    delta = _departure_delta(old_side, new_side)
    summary, detail = _build_summary(old_side, new_side, status)
    service_date = old_side.service_date or new_side.service_date
    return EntityEvaluation(
        entity_id=entity_id,
        entity_type=entity_type,
        status=status,
        trip_ids=list(dict.fromkeys(old_side.trip_ids + new_side.trip_ids)),
        schedule_relationship=old_side.schedule_relationship or new_side.schedule_relationship,
        service_date=service_date,
        old=old_side,
        new=new_side,
        ambiguous_match=ambiguous,
        calendar_mismatch=calendar_mismatch,
        change_flags=flags if status == STATUS_SILENT_RETARGET else [],
        departure_delta_seconds=delta,
        summary=summary,
        detail=detail,
    )


def feed_version_relation(
    header: Any, old_version: str, new_version: str
) -> tuple[str, dict[str, Any]]:
    header_version = (
        header.feed_version.strip() if header.HasField("feed_version") and header.feed_version.strip() else ""
    )
    old_match = bool(old_version) and header_version == old_version
    new_match = bool(new_version) and header_version == new_version
    if not header_version:
        relation = "absent"
    elif old_match and new_match:
        relation = "matches_both"
    elif old_match:
        relation = "matches_old_only"
    elif new_match:
        relation = "matches_new_only"
    else:
        relation = "matches_neither"
    info = {
        "header_feed_version": header_version or None,
        "old_feed_version": old_version or None,
        "new_feed_version": new_version or None,
        "schedules_share_feed_version": bool(old_version and old_version == new_version),
        "relation": relation,
    }
    return relation, info


def _aggregate_message_status(entities: list[EntityEvaluation]) -> str:
    supported = [e for e in entities if e.status != STATUS_UNSUPPORTED]
    if not entities:
        return "EMPTY"
    if not supported:
        return STATUS_UNSUPPORTED
    statuses = [e.status for e in supported]
    if STATUS_SILENT_RETARGET in statuses:
        return STATUS_SILENT_RETARGET
    if STATUS_VALID_OLD_ONLY in statuses:
        return STATUS_VALID_OLD_ONLY
    if STATUS_VALID_NEW_ONLY in statuses:
        return STATUS_VALID_NEW_ONLY
    if all(status == STATUS_INVALID_BOTH for status in statuses):
        return STATUS_INVALID_BOTH
    return STATUS_EQUIVALENT


def evaluate_feed(
    message: Any,
    old: Schedule,
    new: Schedule,
    *,
    service_date: str | dt.date | None = None,
    diff: ScheduleDiff | None = None,
    source_name: str = "",
) -> FeedEvaluation:
    """Evaluate a FeedMessage (or raw protobuf bytes) against the old and new schedules."""
    explicit_date = _parse_optional_iso_date(service_date)
    base = FeedEvaluation(
        old_label=old.label,
        new_label=new.label,
        old_digest=old.digest,
        new_digest=new.digest,
        old_variant_digest=old.variant_digest,
        new_variant_digest=new.variant_digest,
        old_feed_version=old.feed_version(),
        new_feed_version=new.feed_version(),
        explicit_service_date=explicit_date,
    )
    raw_bytes: bytes | None = None
    if isinstance(message, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(message)
        base.message_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        base.message_size = len(raw_bytes)
        try:
            feed = decode_feed_message(raw_bytes)
        except RtError as exc:
            base.parse_error = str(exc)
            base.message_status = "DECODE_ERROR"
            return base
    else:
        feed = message
        raw_bytes = feed.SerializeToString()
        base.message_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        base.message_size = len(raw_bytes)

    header = feed.header
    header_info: dict[str, Any] = {
        "gtfs_realtime_version": header.gtfs_realtime_version if header.HasField("gtfs_realtime_version") else "",
        "incrementality": int(header.incrementality) if header.HasField("incrementality") else None,
        "timestamp": int(header.timestamp) if header.HasField("timestamp") else None,
        "feed_version": header.feed_version if header.HasField("feed_version") and header.feed_version else None,
    }
    base.header = header_info
    header_warnings: list[str] = []
    version = header_info["gtfs_realtime_version"]
    if not version:
        header_warnings.append("E038_INVALID_HEADER_VERSION: header.gtfs_realtime_version is missing")
    elif version not in {"1.0", "2.0"}:
        header_warnings.append(f"E038_INVALID_HEADER_VERSION: unsupported version {version!r}")
    if version == "2.0":
        if not header.HasField("timestamp") or header.timestamp == 0:
            header_warnings.append("E048_HEADER_TIMESTAMP_MISSING: header.timestamp is not populated")
        if not header.HasField("incrementality"):
            header_warnings.append("E049_HEADER_INCREMENTALITY_MISSING: header.incrementality is not populated")
        if header.HasField("incrementality") and int(header.incrementality) == 1:
            header_warnings.append("W_DIFFERENTIAL_UNSUPPORTED: DIFFERENTIAL incrementality is evaluated statelessly")
    base.header_warnings = header_warnings
    header_timestamp = header_info["timestamp"] if header_info["timestamp"] and header_info["timestamp"] > 0 else None

    relation, fv_info = feed_version_relation(header, base.old_feed_version, base.new_feed_version)
    base.feed_version_relation = relation
    base.header["feed_version"] = fv_info

    if diff is None and any(_entity_entity_type(entity) in {"trip_update", "alert", "vehicle"} for entity in feed.entity):
        diff = compare_schedules(old, new)
    base.source_name = source_name

    for entity in feed.entity:
        evaluation = evaluate_entity(
            entity,
            old,
            new,
            explicit_service_date=explicit_date,
            header_timestamp=header_timestamp,
            diff=diff,
        )
        base.entities.append(evaluation)

    base.message_status = _aggregate_message_status(base.entities)
    return base
