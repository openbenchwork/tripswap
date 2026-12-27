from __future__ import annotations

import datetime as dt
import hashlib

from conftest import make_tables, trip

from tripswap.evaluate import (
    STATUS_EQUIVALENT,
    STATUS_INVALID_BOTH,
    STATUS_SILENT_RETARGET,
    STATUS_UNSUPPORTED,
    STATUS_VALID_NEW_ONLY,
    STATUS_VALID_OLD_ONLY,
    evaluate_feed,
)
from tripswap.gtfs import Schedule
from tripswap.rt import build_feed_message, generate_trip_update

MONDAY = "2026-11-02"


def _eval(old_tables, new_tables, spec_or_message, service_date=None, diff=None):
    old = old_tables if isinstance(old_tables, Schedule) else Schedule.from_tables(old_tables, label="old")
    new = new_tables if isinstance(new_tables, Schedule) else Schedule.from_tables(new_tables, label="new")
    try:
        message = spec_or_message
        if isinstance(spec_or_message, dict):
            message = build_feed_message(spec_or_message)
        return evaluate_feed(message, old, new, service_date=service_date, diff=diff)
    finally:
        if old is not old_tables:
            old.close()
        if new is not new_tables:
            new.close()


def _identical_pair(times=None, *, version="v1"):
    kwargs = {"times": times} if times is not None else {}
    tables = make_tables([trip("t1", "07:00:00", **kwargs)], feed_version=version)
    return tables, make_tables([trip("t1", "07:00:00", **kwargs)], feed_version=version)


def _spec(trip_spec, *, stop_updates=None, sr=None, header=None, extra_entities=None, alert=None, vehicle=None):
    if alert is not None:
        entity = {"id": "a1", "alert": alert}
    elif vehicle is not None:
        entity = {"id": "v1", "vehicle": vehicle}
    else:
        tu_trip = dict(trip_spec)
        if sr is not None:
            tu_trip["schedule_relationship"] = sr
        tu = {"trip": tu_trip}
        if stop_updates is not None:
            tu["stop_time_updates"] = stop_updates
        entity = {"id": "e1", "trip_update": tu}
    entities = [entity] + (extra_entities or [])
    return {"header": header or {"gtfs_realtime_version": "2.0", "timestamp": 1793599200, "incrementality": "FULL_DATASET"}, "entities": entities}


def test_swapped_cancel_silent_retarget_details(swapped_schedules):
    old, new = swapped_schedules
    message = generate_trip_update("cancel", "t1", feed_version="old-1", timestamp=1793599200)
    evaluation = evaluate_feed(message, old, new, service_date=MONDAY)
    assert evaluation.message_status == STATUS_SILENT_RETARGET
    assert evaluation.feed_version_relation == "matches_old_only"
    assert evaluation.header["feed_version"]["schedules_share_feed_version"] is False
    entity = evaluation.entities[0]
    assert entity.valid_old and entity.valid_new
    assert entity.ambiguous_match is False
    assert entity.calendar_mismatch is False
    assert entity.service_date == dt.date(2026, 11, 2)
    assert entity.departure_delta_seconds == 3600
    assert "first_departure_changed" in entity.change_flags
    assert "07:00:00 -> 08:00:00" in entity.summary
    payload = evaluation.to_dict()
    assert payload["counts"]["SILENT_RETARGET"] == 1
    assert payload["entities"][0]["old"]["journey"]["first_departure"] == "07:00:00"
    assert payload["entities"][0]["new"]["journey"]["first_departure"] == "08:00:00"


def test_raw_bytes_decode_error_empty_and_unsupported(swapped_schedules):
    old, new = swapped_schedules
    message = generate_trip_update("cancel", "t1", start_date="20261102")
    raw = message.SerializeToString()
    from_bytes = evaluate_feed(raw, old, new)
    from_message = evaluate_feed(message, old, new)
    assert from_bytes.message_status == from_message.message_status == STATUS_SILENT_RETARGET
    assert from_bytes.message_sha256 == hashlib.sha256(raw).hexdigest()

    corrupt = evaluate_feed(b"\xff\xff\xff\xff\xff\xff", old, new)
    assert corrupt.message_status == "DECODE_ERROR"
    assert corrupt.parse_error and "invalid GTFS-Realtime protobuf" in corrupt.parse_error

    empty = evaluate_feed(build_feed_message({"header": {"gtfs_realtime_version": "2.0"}, "entities": []}), old, new)
    assert empty.message_status == "EMPTY"
    assert empty.counts()["SILENT_RETARGET"] == 0

    from google.transit import gtfs_realtime_pb2 as rt

    unsupported_msg = rt.FeedMessage()
    unsupported_msg.header.gtfs_realtime_version = "2.0"
    unsupported_msg.entity.add().id = "bare"
    unsupported = evaluate_feed(unsupported_msg, old, new)
    assert unsupported.entities[0].status == STATUS_UNSUPPORTED
    assert unsupported.message_status == STATUS_UNSUPPORTED


