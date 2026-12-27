from __future__ import annotations

from conftest import make_tables, trip

from tripswap.gtfs import Schedule
from tripswap.matching import compare_schedules, describe_trip_change


def test_swapped_pair_counts_and_details(swapped_schedules):
    old, new = swapped_schedules
    diff = compare_schedules(old, new, include_matches=True)
    assert diff.counts["old_trips"] == 2
    assert diff.counts["new_trips"] == 2
    assert diff.counts["common_ids"] == 2
    assert diff.counts["same_id_unchanged"] == 0
    assert diff.counts["same_id_retargeted"] == 2
    assert diff.counts["same_id_layout_retargeted"] == 2
    assert diff.counts["same_id_layout_retargeted_with_common_service_date"] == 2
    assert diff.counts["swapped_id_pairs"] == 1
    assert diff.swapped_pairs == [("t1", "t2")]
    assert diff.counts["exact_journey_moved_to_other_id"] == 2
    match = diff.matches["t1"]
    assert match.new_trip_ids == ("t2",)
    assert match.match_type == "exact"
    assert match.same_id_in_new is True
    assert match.same_id_semantic_equal is False
    assert match.ambiguous is False

    detail = describe_trip_change(old, new, "t1")
    assert detail["old_first_departure"] == "07:00:00"
    assert detail["new_first_departure"] == "08:00:00"
    assert detail["first_departure_delta"] == 3600
    assert "times_changed" in detail["flags"]
    assert detail["old_n_stops"] == 3 and detail["new_n_stops"] == 3
    assert "times_changed" not in detail["flags"] or detail["old_stop_ids"] == detail["new_stop_ids"]


def test_semantic_match_across_renamed_trip_id():
    old = make_tables([trip("old-trip", "07:00:00", stops=("S1", "S2"), times=["07:00:00", "07:10:00"])])
    new = make_tables([trip("new-trip", "07:00:00", stops=("S1", "S2"), times=["07:00:00", "07:10:00"])])
    with Schedule.from_tables(old) as a, Schedule.from_tables(new) as b:
        diff = compare_schedules(a, b, include_matches=True)
    assert diff.counts["renamed_exact_matches"] == 1
    assert diff.counts["only_old_ids"] == 1
    assert diff.counts["only_new_ids"] == 1
    assert diff.matches["old-trip"].new_trip_ids == ("new-trip",)
    assert diff.matches["old-trip"].match_type == "exact"


def test_layout_only_match_marks_calendar_difference():
    old = make_tables([trip("t1", "07:00:00", service="WKDY")], services={"WKDY": "weekday"})
    new = make_tables([trip("t5", "07:00:00", service="DAILY")], services={"DAILY": "daily"})
    with Schedule.from_tables(old) as a, Schedule.from_tables(new) as b:
        diff = compare_schedules(a, b, include_matches=True)
    assert diff.counts["only_layout_matches"] == 1
    match = diff.matches["t1"]
    assert match.match_type == "layout"
    assert match.new_trip_ids == ("t5",)
    assert match.ambiguous is False


def test_duplicate_semantic_definitions_are_ambiguous():
    old = make_tables([trip("t1", "07:00:00"), trip("t9", "07:00:00")])
    new = make_tables([trip("t1", "08:00:00"), trip("t2", "07:00:00"), trip("t9", "07:00:00")])
    with Schedule.from_tables(old, label="old") as a, Schedule.from_tables(new, label="new") as b:
        diff = compare_schedules(a, b, include_matches=True)
    assert "t1" in diff.ambiguous_old_ids
    assert set(diff.duplicate_semantic_old_ids) == {"t1", "t9"}
    assert set(diff.duplicate_semantic_new_ids) == {"t2", "t9"}
    assert diff.matches["t1"].ambiguous is True
    assert diff.matches["t1"].new_trip_ids == ("t2", "t9")
    assert diff.counts["ambiguous_old_matches"] >= 1


