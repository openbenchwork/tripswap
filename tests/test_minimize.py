from __future__ import annotations

import hashlib
import json

import pytest

from tripswap.evaluate import STATUS_SILENT_RETARGET, STATUS_VALID_OLD_ONLY, evaluate_feed
from tripswap.gtfs import Schedule, gtfs_zip_bytes
from tripswap.minimize import minimize_repro, referenced_trip_ids
from tripswap.rt import build_feed_message, decode_feed_message

MINIMIZED_COUNTS = {
    "agency": 1,
    "routes": 1,
    "trips": 1,
    "stops": 1,
    "stop_times": 1,
    "calendar": 0,
    "calendar_dates": 1,
    "frequencies": 0,
    "feed_info": 1,
}


def _fixture(corpus, fixture_id):
    return next(f for f in corpus if f.id == fixture_id)


def test_referenced_trip_ids_extracts_all_entity_types():
    spec = {
        "header": {"gtfs_realtime_version": "2.0"},
        "entities": [
            {"id": "e1", "trip_update": {"trip": {"trip_id": "t1"}}},
            {"id": "e2", "alert": {"informed_entities": [{"trip": {"trip_id": "t2"}}, {"route_id": "R1"}], "header_text": "h", "description_text": "d"}},
            {"id": "e3", "vehicle": {"trip": {"trip_id": "t3"}}},
        ],
    }
    assert referenced_trip_ids(build_feed_message(spec)) == {"t1", "t2", "t3"}


def test_minimize_bloated_fixture_to_minimal_repro(corpus):
    fixture = _fixture(corpus, "swap_cancel_t1_bloated")
    message = build_feed_message(fixture.rt)
    raw = message.SerializeToString()
    result = minimize_repro(
        fixture.old,
        fixture.new,
        raw,
        service_date=fixture.service_date,
        target_status=STATUS_SILENT_RETARGET,
    )
    assert result.target_status == STATUS_SILENT_RETARGET
    assert result.old_before["trips"] == 27
    assert result.old_before["stop_times"] == 81
    assert result.old_before["frequencies"] == 2
    assert result.old_after == MINIMIZED_COUNTS
    assert result.new_after == MINIMIZED_COUNTS
    assert result.message_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.minimized_message_sha256 == result.message_sha256
    assert result.passes <= 4
    assert result.evaluation_after["message_status"] == STATUS_SILENT_RETARGET
    assert result.evaluation_after["entities"][0]["old"]["journey"]["first_departure"] == "07:00:00"
    assert result.evaluation_after["entities"][0]["new"]["journey"]["first_departure"] == "08:00:00"

    minimized_old = result.old_tables.to_dict()
    assert minimized_old["trips"][0]["trip_id"] == "t1"
    assert minimized_old["stop_times"][0]["departure_time"] == "07:00:00"
    assert minimized_old["calendar"] == []
    assert minimized_old["calendar_dates"] == [
        {"service_id": "WKDY", "date": "20261102", "exception_type": "1"}
    ]
    assert minimized_old["frequencies"] == []
    assert result.new_tables.to_dict()["stop_times"][0]["departure_time"] == "08:00:00"

    # The minimized ZIP pair is deterministic and still reproduces the verdict with real protobuf bytes.
    old_bytes = gtfs_zip_bytes(result.old_tables)
    new_bytes = gtfs_zip_bytes(result.new_tables)
    assert old_bytes == gtfs_zip_bytes(result.old_tables.copy())
    assert new_bytes == gtfs_zip_bytes(result.new_tables.copy())
    assert len(old_bytes) < 3000 and len(new_bytes) < 3000
    with Schedule.from_tables(result.old_tables, label="old") as old_s:
        with Schedule.from_tables(result.new_tables, label="new") as new_s:
            verification = evaluate_feed(result.message_bytes, old_s, new_s, service_date=fixture.service_date)
    assert verification.message_status == STATUS_SILENT_RETARGET
    assert verification.entities[0].valid_old and verification.entities[0].valid_new


def test_minimize_preserves_stop_sequence_reference(corpus):
    fixture = _fixture(corpus, "swap_delay_stop_sequence_t1")
    raw = build_feed_message(fixture.rt).SerializeToString()
    result = minimize_repro(fixture.old, fixture.new, raw, service_date=fixture.service_date)
    assert result.old_after["trips"] == 1
    assert result.old_after["stop_times"] == 1
    assert result.old_tables.stop_times[0]["stop_sequence"] == "2"
    assert result.old_after["stops"] == 1
    assert result.evaluation_after["message_status"] == STATUS_SILENT_RETARGET
    assert result.evaluation_after["entities"][0]["old"]["journey"]["stop_time_updates"][0]["stop_sequence"] == 2


def test_minimize_valid_old_only_message(corpus):
    fixture = _fixture(corpus, "swap_cancel_t1_full_descriptor_rejects")
    raw = build_feed_message(fixture.rt).SerializeToString()
    with pytest.raises(ValueError, match="not requested target"):
        minimize_repro(fixture.old, fixture.new, raw, service_date=fixture.service_date, target_status=STATUS_SILENT_RETARGET)
    result = minimize_repro(fixture.old, fixture.new, raw, service_date=fixture.service_date)
    assert result.target_status == STATUS_VALID_OLD_ONLY
    assert result.evaluation_after["message_status"] == STATUS_VALID_OLD_ONLY
    entity = result.evaluation_after["entities"][0]
    assert entity["valid_old"] is True and entity["valid_new"] is False
    assert "E023_START_TIME_MISMATCH" in entity["new"]["rule_codes"]
    assert result.old_after["trips"] == 1
    assert result.old_after["calendar_dates"] == 1


def test_minimize_rejects_unusable_input(corpus):
    fixture = _fixture(corpus, "swap_cancel_t1")
    raw = build_feed_message(fixture.rt).SerializeToString()
    broken = fixture.old.copy()
    broken.trips = []
    with pytest.raises(Exception):
        minimize_repro(broken, fixture.new, raw, service_date=fixture.service_date)


def test_minimize_accepts_decoded_message(corpus):
    fixture = _fixture(corpus, "swap_cancel_t1")
    message = decode_feed_message(build_feed_message(fixture.rt).SerializeToString())
    result = minimize_repro(fixture.old, fixture.new, message, service_date=fixture.service_date)
    assert result.old_after == MINIMIZED_COUNTS
    json.dumps(result.summary_dict())
