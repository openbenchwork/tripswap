"""GTFS-Realtime protobuf construction, decoding, and small synthetic update helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as rt

from .errors import RtError

TRIP_SR = rt.TripDescriptor.ScheduleRelationship
STU_SR = rt.TripUpdate.StopTimeUpdate.ScheduleRelationship

TRIP_SR_NAMES: dict[int, str] = {value.number: value.name for value in TRIP_SR.DESCRIPTOR.values}
TRIP_SR_BY_NAME: dict[str, int] = {name: number for number, name in TRIP_SR_NAMES.items()}
STU_SR_NAMES: dict[int, str] = {value.number: value.name for value in STU_SR.DESCRIPTOR.values}
STU_SR_BY_NAME: dict[str, int] = {name: number for number, name in STU_SR_NAMES.items()}


def trip_sr_name(number: int) -> str:
    return TRIP_SR_NAMES.get(number, f"UNKNOWN_{number}")


def stu_sr_name(number: int) -> str:
    return STU_SR_NAMES.get(number, f"UNKNOWN_{number}")


def _parse_sr(value: Any, by_name: dict[str, int], default: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, int):
        return value
    name = str(value).strip().upper()
    if name not in by_name:
        raise RtError(f"unknown schedule_relationship {value!r}; expected one of {sorted(by_name)}")
    return by_name[name]


def _fill_trip_descriptor(desc: rt.TripDescriptor, spec: dict[str, Any]) -> None:
    if spec.get("trip_id") is not None and spec.get("trip_id") != "":
        desc.trip_id = str(spec["trip_id"])
    if spec.get("route_id") is not None and spec.get("route_id") != "":
        desc.route_id = str(spec["route_id"])
    if spec.get("direction_id") is not None and spec.get("direction_id") != "":
        desc.direction_id = int(spec["direction_id"])
    if spec.get("start_time") is not None and spec.get("start_time") != "":
        desc.start_time = str(spec["start_time"])
    if spec.get("start_date") is not None and spec.get("start_date") != "":
        desc.start_date = str(spec["start_date"])
    if spec.get("schedule_relationship") is not None:
        desc.schedule_relationship = _parse_sr(spec["schedule_relationship"], TRIP_SR_BY_NAME, TRIP_SR.SCHEDULED)


def _fill_stop_time_event(event: rt.TripUpdate.StopTimeEvent, spec: dict[str, Any], prefix: str) -> None:
    delay_key = f"{prefix}_delay"
    time_key = f"{prefix}_time"
    uncertainty_key = f"{prefix}_uncertainty"
    scheduled_key = f"{prefix}_scheduled_time"
    if spec.get(delay_key) is not None:
        event.delay = int(spec[delay_key])
    if spec.get(time_key) is not None:
        event.time = int(spec[time_key])
    if spec.get(uncertainty_key) is not None:
        event.uncertainty = int(spec[uncertainty_key])
    if spec.get(scheduled_key) is not None:
        event.scheduled_time = int(spec[scheduled_key])


def _fill_stop_time_update(stu: rt.TripUpdate.StopTimeUpdate, spec: dict[str, Any]) -> None:
    if spec.get("stop_sequence") is not None and spec.get("stop_sequence") != "":
        stu.stop_sequence = int(spec["stop_sequence"])
    if spec.get("stop_id") is not None and spec.get("stop_id") != "":
        stu.stop_id = str(spec["stop_id"])
    if spec.get("schedule_relationship") is not None:
        stu.schedule_relationship = _parse_sr(spec["schedule_relationship"], STU_SR_BY_NAME, STU_SR.SCHEDULED)
    if any(
        spec.get(key) is not None
        for key in ("arrival_delay", "arrival_time", "arrival_uncertainty", "arrival_scheduled_time")
    ):
        _fill_stop_time_event(stu.arrival, spec, "arrival")
    if any(
        spec.get(key) is not None
        for key in ("departure_delay", "departure_time", "departure_uncertainty", "departure_scheduled_time")
    ):
        _fill_stop_time_event(stu.departure, spec, "departure")


def _fill_translated_string(target: Any, text: str, language: str = "en") -> None:
    translation = target.translation.add()
    translation.text = text
    translation.language = language


def build_feed_message(spec: dict[str, Any]) -> rt.FeedMessage:
    """Build a FeedMessage from the JSON-friendly fixture/generator specification."""
    message = rt.FeedMessage()
    header_spec = spec.get("header", {}) or {}
    message.header.gtfs_realtime_version = str(header_spec.get("gtfs_realtime_version", "2.0"))
    incrementality = str(header_spec.get("incrementality", "FULL_DATASET")).upper()
    if incrementality not in {"FULL_DATASET", "DIFFERENTIAL"}:
        raise RtError(f"unknown incrementality {incrementality!r}")
    message.header.incrementality = (
        rt.FeedHeader.FULL_DATASET if incrementality == "FULL_DATASET" else rt.FeedHeader.DIFFERENTIAL
    )
    if header_spec.get("timestamp") is not None:
        message.header.timestamp = int(header_spec["timestamp"])
    if header_spec.get("feed_version") is not None and header_spec.get("feed_version") != "":
        message.header.feed_version = str(header_spec["feed_version"])

    for index, entity_spec in enumerate(spec.get("entities", []) or []):
        entity = message.entity.add()
        entity.id = str(entity_spec.get("id", f"entity-{index + 1}"))
        if entity_spec.get("is_deleted") is not None:
            entity.is_deleted = bool(entity_spec["is_deleted"])
        if "trip_update" in entity_spec and entity_spec["trip_update"] is not None:
            tu_spec = entity_spec["trip_update"]
            update = entity.trip_update
            _fill_trip_descriptor(update.trip, tu_spec.get("trip", {}) or {})
            if tu_spec.get("timestamp") is not None:
                update.timestamp = int(tu_spec["timestamp"])
            if tu_spec.get("delay") is not None:
                update.delay = int(tu_spec["delay"])
            for stu_spec in tu_spec.get("stop_time_updates", []) or []:
                _fill_stop_time_update(update.stop_time_update.add(), stu_spec)
        elif "alert" in entity_spec and entity_spec["alert"] is not None:
            alert_spec = entity_spec["alert"]
            alert = entity.alert
            for selector_spec in alert_spec.get("informed_entities", []) or []:
                selector = alert.informed_entity.add()
                if selector_spec.get("trip") is not None:
                    _fill_trip_descriptor(selector.trip, selector_spec["trip"])
                for key in ("agency_id", "route_id", "stop_id"):
                    if selector_spec.get(key) is not None and selector_spec.get(key) != "":
                        setattr(selector, key, str(selector_spec[key]))
                if selector_spec.get("direction_id") is not None and selector_spec.get("direction_id") != "":
                    selector.direction_id = int(selector_spec["direction_id"])
                if selector_spec.get("route_type") is not None and selector_spec.get("route_type") != "":
                    selector.route_type = int(selector_spec["route_type"])
            for key in ("cause", "effect", "severity_level"):
                if alert_spec.get(key) is not None:
                    setattr(alert, key, int(alert_spec[key]))
            header_text = alert_spec.get("header_text")
            if header_text:
                _fill_translated_string(alert.header_text, str(header_text))
            description_text = alert_spec.get("description_text")
            if description_text:
                _fill_translated_string(alert.description_text, str(description_text))
            for period_spec in alert_spec.get("active_periods", []) or []:
                period = alert.active_period.add()
                if period_spec.get("start") is not None:
                    period.start = int(period_spec["start"])
                if period_spec.get("end") is not None:
                    period.end = int(period_spec["end"])
        elif "vehicle" in entity_spec and entity_spec["vehicle"] is not None:
            vehicle_spec = entity_spec["vehicle"]
            vehicle = entity.vehicle
            if vehicle_spec.get("trip") is not None:
                _fill_trip_descriptor(vehicle.trip, vehicle_spec["trip"])
            for key in ("stop_id",):
                if vehicle_spec.get(key) is not None and vehicle_spec.get(key) != "":
                    setattr(vehicle, key, str(vehicle_spec[key]))
            for key in ("current_stop_sequence", "timestamp"):
                if vehicle_spec.get(key) is not None:
                    setattr(vehicle, key, int(vehicle_spec[key]))
            position_spec = vehicle_spec.get("position")
            if position_spec:
                for key in ("latitude", "longitude", "bearing", "odometer", "speed"):
                    if position_spec.get(key) is not None:
                        setattr(vehicle.position, key, float(position_spec[key]))
            if vehicle_spec.get("current_status") is not None:
                vehicle.current_status = int(vehicle_spec["current_status"])
        else:
            raise RtError(f"entity {entity.id!r} has no supported payload (trip_update/alert/vehicle)")
    return message


def encode_feed_message(message: rt.FeedMessage) -> bytes:
    return message.SerializeToString()


def decode_feed_message(data: bytes) -> rt.FeedMessage:
    message = rt.FeedMessage()
    try:
        message.ParseFromString(data)
    except DecodeError as exc:
        raise RtError(f"invalid GTFS-Realtime protobuf: {exc}") from exc
    return message


def load_rt_file(path: str | Path) -> rt.FeedMessage:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise RtError(f"cannot read GTFS-Realtime file {path}: {exc}") from exc
    return decode_feed_message(data)


def _make_header(
    message: rt.FeedMessage,
    *,
    feed_version: str | None = None,
    timestamp: int | None = None,
    incrementality: str = "FULL_DATASET",
) -> None:
    message.header.gtfs_realtime_version = "2.0"
    message.header.incrementality = (
        rt.FeedHeader.FULL_DATASET if incrementality == "FULL_DATASET" else rt.FeedHeader.DIFFERENTIAL
    )
    if timestamp is not None:
        message.header.timestamp = int(timestamp)
    if feed_version is not None and feed_version != "":
        message.header.feed_version = feed_version


def generate_trip_update(
    kind: str,
    trip_id: str | None = None,
    *,
    route_id: str | None = None,
    direction_id: int | None = None,
    start_date: str | None = None,
    start_time: str | None = None,
    stop_sequence: int | None = None,
    stop_id: str | None = None,
    delay: int = 300,
    feed_version: str | None = None,
    timestamp: int | None = None,
    entity_id: str = "tripswap-1",
) -> rt.FeedMessage:
    """Create a small synthetic TripUpdate message (``cancel``, ``delay``, or ``skip``)."""
    kind = kind.lower()
    if kind not in {"cancel", "delay", "skip"}:
        raise RtError(f"unknown update kind {kind!r}; expected cancel, delay, or skip")
    spec_trip: dict[str, Any] = {}
    if trip_id is not None:
        spec_trip["trip_id"] = trip_id
    if route_id is not None:
        spec_trip["route_id"] = route_id
    if direction_id is not None:
        spec_trip["direction_id"] = direction_id
    if start_date is not None:
        spec_trip["start_date"] = start_date
    if start_time is not None:
        spec_trip["start_time"] = start_time

    tu_spec: dict[str, Any] = {"trip": dict(spec_trip)}
    if kind == "cancel":
        tu_spec["trip"]["schedule_relationship"] = "CANCELED"
    elif kind == "delay":
        if stop_sequence is None and stop_id is None:
            raise RtError("delay update requires stop_sequence or stop_id")
        stu: dict[str, Any] = {"arrival_delay": delay, "departure_delay": delay}
        if stop_sequence is not None:
            stu["stop_sequence"] = stop_sequence
        if stop_id is not None:
            stu["stop_id"] = stop_id
        tu_spec["stop_time_updates"] = [stu]
    else:  # skip
        if stop_sequence is None and stop_id is None:
            raise RtError("skip update requires stop_sequence or stop_id")
        stu = {"schedule_relationship": "SKIPPED"}
        if stop_sequence is not None:
            stu["stop_sequence"] = stop_sequence
        if stop_id is not None:
            stu["stop_id"] = stop_id
        tu_spec["stop_time_updates"] = [stu]

    spec: dict[str, Any] = {
        "header": {"gtfs_realtime_version": "2.0", "incrementality": "FULL_DATASET"},
        "entities": [{"id": entity_id, "trip_update": tu_spec}],
    }
    if timestamp is not None:
        spec["header"]["timestamp"] = timestamp
    if feed_version is not None and feed_version != "":
        spec["header"]["feed_version"] = feed_version
    return build_feed_message(spec)