def test_validity_rule_codes_on_identical_pair():
    old_t, new_t = _identical_pair()
    cases = [
        ("unknown trip", _spec({"trip_id": "nope"}, sr="CANCELED"), "E003_TRIP_NOT_FOUND"),
        ("wrong route", _spec({"trip_id": "t1", "route_id": "R9"}, sr="CANCELED"), "E004_ROUTE_NOT_FOUND"),
        ("direction mismatch", _spec({"trip_id": "t1", "direction_id": 1}, sr="CANCELED"), "E024_DIRECTION_MISMATCH"),
        ("bad start_date", _spec({"trip_id": "t1", "start_date": "2026-11-02"}, sr="CANCELED"), "E021_INVALID_START_DATE"),
        ("inactive start_date", _spec({"trip_id": "t1", "start_date": "20261031"}, sr="CANCELED"), "TS001_SERVICE_DATE_NOT_ACTIVE"),
        ("bad start_time", _spec({"trip_id": "t1", "start_time": "7:0:00"}, sr="CANCELED"), "E020_INVALID_START_TIME"),
        ("start_time mismatch", _spec({"trip_id": "t1", "start_time": "07:01:00"}, sr="CANCELED"), "E023_START_TIME_MISMATCH"),
        ("scheduled without stus", _spec({"trip_id": "t1"}), "E041_NO_STOP_TIME_UPDATES"),
        ("stu without stop ref", _spec({"trip_id": "t1"}, stop_updates=[{"arrival_delay": 60}]), "E040_STU_NO_STOP_REF"),
        ("unknown sequence", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 9, "arrival_delay": 60}]), "E051_STU_UNKNOWN_SEQUENCE"),
        ("unknown stop", _spec({"trip_id": "t1"}, stop_updates=[{"stop_id": "ZZ", "arrival_delay": 60}]), "E011_STU_UNKNOWN_STOP"),
        ("sequence stop mismatch", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "stop_id": "S3", "arrival_delay": 60}]), "E045_STU_STOP_SEQUENCE_MISMATCH"),
        ("duplicate sequence", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "arrival_delay": 60}, {"stop_sequence": 2, "departure_delay": 60}]), "E036_DUPLICATE_STOP_SEQUENCE"),
        ("decreasing sequence", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 3, "arrival_delay": 60}, {"stop_sequence": 2, "departure_delay": 60}]), "E002_STU_NOT_SORTED"),
        ("scheduled stu no events", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2}]), "E043_STU_MISSING_EVENTS"),
        ("no_data with events", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "schedule_relationship": "NO_DATA", "arrival_delay": 60}]), "E042_NO_DATA_WITH_EVENTS"),
        ("event without delay/time", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "arrival_uncertainty": 5}]), "E044_STU_EVENT_MISSING_DELAY_OR_TIME"),
        ("departure before arrival", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "arrival_time": 1793599200, "departure_time": 1793599100}]), "E025_DEPARTURE_BEFORE_ARRIVAL"),
        ("added existing trip", _spec({"trip_id": "t1", "route_id": "R1"}, sr="ADDED", stop_updates=[{"stop_sequence": 1, "stop_id": "S1", "arrival_time": 1793599200, "departure_time": 1793599200}]), "E016_ADDED_TRIP_EXISTS"),
        ("unscheduled stu without trip unscheduled", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "schedule_relationship": "UNSCHEDULED", "arrival_delay": 60}]), "E013_STU_UNSCHEDULED_REQUIRES_TRIP_UNSCHEDULED"),
        ("negative event time", _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 2, "arrival_time": -5}]), "E001_NOT_POSIX_TIME"),
    ]
    for name, spec, expected_code in cases:
        evaluation = _eval(old_t, new_t, spec)
        assert evaluation.message_status == STATUS_INVALID_BOTH, name
        entity = evaluation.entities[0]
        if expected_code is not None:
            assert expected_code in entity.old.codes, (name, entity.old.codes)
            assert expected_code in entity.new.codes, (name, entity.new.codes)
        else:
            assert entity.old.valid and entity.new.valid, name