def test_stop_added_removed_reordered_and_renumbered_flags():
    base = make_tables([trip("t1", stops=("S1", "S2", "S3"), times=["07:00:00", "07:10:00", "07:20:00"])])
    inserted = make_tables(
        [trip("t1", stops=("S1", "S4", "S2", "S3"), times=["07:00:00", "07:05:00", "07:10:00", "07:20:00"])]
    )
    with Schedule.from_tables(base) as a, Schedule.from_tables(inserted) as b:
        detail = describe_trip_change(a, b, "t1")
    assert "stop_added" in detail["flags"]
    assert detail["added_stops"][0]["stop_id"] == "S4"
    assert detail["added_stops"][0]["stop_name"] == "Stop S4"
    assert detail["first_departure_delta"] == 0
    assert detail["new_n_stops"] == 4

    removed = make_tables([trip("t1", stops=("S1", "S3"), times=["07:00:00", "07:20:00"])])
    with Schedule.from_tables(base) as a, Schedule.from_tables(removed) as b:
        detail = describe_trip_change(a, b, "t1")
    assert "stop_removed" in detail["flags"]
    assert detail["removed_stops"][0]["stop_id"] == "S2"

    reordered = make_tables([trip("t1", stops=("S1", "S3", "S2"), times=["07:00:00", "07:10:00", "07:20:00"])])
    with Schedule.from_tables(base) as a, Schedule.from_tables(reordered) as b:
        detail = describe_trip_change(a, b, "t1")
    assert "stop_reordered" in detail["flags"]
    assert detail["stop_reordered"] is True

    renumbered = make_tables(
        [trip("t1", stops=("S1", "S2", "S3"), sequences=[1, 3, 5], times=["07:00:00", "07:10:00", "07:20:00"])]
    )
    with Schedule.from_tables(base) as a, Schedule.from_tables(renumbered) as b:
        detail = describe_trip_change(a, b, "t1")
    assert "stop_sequence_renumbered" in detail["flags"]
    assert "stop_added" not in detail["flags"] and "stop_removed" not in detail["flags"]
    assert detail["old_stop_ids"] == detail["new_stop_ids"] == ["S1", "S2", "S3"]


def test_extended_hour_time_delta_is_numeric():
    old = make_tables([trip("t1", stops=("S1", "S2"), times=["23:50:00", "24:00:00"])])
    new = make_tables([trip("t1", stops=("S1", "S2"), times=["24:10:00", "24:20:00"])])
    with Schedule.from_tables(old) as a, Schedule.from_tables(new) as b:
        detail = describe_trip_change(a, b, "t1")
    assert detail["old_first_departure"] == "23:50:00"
    assert detail["new_first_departure"] == "24:10:00"
    assert detail["first_departure_delta"] == 1200
    assert detail["time_differences"][0]["departure_delta"] == 1200
    assert detail["time_differences"][1]["arrival_delta"] == 1200


def test_calendar_only_change_counted_separately():
    old = make_tables([trip("t1", "07:00:00", service="WKDY")], services={"WKDY": "weekday"})
    new = make_tables([trip("t1", "07:00:00", service="DAILY")], services={"DAILY": "daily"})
    with Schedule.from_tables(old) as a, Schedule.from_tables(new) as b:
        diff = compare_schedules(a, b)
        detail = describe_trip_change(a, b, "t1")
    assert diff.counts["same_id_calendar_only"] == 1
    assert diff.counts["same_id_layout_retargeted"] == 0
    assert diff.counts["same_id_layout_retargeted_with_common_service_date"] == 0
    assert "active_dates_changed" in detail["flags"]
    assert detail["active_dates_added_count"] > 0


def test_diff_to_dict_caps_and_includes_matches(swapped_schedules):
    old, new = swapped_schedules
    diff = compare_schedules(old, new, include_matches=True)
    data = diff.to_dict(include_matches=True, limit=1)
    assert data["swapped_pairs"] == [["t1", "t2"]]
    assert len(data["retargeted_ids"]) == 1
    assert len(data["matches"]) == 2
    assert data["feed_version_same"] is False
