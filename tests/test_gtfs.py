from __future__ import annotations

import csv
import datetime as dt
import io
import zipfile

import pytest
from conftest import make_tables, trip, zip_bytes

from tripswap.errors import GtfsError
from tripswap.gtfs import (
    GtfsTables,
    Schedule,
    combine_semantic_fingerprint,
    gtfs_zip_bytes,
    hash_layout,
    load_gtfs_tables_from_zip,
    write_gtfs_zip,
)
from tripswap.timeutil import format_gtfs_time


def test_from_tables_signatures_and_summaries_agree():
    tables = make_tables(
        [trip("t1", "07:00:00", times=["07:00:00", ("07:10:00", "07:11:00"), "24:10:00"]), trip("t2", "08:00:00")],
        feed_version="v1",
    )
    with Schedule.from_tables(tables, label="x", digest="0123456789abcdef" + "0" * 48) as schedule:
        sig = schedule.signature("t1")
        assert [st.stop_sequence for st in sig.stop_times] == [1, 2, 3]
        assert sig.stop_times[1].arrival == 7 * 3600 + 600
        assert sig.stop_times[1].departure == 7 * 3600 + 660
        assert sig.stop_times[2].arrival == 87000
        assert sig.route_id == "R1"
        assert dt.date(2026, 11, 2) in sig.active_dates
        assert dt.date(2026, 10, 31) not in sig.active_dates
        assert sig.layout_hash == hash_layout(sig.route_id, sig.stop_times, sig.frequencies)
        assert sig.semantic_hash == combine_semantic_fingerprint(sig.layout_hash, sig.calendar_hash)
        assert sig.journey_on(dt.date(2026, 11, 2)) is not None
        assert sig.journey_on(dt.date(2026, 10, 31)) is None
        summary = schedule.summaries()["t1"]
        assert summary.layout_hash == sig.layout_hash
        assert summary.n_stops == 3
        assert summary.first_sequence == 1
        assert summary.first_stop_id == "S1"
        assert summary.first_departure == 7 * 3600
        assert summary.last_arrival == 87000
        assert summary.last_stop_id == "S3"
        assert schedule.summary_semantic_fingerprint("t1") == sig.semantic_hash
        assert schedule.feed_version() == "v1"
        assert schedule.variant_digest == "01234567"
        assert schedule.timezone == "UTC"


def test_stop_times_sorted_and_duplicate_sequences_deduped(tmp_path):
    tables = make_tables([trip("t1", "07:00:00")])
    # Shuffle stop_times and duplicate sequence 2.
    tables["stop_times"] = [
        {"trip_id": "t1", "arrival_time": "07:20:00", "departure_time": "07:20:00", "stop_id": "S3", "stop_sequence": "3"},
        {"trip_id": "t1", "arrival_time": "07:10:00", "departure_time": "07:10:00", "stop_id": "S2", "stop_sequence": "2"},
        {"trip_id": "t1", "arrival_time": "07:10:00", "departure_time": "07:10:00", "stop_id": "S2", "stop_sequence": "2"},
        {"trip_id": "t1", "arrival_time": "07:00:00", "departure_time": "07:00:00", "stop_id": "S1", "stop_sequence": "1"},
    ]
    path = tmp_path / "feed.zip"
    path.write_bytes(zip_bytes(tables))
    with Schedule.from_zip(path) as schedule:
        rows = schedule.stop_times("t1")
        assert [(r.stop_sequence, r.stop_id) for r in rows] == [(1, "S1"), (2, "S2"), (3, "S3")]
        assert schedule.summaries()["t1"].n_stops == 3
        assert schedule.digest == __import__("hashlib").sha256(path.read_bytes()).hexdigest()


def test_deterministic_zip_bytes_and_roundtrip(tmp_path):
    tables = make_tables([trip("t1", "07:00:00"), trip("t2", "08:00:00")], feed_version="v1")
    gt = GtfsTables.from_dict(tables)
    first = gtfs_zip_bytes(gt)
    second = gtfs_zip_bytes(GtfsTables.from_dict(tables))
    assert first == second
    path = tmp_path / "a.zip"
    write_gtfs_zip(gt, path)
    assert path.read_bytes() == first
    with zipfile.ZipFile(io.BytesIO(first)) as zf:
        assert zf.namelist() == [
            "agency.txt",
            "routes.txt",
            "trips.txt",
            "stops.txt",
            "stop_times.txt",
            "calendar.txt",
            "feed_info.txt",
        ]
        info = zf.getinfo("trips.txt")
        assert info.date_time == (1980, 1, 1, 0, 0, 0)
    loaded, digest = load_gtfs_tables_from_zip(path)
    assert loaded.to_dict() == gt.to_dict()
    assert len(digest) == 64
    with pytest.raises(GtfsError):
        load_gtfs_tables_from_zip(path, max_stop_time_rows=1)