def test_stop_not_in_trip_and_repeated_stop_needs_sequence():
    old_t = make_tables([trip("t1", stops=("S1", "S2", "S3"))], extra_stops=["S9"])
    new_t = make_tables([trip("t1", stops=("S1", "S2", "S3"))], extra_stops=["S9"])
    evaluation = _eval(old_t, new_t, _spec({"trip_id": "t1"}, stop_updates=[{"stop_id": "S9", "arrival_delay": 60}]))
    assert evaluation.message_status == STATUS_INVALID_BOTH
    assert "E045_STU_STOP_NOT_IN_TRIP" in evaluation.entities[0].old.codes

    loop_t = make_tables([trip("t1", stops=("S1", "S2", "S1"), times=["07:00:00", "07:10:00", "07:20:00"])])
    evaluation = _eval(loop_t, loop_t, _spec({"trip_id": "t1"}, stop_updates=[{"stop_id": "S1", "arrival_delay": 60}]))
    assert evaluation.message_status == STATUS_INVALID_BOTH
    assert "E009_STOP_REPEATED_NEEDS_SEQUENCE" in evaluation.entities[0].old.codes
    # With stop_sequence, the repeated stop is unambiguous.
    ok = _eval(loop_t, loop_t, _spec({"trip_id": "t1"}, stop_updates=[{"stop_sequence": 3, "stop_id": "S1", "arrival_delay": 60}]))
    assert ok.message_status == STATUS_EQUIVALENT


def test_route_mismatch_with_known_route():
    old_t = make_tables([trip("t1", route="R1"), trip("t2", route="R2")], extra_routes=["R2"])
    new_t = make_tables([trip("t1", route="R1"), trip("t2", route="R2")], extra_routes=["R2"])
    evaluation = _eval(old_t, new_t, _spec({"trip_id": "t1", "route_id": "R2"}, sr="CANCELED"))
    assert evaluation.message_status == STATUS_INVALID_BOTH
    assert "E035_TRIP_ROUTE_MISMATCH" in evaluation.entities[0].old.codes


def test_valid_old_only_and_valid_new_only(swapped_schedules):
    old, new = swapped_schedules
    full_old = generate_trip_update(
        "cancel", "t1", route_id="R1", direction_id=0, start_date="20261102", start_time="07:00:00", timestamp=1793599200
    )
    evaluation = evaluate_feed(full_old, old, new)
    assert evaluation.message_status == STATUS_VALID_OLD_ONLY
    entity = evaluation.entities[0]
    assert entity.valid_old and not entity.valid_new
    assert "E023_START_TIME_MISMATCH" in entity.new.codes
    assert entity.change_flags == []

    old_t = make_tables([trip("t1", "07:00:00")])
    new_t = make_tables([trip("t1", "07:00:00"), trip("t3", "09:00:00")])
    evaluation = _eval(old_t, new_t, _spec({"trip_id": "t3", "start_date": "20261102"}, sr="CANCELED"))
    assert evaluation.message_status == STATUS_VALID_NEW_ONLY
    assert evaluation.entities[0].new.valid and not evaluation.entities[0].old.valid
    assert "E003_TRIP_NOT_FOUND" in evaluation.entities[0].old.codes


def test_full_descriptor_still_silent_when_first_time_matches_but_downstream_changes():
    old_t = make_tables([trip("t1", stops=("S1", "S2", "S3"), times=["07:00:00", "07:10:00", "07:20:00"])])
    new_t = make_tables([trip("t1", stops=("S1", "S2", "S3"), times=["07:00:00", "07:15:00", "07:25:00"])])
    spec = _spec(
        {"trip_id": "t1", "route_id": "R1", "direction_id": 0, "start_date": "20261102", "start_time": "07:00:00"},
        sr="CANCELED",
    )
    evaluation = _eval(old_t, new_t, spec)
    assert evaluation.message_status == STATUS_SILENT_RETARGET
    assert evaluation.entities[0].departure_delta_seconds == 0
    assert evaluation.entities[0].valid_old and evaluation.entities[0].valid_new
    # A delay at stop_sequence 2 now silently lands on a different scheduled time.
    delay = _eval(old_t, new_t, _spec({"trip_id": "t1", "start_date": "20261102"}, stop_updates=[{"stop_sequence": 2, "arrival_delay": 300}]))
    assert delay.message_status == STATUS_SILENT_RETARGET
    assert "stop_time_update_mapping_changed" in delay.entities[0].change_flags


