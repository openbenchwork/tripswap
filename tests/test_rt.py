from __future__ import annotations

import pytest
from google.transit import gtfs_realtime_pb2 as rt

from tripswap.errors import RtError
from tripswap.rt import (
    build_feed_message,
    decode_feed_message,
    generate_trip_update,
    load_rt_file,
    stu_sr_name,
    trip_sr_name,
)


def test_build_and_roundtrip_trip_update():
    spec = {
        "header": {"gtfs_realtime_version": "2.0", "timestamp": 1793599200, "feed_version": "v-old", "incrementality": "FULL_DATASET"},
        "entities": [
            {
                "id": "e1",
                "trip_update": {
                    "trip": {"trip_id": "t1", "route_id": "R1", "direction_id": 1, "start_date": "20261102", "start_time": "07:00:00", "schedule_relationship": "SCHEDULED"},
                    "delay": 120,
                    "stop_time_updates": [
                        {"stop_sequence": 2, "stop_id": "S2", "arrival_delay": 300, "departure_delay": 360},
                        {"stop_sequence": 3, "schedule_relationship": "SKIPPED"},
                    ],
                },
            }
        ],
    }
    message = build_feed_message(spec)
    raw = message.SerializeToString()
    assert raw[:1] == b"\x0a"  # protobuf field 1 (header), wire type 2
    decoded = decode_feed_message(raw)
    assert decoded.header.gtfs_realtime_version == "2.0"
    assert decoded.header.HasField("feed_version") and decoded.header.feed_version == "v-old"
    assert decoded.header.timestamp == 1793599200
    entity = decoded.entity[0]
    assert entity.id == "e1"
    assert entity.trip_update.trip.trip_id == "t1"
    assert entity.trip_update.trip.direction_id == 1
    assert entity.trip_update.trip.schedule_relationship == rt.TripDescriptor.SCHEDULED
    assert entity.trip_update.delay == 120
    stu = entity.trip_update.stop_time_update[0]
    assert stu.stop_sequence == 2 and stu.stop_id == "S2"
    assert stu.arrival.delay == 300 and stu.departure.delay == 360
    second = entity.trip_update.stop_time_update[1]
    assert second.schedule_relationship == rt.TripUpdate.StopTimeUpdate.SKIPPED
    assert not second.HasField("arrival")


def test_build_alert_and_vehicle_roundtrip():
    spec = {
        "header": {"gtfs_realtime_version": "2.0", "timestamp": 1793599200},
        "entities": [
            {
                "id": "a1",
                "alert": {
                    "informed_entities": [{"trip": {"trip_id": "t1"}, "route_id": "R1", "stop_id": "S2"}],
                    "header_text": "Detour",
                    "description_text": "Use alternate stop",
                    "cause": 2,
                    "effect": 4,
                    "active_periods": [{"start": 1793599200, "end": 1793602800}],
                },
            },
            {
                "id": "v1",
                "vehicle": {
                    "trip": {"trip_id": "t1", "start_date": "20261102", "schedule_relationship": "SCHEDULED"},
                    "stop_id": "S2",
                    "current_stop_sequence": 2,
                    "timestamp": 1793599200,
                    "position": {"latitude": 42.3, "longitude": -71.1, "bearing": 90.0, "speed": 5.5},
                    "current_status": 1,
                },
            },
        ],
    }
    raw = build_feed_message(spec).SerializeToString()
    decoded = decode_feed_message(raw)
    alert = decoded.entity[0].alert
    assert alert.informed_entity[0].trip.trip_id == "t1"
    assert alert.informed_entity[0].route_id == "R1"
    assert alert.header_text.translation[0].text == "Detour"
    assert alert.cause == 2 and alert.effect == 4
    assert alert.active_period[0].end == 1793602800
    vehicle = decoded.entity[1].vehicle
    assert vehicle.trip.trip_id == "t1"
    assert vehicle.current_stop_sequence == 2
    assert vehicle.position.latitude == pytest.approx(42.3)
    assert vehicle.current_status == 1


def test_enum_names_match_bindings():
    assert rt.TripDescriptor.CANCELED == 3
    assert trip_sr_name(rt.TripDescriptor.CANCELED) == "CANCELED"
    assert trip_sr_name(rt.TripDescriptor.DUPLICATED) == "DUPLICATED"
    assert trip_sr_name(rt.TripDescriptor.ADDED) == "ADDED"
    assert trip_sr_name(999) == "UNKNOWN_999"
    assert stu_sr_name(rt.TripUpdate.StopTimeUpdate.SKIPPED) == "SKIPPED"
    assert stu_sr_name(rt.TripUpdate.StopTimeUpdate.NO_DATA) == "NO_DATA"


def test_generate_trip_update_variants():
    cancel = generate_trip_update("cancel", "t1", timestamp=1793599200, feed_version="v1")
    tu = cancel.entity[0].trip_update
    assert tu.trip.schedule_relationship == rt.TripDescriptor.CANCELED
    assert len(tu.stop_time_update) == 0
    assert cancel.header.feed_version == "v1"

    delay = generate_trip_update("delay", "t1", stop_sequence=2, delay=450, start_date="20261102")
    stu = delay.entity[0].trip_update.stop_time_update[0]
    assert stu.stop_sequence == 2 and stu.arrival.delay == 450 and stu.departure.delay == 450
    assert delay.entity[0].trip_update.trip.start_date == "20261102"

    skip = generate_trip_update("skip", "t1", stop_id="S2")
    stu = skip.entity[0].trip_update.stop_time_update[0]
    assert stu.stop_id == "S2"
    assert stu.schedule_relationship == rt.TripUpdate.StopTimeUpdate.SKIPPED
    assert not stu.HasField("arrival")

    with pytest.raises(RtError):
        generate_trip_update("delay", "t1")
    with pytest.raises(RtError):
        generate_trip_update("fly", "t1")


def test_decode_errors_and_file_loading(tmp_path):
    bad = decode_feed_message(b"")  # empty protobuf is a valid default FeedMessage
    assert len(bad.entity) == 0
    with pytest.raises(RtError):
        decode_feed_message(b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff")
    with pytest.raises(RtError):
        load_rt_file(tmp_path / "missing.pb")
    path = tmp_path / "good.pb"
    path.write_bytes(generate_trip_update("cancel", "t1").SerializeToString())
    loaded = load_rt_file(path)
    assert loaded.entity[0].trip_update.trip.trip_id == "t1"
    with pytest.raises(RtError):
        build_feed_message({"entities": [{"id": "x"}]})
    with pytest.raises(RtError):
        build_feed_message({"entities": [{"id": "x", "trip_update": {"trip": {"trip_id": "t1", "schedule_relationship": "NOPE"}}}]})