def test_zip_with_nested_folder_and_utf8_bom(tmp_path):
    tables = make_tables([trip("t1", "07:00:00")])
    path = tmp_path / "nested.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for table, filename in [
            ("agency", "agency.txt"), ("routes", "routes.txt"), ("trips", "trips.txt"), ("stops", "stops.txt"),
            ("stop_times", "stop_times.txt"), ("calendar", "calendar.txt"), ("feed_info", "feed_info.txt"),
        ]:
            rows = tables[table]
            columns = list(rows[0].keys()) if rows else []
            text = io.StringIO(newline="")
            writer = csv.DictWriter(text, fieldnames=columns, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            zf.writestr(f"gtfs/{filename}", ("\ufeff" + text.getvalue()).encode("utf-8"))
    with Schedule.from_zip(path) as schedule:
        assert "t1" in schedule.trips
        assert schedule.signature("t1").stop_times[0].stop_id == "S1"


def test_frequencies_parsed_and_in_layout_hash():
    tables = make_tables(
        [trip("f1", stops=("S1", "S2"), times=["00:00:00", "00:10:00"])],
        frequencies=[("f1", "06:00:00", "09:00:00", 600, 1)],
    )
    with Schedule.from_tables(tables) as schedule:
        sig = schedule.signature("f1")
        assert len(sig.frequencies) == 1
        assert sig.frequencies[0].start_time == 6 * 3600
        assert sig.frequencies[0].headway_secs == 600
        assert sig.frequencies[0].exact_times == 1
        with_freq = sig.layout_hash
    tables_no_freq = make_tables([trip("f1", stops=("S1", "S2"), times=["00:00:00", "00:10:00"])])
    with Schedule.from_tables(tables_no_freq) as schedule:
        assert schedule.signature("f1").layout_hash != with_freq


def test_unknown_stop_times_trips_ignored_with_warning():
    tables = make_tables([trip("t1", "07:00:00")])
    tables["stop_times"].append(
        {"trip_id": "ghost", "arrival_time": "07:00:00", "departure_time": "07:00:00", "stop_id": "S1", "stop_sequence": "1"}
    )
    with Schedule.from_tables(tables) as schedule:
        assert any("unknown trip_ids" in w for w in schedule.warnings)
        assert "ghost" not in schedule.summaries()


def test_calendar_dates_only_service():
    tables = make_tables(
        [trip("t1", "07:00:00", service="HOL")],
        services={"HOL": None},
        calendar_dates=[("HOL", "20261102", 1)],
    )
    with Schedule.from_tables(tables) as schedule:
        assert schedule.trip_active_dates("t1") == frozenset({dt.date(2026, 11, 2)})


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda t: t.update(stop_times=[]), "missing required GTFS table: stop_times"),
        (lambda t: t.update(calendar=[], calendar_dates=[]), "calendar or calendar_dates"),
        (lambda t: t["trips"][0].pop("trip_id"), "missing trip_id"),
        (lambda t: t["stop_times"][0].update(arrival_time="7:0:00"), "stop_times row"),
        (lambda t: t["stop_times"][0].update(stop_sequence="-1"), "negative stop_sequence"),
        (lambda t: t["calendar"][0].update(monday="yes"), "invalid monday"),
        (lambda t: t["frequencies"].append({"trip_id": "t1", "start_time": "06:00:00", "end_time": "05:00:00", "headway_secs": "60", "exact_times": "1"}), "end_time before start_time"),
    ],
)
def test_invalid_tables_rejected(mutate, message):
    tables = make_tables([trip("t1", "07:00:00")])
    mutate(tables)
    with pytest.raises(GtfsError, match=message):
        Schedule.from_tables(tables)


def test_zip_missing_files_rejected(tmp_path):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("trips.txt", "route_id,service_id,trip_id\n")
    with pytest.raises(GtfsError, match="missing required GTFS file"):
        Schedule.from_zip(path)
    with pytest.raises(GtfsError, match="GTFS archive not found"):
        Schedule.from_zip(tmp_path / "missing.zip")


def test_first_stop_arrival_and_times_exceeding_day():
    sig_times = ["24:30:00", "24:32:00", "25:29:00"]
    tables = make_tables([trip("t1", times=sig_times)])
    with Schedule.from_tables(tables) as schedule:
        sig = schedule.signature("t1")
        assert sig.first_stop_arrival() == 24 * 3600 + 1800
        assert format_gtfs_time(sig.first_stop_arrival()) == "24:30:00"
        summary = schedule.summaries()["t1"]
        assert summary.first_arrival == 88200
        assert summary.last_arrival == 91740