def test_calendar_mismatch_and_date_specific_equivalence():
    old_t = make_tables([trip("t1", "07:00:00", service="WKDY")], services={"WKDY": "weekday"}, feed_version="v1")
    new_t = make_tables([trip("t1", "07:00:00", service="DAILY")], services={"DAILY": "daily"}, feed_version="v1")
    monday = _eval(old_t, new_t, _spec({"trip_id": "t1", "start_date": "20261102"}, sr="CANCELED"))
    assert monday.message_status == STATUS_EQUIVALENT
    assert monday.entities[0].calendar_mismatch is True
    assert monday.entities[0].change_flags == []

    sunday = _eval(old_t, new_t, _spec({"trip_id": "t1", "start_date": "20261101"}, sr="CANCELED"))
    assert sunday.message_status == STATUS_VALID_NEW_ONLY
    assert "TS001_SERVICE_DATE_NOT_ACTIVE" in sunday.entities[0].old.codes

    header_only = {"gtfs_realtime_version": "2.0", "incrementality": "FULL_DATASET"}
    no_date = _eval(old_t, new_t, _spec({"trip_id": "t1"}, sr="CANCELED", header=header_only))
    assert no_date.message_status == STATUS_SILENT_RETARGET
    assert no_date.entities[0].valid_old and no_date.entities[0].valid_new


def test_calendar_dates_exception_changes_validity():
    old_t = make_tables([trip("t1", "07:00:00")], calendar_dates=[("WKDY", "20261101", 1)])
    new_t = make_tables([trip("t1", "07:00:00")])
    spec = _spec({"trip_id": "t1", "start_date": "20261101"}, sr="CANCELED")
    evaluation = _eval(old_t, new_t, spec)
    assert evaluation.message_status == STATUS_VALID_OLD_ONLY
    assert "TS001_SERVICE_DATE_NOT_ACTIVE" in evaluation.entities[0].new.codes

    removed_new = make_tables([trip("t1", "07:00:00")], calendar_dates=[("WKDY", "20261102", 2)])
    plain_tables = make_tables([trip("t1", "07:00:00")])
    evaluation = _eval(plain_tables, removed_new, _spec({"trip_id": "t1", "start_date": "20261102"}, sr="CANCELED"))
    assert evaluation.message_status == STATUS_VALID_OLD_ONLY
    assert "TS001_SERVICE_DATE_NOT_ACTIVE" in evaluation.entities[0].new.codes


def test_frequency_validation_rules():
    freq_trip = trip("f1", stops=("S1", "S2", "S3"), times=["00:00:00", "00:10:00", "00:20:00"])
    old_t = make_tables([freq_trip], frequencies=[("f1", "06:00:00", "09:00:00", 600, 1)])
    new_t = make_tables([freq_trip], frequencies=[("f1", "06:00:00", "09:00:00", 900, 1)])

    cancel_aligned_both = _eval(old_t, new_t, _spec({"trip_id": "f1", "start_date": "20261102", "start_time": "06:30:00"}, sr="CANCELED"))
    assert cancel_aligned_both.message_status == STATUS_SILENT_RETARGET
    old_only = _eval(old_t, new_t, _spec({"trip_id": "f1", "start_date": "20261102", "start_time": "06:10:00"}, sr="CANCELED"))
    assert old_only.message_status == STATUS_VALID_OLD_ONLY
    assert "E019_FREQ_START_TIME_NOT_ALIGNED" in old_only.entities[0].new.codes
    out_of_window = _eval(
        old_t,
        make_tables([freq_trip], frequencies=[("f1", "07:00:00", "10:00:00", 600, 1)]),
        _spec({"trip_id": "f1", "start_date": "20261102", "start_time": "06:30:00"}, sr="CANCELED"),
    )
    assert "E019_FREQ_START_TIME_OUT_OF_WINDOW" in out_of_window.entities[0].new.codes
    missing_time = _eval(old_t, new_t, _spec({"trip_id": "f1", "start_date": "20261102"}, sr="CANCELED"))
    assert missing_time.message_status == STATUS_INVALID_BOTH
    assert "E006_FREQ_MISSING_START_TIME" in missing_time.entities[0].old.codes

    inexact = make_tables([freq_trip], frequencies=[("f1", "06:00:00", "09:00:00", 600, 0)])
    missing_date = _eval(inexact, inexact, _spec({"trip_id": "f1", "start_time": "06:07:00"}, sr="CANCELED"))
    assert "E006_FREQ_MISSING_START_DATE" in missing_date.entities[0].old.codes
    explicit_scheduled = _eval(
        inexact,
        inexact,
        _spec({"trip_id": "f1", "start_date": "20261102", "start_time": "06:07:00"}, sr="SCHEDULED", stop_updates=[{"stop_sequence": 2, "arrival_delay": 60}]),
    )
    assert explicit_scheduled.message_status == STATUS_INVALID_BOTH
    assert "E013_FREQ0_SCHEDULED_RELATIONSHIP" in explicit_scheduled.entities[0].old.codes
    valid_inexact = _eval(
        inexact, inexact, _spec({"trip_id": "f1", "start_date": "20261102", "start_time": "06:07:00"}, sr="CANCELED")
    )
    assert valid_inexact.message_status == STATUS_EQUIVALENT


