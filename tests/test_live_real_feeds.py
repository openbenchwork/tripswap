"""Live tests against a pinned pair of real public MBTA GTFS archives.

Downloads are bounded to two archives (~53 MB total) and verified by SHA-256.
Set TRIPSWAP_LIVE_CACHE to reuse a local feed cache and TRIPSWAP_LIVE_WORKDIR for SQLite temp files.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from pathlib import Path

import pytest

from tripswap.evaluate import evaluate_feed
from tripswap.gtfs import Schedule, file_sha256
from tripswap.historical import HistoricalError, _analyze_pair, ensure_feed_file, load_manifest
from tripswap.matching import compare_schedules, describe_trip_change
from tripswap.rt import build_feed_message, generate_trip_update

pytestmark = pytest.mark.live

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "experiments" / "mbta_sample.json"
OLD_DATE = "20251206"
NEW_DATE = "20260212"
BOAT_TRIP = "Boat-F1-1015-Hingham-BF2H-A-Weekday-Fall-25"
# This live pair is pinned explicitly (two archives, ~53 MB total); it is separate from the
# 51-feed / 50-transition systematic historical sample in experiments/mbta_sample.json.
LIVE_OLD_ENTRY = {
    "date": OLD_DATE,
    "archive_url": "https://cdn.mbtace.com/archive/20251206.zip",
    "sha256": "b12d24f18889319a3c5a64cdb29574a5e84f528697d77ad1e70e6bb3a7596342",
    "size_bytes": 32932301,
}
LIVE_NEW_ENTRY = {
    "date": NEW_DATE,
    "archive_url": "https://cdn.mbtace.com/archive/20260212.zip",
    "sha256": "73a551f7b5ba6f6182c3234b16bf2519039d0c8afd5e77c4dba26681e68e0391",
    "size_bytes": 19903298,
}


def _midday_utc(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, 12, 0, tzinfo=dt.timezone.utc).timestamp())


@pytest.fixture(scope="module")
def pinned_pair(tmp_path_factory):
    manifest = load_manifest(MANIFEST)
    cache = Path(os.environ.get("TRIPSWAP_LIVE_CACHE") or tmp_path_factory.mktemp("feeds"))
    workdir = Path(os.environ.get("TRIPSWAP_LIVE_WORKDIR") or tmp_path_factory.mktemp("sqlite"))
    old_entry = LIVE_OLD_ENTRY
    new_entry = LIVE_NEW_ENTRY
    old_path = ensure_feed_file(old_entry, cache)
    new_path = ensure_feed_file(new_entry, cache)
    assert file_sha256(old_path) == old_entry["sha256"]
    assert file_sha256(new_path) == new_entry["sha256"]
    assert old_path.stat().st_size == old_entry["size_bytes"]
    assert new_path.stat().st_size == new_entry["size_bytes"]
    with Schedule.from_zip(old_path, label=f"mbta-{OLD_DATE}", workdir=workdir) as old:
        with Schedule.from_zip(new_path, label=f"mbta-{NEW_DATE}", workdir=workdir) as new:
            yield old, new, old_entry, new_entry, manifest


def test_manifest_selection_is_pinned_and_sized(pinned_pair):
    _, _, old_entry, new_entry, manifest = pinned_pair
    selection = manifest["selection"]
    assert selection["selected_feed_count"] == 51
    assert selection["transition_count"] == 50
    assert selection["eligible_feed_count"] == 542
    assert len(selection["selected_indices"]) == 51
    assert len(manifest["feeds"]) == 51
    assert len(manifest["transitions"]) == 50
    manifest_dates = {feed["date"] for feed in manifest["feeds"]}
    assert len(manifest_dates) == 51
    assert old_entry["archive_url"].endswith(f"/{OLD_DATE}.zip")
    assert new_entry["archive_url"].endswith(f"/{NEW_DATE}.zip")
    assert len(old_entry["sha256"]) == 64 and len(new_entry["sha256"]) == 64
    assert manifest["caveats"]


def test_real_pair_semantic_diff_counts(pinned_pair):
    old, new, _, _, _ = pinned_pair
    diff = compare_schedules(old, new)
    assert diff.counts["old_trips"] == 169768
    assert diff.counts["new_trips"] == 95356
    assert diff.counts["common_ids"] == 87026
    assert diff.counts["only_old_ids"] == 82742
    assert diff.counts["only_new_ids"] == 8330
    assert diff.counts["same_id_layout_retargeted"] == 5
    assert diff.counts["same_id_layout_retargeted_with_common_service_date"] == 5
    assert BOAT_TRIP in diff.same_date_collision_ids
    detail = describe_trip_change(old, new, BOAT_TRIP)
    assert "stop_removed" in detail["flags"]
    assert detail["removed_stops"][0]["stop_id"] == "Boat-George"
    assert detail["removed_stops"][0]["stop_name"] == "Georges Island"
    assert detail["old_first_departure"] == "10:15:00" == detail["new_first_departure"]
    assert detail["old_n_stops"] == 4 and detail["new_n_stops"] == 3


def test_real_pair_synthetic_protobuf_evaluation(pinned_pair):
    old, new, _, _, _ = pinned_pair
    common_dates = sorted(old.trip_active_dates(BOAT_TRIP) & new.trip_active_dates(BOAT_TRIP))
    assert common_dates
    day = common_dates[0]
    timestamp = _midday_utc(day)
    old_version = old.feed_version()
    assert old_version and old_version != new.feed_version()

    old_trip = old.trips[BOAT_TRIP]
    old_sig = old.signature(BOAT_TRIP)
    new_sig = new.signature(BOAT_TRIP)
    assert [st.stop_id for st in old_sig.stop_times] == ["Boat-Hingham", "Boat-George", "Boat-Logan", "Boat-Long"]
    assert [st.stop_id for st in new_sig.stop_times] == ["Boat-Hingham", "Boat-Logan", "Boat-Long"]

    # Minimal stale update generated from the old schedule: valid in both, silently retargets.
    minimal = generate_trip_update(
        "cancel", BOAT_TRIP, route_id=None, start_date=None, timestamp=timestamp, feed_version=old_version
    )
    minimal_raw = minimal.SerializeToString()
    # Minimal cancel gets its date from the header timestamp (noon UTC on D).
    minimal_eval = evaluate_feed(minimal_raw, old, new)
    assert minimal_eval.message_status == "SILENT_RETARGET"
    assert minimal_eval.entities[0].valid_old and minimal_eval.entities[0].valid_new
    assert minimal_eval.entities[0].service_date == day
    assert minimal_eval.feed_version_relation == "matches_old_only"
    assert minimal_eval.entities[0].old.journey["n_stops"] == 4
    assert minimal_eval.entities[0].new.journey["n_stops"] == 3

    # Even a fully specified descriptor (route, direction, start_date, start_time) is valid in both and silent.
    full = build_feed_message(
        {
            "header": {
                "gtfs_realtime_version": "2.0",
                "incrementality": "FULL_DATASET",
                "timestamp": timestamp,
                "feed_version": old_version,
            },
            "entities": [
                {
                    "id": "full",
                    "trip_update": {
                        "trip": {
                            "trip_id": BOAT_TRIP,
                            "route_id": old_trip.route_id,
                            "direction_id": int(old_trip.direction_id),
                            "start_date": day.strftime("%Y%m%d"),
                            "start_time": "10:15:00",
                            "schedule_relationship": "CANCELED",
                        }
                    },
                }
            ],
        }
    )
    full_raw = full.SerializeToString()
    full_eval = evaluate_feed(full_raw, old, new)
    assert full_eval.message_status == "SILENT_RETARGET"
    entity = full_eval.entities[0]
    assert entity.valid_old and entity.valid_new
    assert full_eval.feed_version_relation == "matches_old_only"
    assert entity.old.journey["stop_ids"] == ["Boat-Hingham", "Boat-George", "Boat-Logan", "Boat-Long"]
    assert entity.new.journey["stop_ids"] == ["Boat-Hingham", "Boat-Logan", "Boat-Long"]
    assert entity.departure_delta_seconds == 0
    assert "stops_changed" in entity.change_flags
    assert len(hashlib.sha256(full_raw).hexdigest()) == 64

    # A delay at old stop_sequence 2 targets Logan Airport (10:55) in old and Long Wharf (11:05) in new.
    delay = generate_trip_update(
        "delay", BOAT_TRIP, start_date=day.strftime("%Y%m%d"), stop_sequence=2, delay=300, timestamp=timestamp, feed_version=old_version
    )
    delay_eval = evaluate_feed(delay.SerializeToString(), old, new)
    assert delay_eval.message_status == "SILENT_RETARGET"
    old_stu = delay_eval.entities[0].old.journey["stop_time_updates"][0]
    new_stu = delay_eval.entities[0].new.journey["stop_time_updates"][0]
    assert old_stu["stop_id"] == "Boat-Logan" and old_stu["scheduled_arrival"] == "10:55:00"
    assert new_stu["stop_id"] == "Boat-Long" and new_stu["scheduled_arrival"] == "11:05:00"


def test_real_pair_analyze_pair_synthetic_variants(pinned_pair):
    old, new, old_entry, new_entry, _ = pinned_pair
    record, candidates = _analyze_pair(old, new, index=23, old_entry=old_entry, new_entry=new_entry, synthetic_limit=5)
    counts = record["counts"]
    assert counts["collisions_with_common_service_date"] == 5
    assert counts["full_descriptor_collisions"] == 5
    assert counts["clear_passenger_change_collisions"] == 4
    assert counts["high_confidence_analytic"] == 4
    assert counts["full_descriptor_analytic_vs_eval_mismatches"] == 0
    assert counts["synthetic_messages_evaluated"] == 25
    for variant, status_counts in record["synthetic_status_counts"].items():
        assert status_counts == {"SILENT_RETARGET": 5}, variant
    verified = [c["trip_id"] for c in candidates]
    assert BOAT_TRIP in verified
    assert len(verified) == 4
    assert record["collision_categories"]["stop_removed"] == 5
    assert record["collision_categories"]["stop_added"] == 1
    boat = next(c for c in candidates if c["trip_id"] == BOAT_TRIP)
    assert boat["high_confidence_verified"] is True
    statuses = {m["variant"]: m["message_status"] for m in boat["messages"]}
    assert statuses["cancel_full_descriptor"] == "SILENT_RETARGET"
    assert boat["detail"]["removed_stops"][0]["stop_name"] == "Georges Island"


def test_ensure_feed_file_rejects_sha_mismatch(tmp_path):
    entry = {"date": "20251206", "archive_url": "https://example.invalid/never.zip", "sha256": "0" * 64}
    (tmp_path / "20251206.zip").write_bytes(b"wrong bytes")
    with pytest.raises(HistoricalError, match="sha256 mismatch"):
        ensure_feed_file(entry, tmp_path, allow_download=False)
    missing = {"date": "19990101", "archive_url": "https://example.invalid/never.zip", "sha256": "0" * 64}
    with pytest.raises(HistoricalError, match="missing and downloads are disabled"):
        ensure_feed_file(missing, tmp_path, allow_download=False)