def test_added_free_trip_and_route_dependency():
    old_t = make_tables([trip("t1", "07:00:00")])
    new_t = make_tables([trip("t1", "07:00:00")], extra_routes=["R2"])
    stop_updates = [
        {"stop_sequence": 1, "stop_id": "S1", "arrival_time": 1793599200, "departure_time": 1793599200},
        {"stop_sequence": 2, "stop_id": "S2", "arrival_time": 1793599800, "departure_time": 1793599800},
    ]
    spec = _spec({"trip_id": "extra-1", "route_id": "R1", "start_date": "20261102", "start_time": "10:00:00"}, sr="ADDED", stop_updates=stop_updates)
    assert _eval(old_t, new_t, spec).message_status == STATUS_EQUIVALENT

    spec_r2 = _spec({"trip_id": "extra-2", "route_id": "R2", "start_date": "20261102", "start_time": "10:00:00"}, sr="ADDED", stop_updates=stop_updates)
    r2 = _eval(old_t, new_t, spec_r2)
    assert r2.message_status == STATUS_VALID_NEW_ONLY
    assert "E004_ROUTE_NOT_FOUND" in r2.entities[0].old.codes
    assert "E016_ADDED_TRIP_EXISTS" in _eval(old_t, new_t, _spec({"trip_id": "t1", "route_id": "R1", "start_time": "10:00:00"}, sr="ADDED", stop_updates=stop_updates)).entities[0].old.codes
    # NEW requires complete stop_time_updates.
    incomplete = _eval(old_t, new_t, _spec({"trip_id": "new-1", "start_date": "20261102"}, sr="NEW", stop_updates=[{"stop_sequence": 1, "stop_id": "S1"}]))
    assert "TS003_NEW_TRIP_STU_INCOMPLETE" in incomplete.entities[0].old.codes


def test_alert_evaluation_paths(swapped_schedules):
    old, new = swapped_schedules
    alert_spec = _spec(
        {"trip_id": "t1"},
        alert={"informed_entities": [{"trip": {"trip_id": "t1"}}], "header_text": "Alert", "description_text": "Text"},
    )
    alert_spec["entities"][0]["alert"]["informed_entities"][0]["trip"]["start_date"] = "20261102"
    evaluation = _eval(
        make_tables([trip("t1", "07:00:00"), trip("t2", "08:00:00")], feed_version="old-1"),
        make_tables([trip("t1", "08:00:00"), trip("t2", "07:00:00")], feed_version="new-2"),
        alert_spec,
    )
    assert evaluation.message_status == STATUS_SILENT_RETARGET
    assert evaluation.entities[0].entity_type == "alert"
    assert evaluation.entities[0].old.service_date == dt.date(2026, 11, 2)

    route_only = _eval(old, new, _spec({"trip_id": "t1"}, alert={"informed_entities": [{"route_id": "R1"}], "header_text": "R", "description_text": "D"}))
    assert route_only.message_status == STATUS_EQUIVALENT
    no_informed = _eval(old, new, _spec({"trip_id": "t1"}, alert={"informed_entities": [], "header_text": "R", "description_text": "D"}))
    assert "E032_ALERT_NO_INFORMED_ENTITY" in no_informed.entities[0].old.codes
    empty_selector = _eval(old, new, _spec({"trip_id": "t1"}, alert={"informed_entities": [{}], "header_text": "R", "description_text": "D"}))
    assert "E033_ALERT_SELECTOR_EMPTY" in empty_selector.entities[0].old.codes
    mismatch = _eval(
        make_tables([trip("t1", route="R1"), trip("t2", route="R2")], extra_routes=["R2"]),
        make_tables([trip("t1", route="R1"), trip("t2", route="R2")], extra_routes=["R2"]),
        _spec({"trip_id": "t1"}, alert={"informed_entities": [{"trip": {"trip_id": "t1"}, "route_id": "R2"}], "header_text": "R", "description_text": "D"}),
    )
    assert "E030_ALERT_TRIP_ROUTE_MISMATCH" in mismatch.entities[0].old.codes
    unknown_route = _eval(old, new, _spec({"trip_id": "t1"}, alert={"informed_entities": [{"route_id": "R9"}], "header_text": "R", "description_text": "D"}))
    assert "E004_ROUTE_NOT_FOUND" in unknown_route.entities[0].old.codes


def test_vehicle_evaluation_paths(swapped_schedules):
    old, new = swapped_schedules
    spec = _spec(
        {"trip_id": "t1"},
        vehicle={"trip": {"trip_id": "t1", "start_date": "20261102"}, "stop_id": "S2", "current_stop_sequence": 2},
    )
    evaluation = _eval(old, new, spec)
    assert evaluation.message_status == STATUS_SILENT_RETARGET
    assert evaluation.entities[0].entity_type == "vehicle"
    assert "first_departure_changed" in evaluation.entities[0].change_flags

    bad_seq = _eval(old, new, _spec({"trip_id": "t1"}, vehicle={"trip": {"trip_id": "t1", "start_date": "20261102"}, "current_stop_sequence": 9}))
    assert bad_seq.message_status == STATUS_INVALID_BOTH
    assert "E051_STU_UNKNOWN_SEQUENCE" in bad_seq.entities[0].old.codes

    bad_pos = _eval(old, new, _spec({"trip_id": "t1"}, vehicle={"position": {"latitude": 123.0, "longitude": 0.0}}))
    assert bad_pos.message_status == STATUS_INVALID_BOTH
    assert "E026_INVALID_POSITION" in bad_pos.entities[0].old.codes

    no_trip = _eval(old, new, _spec({"trip_id": "t1"}, vehicle={"stop_id": "S2", "timestamp": 1793599200}))
    assert no_trip.message_status == STATUS_EQUIVALENT
    assert no_trip.entities[0].old.journey["trip_id"] == ""


def test_feed_version_relation_variants():
    old_t = make_tables([trip("t1", "07:00:00")], feed_version="old-1")
    new_t = make_tables([trip("t1", "08:00:00")], feed_version="new-2")
    headers = [
        ({"feed_version": "old-1"}, "matches_old_only"),
        ({"feed_version": "new-2"}, "matches_new_only"),
        ({"feed_version": "other"}, "matches_neither"),
        ({}, "absent"),
    ]
    for extra, expected in headers:
        header = {"gtfs_realtime_version": "2.0", "timestamp": 1793599200, "incrementality": "FULL_DATASET", **extra}
        evaluation = _eval(old_t, new_t, _spec({"trip_id": "t1", "start_date": "20261102"}, sr="CANCELED", header=header))
        assert evaluation.feed_version_relation == expected
        assert evaluation.header["feed_version"]["relation"] == expected
    shared_old = make_tables([trip("t1", "07:00:00")], feed_version="same")
    shared_new = make_tables([trip("t1", "08:00:00")], feed_version="same")
    header = {"gtfs_realtime_version": "2.0", "timestamp": 1793599200, "incrementality": "FULL_DATASET", "feed_version": "same"}
    evaluation = _eval(shared_old, shared_new, _spec({"trip_id": "t1", "start_date": "20261102"}, sr="CANCELED", header=header))
    assert evaluation.feed_version_relation == "matches_both"
    assert evaluation.header["feed_version"]["schedules_share_feed_version"] is True


def test_timezone_header_timestamp_and_service_date_precedence():
    old_t = make_tables([trip("t1", "07:00:00", service="WKEND")], services={"WKEND": "weekend"}, timezone="America/New_York", feed_version="old")
    new_t = make_tables([trip("t1", "08:00:00", service="WKEND")], services={"WKEND": "weekend"}, timezone="America/New_York", feed_version="new")
    header = {"gtfs_realtime_version": "2.0", "timestamp": 1793586600, "incrementality": "FULL_DATASET"}
    evaluation = _eval(old_t, new_t, _spec({"trip_id": "t1"}, sr="CANCELED", header=header))
    assert evaluation.entities[0].service_date == dt.date(2026, 11, 1)
    assert evaluation.message_status == STATUS_SILENT_RETARGET

    # Entity start_date takes precedence over the explicit fallback date.
    old_pair = make_tables([trip("t1", "07:00:00")], feed_version="old")
    new_pair = make_tables([trip("t1", "08:00:00")], feed_version="new")
    spec = _spec({"trip_id": "t1", "start_date": "20261031"}, sr="CANCELED")
    evaluation = _eval(old_pair, new_pair, spec, service_date=MONDAY)
    assert evaluation.entities[0].service_date == dt.date(2026, 10, 31)
    assert evaluation.message_status == STATUS_INVALID_BOTH
    assert "TS001_SERVICE_DATE_NOT_ACTIVE" in evaluation.entities[0].old.codes

    fallback = _eval(old_pair, new_pair, _spec({"trip_id": "t1"}, sr="CANCELED", header={"gtfs_realtime_version": "2.0"}), service_date=MONDAY)
    assert fallback.entities[0].service_date == dt.date(2026, 11, 2)
    assert fallback.message_status == STATUS_SILENT_RETARGET
    assert any("E048_HEADER_TIMESTAMP_MISSING" in w for w in fallback.header_warnings)


def test_multi_entity_and_ambiguity_flags():
    old_t = make_tables([trip("t1", "07:00:00"), trip("t2", "08:00:00"), trip("t3", "12:00:00")], feed_version="old")
    new_t = make_tables([trip("t1", "08:00:00"), trip("t2", "07:00:00"), trip("t3", "12:00:00")], feed_version="new")
    spec = _spec(
        {"trip_id": "t1", "start_date": "20261102"},
        sr="CANCELED",
        extra_entities=[{"id": "e2", "trip_update": {"trip": {"trip_id": "t3", "start_date": "20261102", "schedule_relationship": "CANCELED"}}}],
    )
    evaluation = _eval(old_t, new_t, spec)
    assert evaluation.message_status == STATUS_SILENT_RETARGET
    assert [e.status for e in evaluation.entities] == [STATUS_SILENT_RETARGET, STATUS_EQUIVALENT]
    assert evaluation.counts()["SILENT_RETARGET"] == 1
    assert evaluation.counts()["EQUIVALENT"] == 1

    amb_old = make_tables([trip("t1", "07:00:00"), trip("t9", "07:00:00")], feed_version="old")
    amb_new = make_tables([trip("t1", "08:00:00"), trip("t2", "07:00:00"), trip("t9", "07:00:00")], feed_version="new")
    ambiguous = _eval(amb_old, amb_new, _spec({"trip_id": "t1", "start_date": "20261102"}, sr="CANCELED"))
    assert ambiguous.message_status == STATUS_SILENT_RETARGET
    assert ambiguous.entities[0].ambiguous_match is True


def test_warnings_do_not_invalidate():
    old_t, new_t = _identical_pair()
    spec = _spec({"trip_id": "t1", "start_time": "07:00:00"}, sr="CANCELED")
    evaluation = _eval(old_t, new_t, spec)
    assert evaluation.message_status == STATUS_EQUIVALENT
    # Header timestamp is set; header incrementality missing should warn only.
    from google.transit import gtfs_realtime_pb2 as rt

    bare = rt.FeedMessage()
    bare.header.gtfs_realtime_version = "2.0"
    bare.header.timestamp = 1793599200
    entity = bare.entity.add()
    entity.id = "e1"
    entity.trip_update.trip.trip_id = "t1"
    entity.trip_update.trip.schedule_relationship = rt.TripDescriptor.CANCELED
    no_inc = _eval(old_t, new_t, bare)
    assert no_inc.message_status == STATUS_EQUIVALENT
    assert any("E049_HEADER_INCREMENTALITY_MISSING" in w for w in no_inc.header_warnings)
