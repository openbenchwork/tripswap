from __future__ import annotations

from tripswap.historical import (
    _candidate_score,
    clear_passenger_change,
    normalize_stop_name,
    stop_pattern_changed,
)


def _detail(**overrides):
    base = {
        "removed_stops": [],
        "added_stops": [],
        "stop_reordered": False,
        "time_differences": [],
        "first_departure_delta": 0,
        "old_first_stop_id": "S1",
        "new_first_stop_id": "S1",
    }
    base.update(overrides)
    return base


def test_normalize_stop_name_strips_direction_tokens():
    assert normalize_stop_name("Wyoming Hill - Main St @ W Wyoming Ave") == "wyoming hill main st wyoming ave"
    assert normalize_stop_name("Wyoming Hill - Main St @ E Wyoming Ave") == "wyoming hill main st wyoming ave"
    assert normalize_stop_name("Salem - Busway") == "salem busway"
    assert normalize_stop_name("Boat-Long") == "boat long"


def test_platform_and_single_stop_renames_are_not_clear_changes():
    renamed = _detail(
        removed_stops=[{"stop_id": "WR-0329-02", "stop_name": "Haverhill", "arrival": "17:30:00", "departure": "17:30:00"}],
        added_stops=[{"stop_id": "WR-0329-01", "stop_name": "Haverhill", "arrival": "17:30:00", "departure": "17:30:00"}],
    )
    assert stop_pattern_changed(renamed) is False
    assert clear_passenger_change(renamed) is False

    directional = _detail(
        removed_stops=[{"stop_id": "WR-0062-B3", "stop_name": "Wyoming Hill - Main St @ W Wyoming Ave", "arrival": "22:40:00", "departure": "22:40:00"}],
        added_stops=[{"stop_id": "WR-0062-B2", "stop_name": "Wyoming Hill - Main St @ E Wyoming Ave", "arrival": "22:40:00", "departure": "22:40:00"}],
    )
    assert stop_pattern_changed(directional) is False

    busway = _detail(
        removed_stops=[{"stop_id": "37150", "stop_name": "Salem", "arrival": "24:48:00", "departure": "24:48:00"}],
        added_stops=[{"stop_id": "ER-0168-B", "stop_name": "Salem - Busway", "arrival": "24:48:00", "departure": "24:48:00"}],
    )
    assert stop_pattern_changed(busway) is False
    assert clear_passenger_change(busway) is False

    single_unrelated = _detail(
        removed_stops=[{"stop_id": "A", "stop_name": "Main St", "arrival": "08:00:00", "departure": "08:00:00"}],
        added_stops=[{"stop_id": "B", "stop_name": "Elm St", "arrival": "08:00:00", "departure": "08:00:00"}],
    )
    assert stop_pattern_changed(single_unrelated) is False


def test_removed_added_multiple_replaced_and_reordered_stops_are_clear_changes():
    removed = _detail(removed_stops=[{"stop_id": "Boat-George", "stop_name": "Georges Island"}])
    assert stop_pattern_changed(removed) is True
    assert clear_passenger_change(removed) is True
    added = _detail(added_stops=[{"stop_id": "2071", "stop_name": "Harvard"}])
    assert clear_passenger_change(added) is True
    reordered = _detail(stop_reordered=True)
    assert stop_pattern_changed(reordered) is True
    assert clear_passenger_change(reordered) is True
    reroute = _detail(
        removed_stops=[
            {"stop_id": "249", "stop_name": "B St @ Silver St", "arrival": "23:26:00", "departure": "23:26:00"},
            {"stop_id": "250", "stop_name": "B St @ W 5th St", "arrival": "23:26:00", "departure": "23:26:00"},
        ],
        added_stops=[
            {"stop_id": "153", "stop_name": "W Broadway @ B St", "arrival": "23:26:00", "departure": "23:26:00"},
            {"stop_id": "154", "stop_name": "W Broadway @ D St", "arrival": "23:26:00", "departure": "23:26:00"},
        ],
    )
    assert stop_pattern_changed(reroute) is True


def test_time_delta_threshold_is_sixty_seconds():
    small = _detail(time_differences=[{"departure_delta": 59, "arrival_delta": -59}])
    assert clear_passenger_change(small) is False
    large = _detail(time_differences=[{"departure_delta": 60}])
    assert clear_passenger_change(large) is True
    # Even a 1:1 stop replacement with unchanged times is not clear, but a >=60 s time shift is.
    shifted_rename = _detail(
        removed_stops=[{"stop_id": "A", "stop_name": "Salem", "arrival": "10:00:00", "departure": "10:00:00"}],
        added_stops=[{"stop_id": "B", "stop_name": "Salem - Busway", "arrival": "10:05:00", "departure": "10:05:00"}],
        time_differences=[{"departure_delta": 300}],
    )
    assert stop_pattern_changed(shifted_rename) is False
    assert clear_passenger_change(shifted_rename) is True


def test_candidate_score_prefers_full_descriptor_and_clear_stop_change():
    plain = _detail(time_differences=[{"departure_delta": 30}])
    clear = _detail(removed_stops=[{"stop_id": "X", "stop_name": "Island"}])
    assert _candidate_score(clear, True) > _candidate_score(clear, False) > _candidate_score(plain, False)
    renamed = _detail(
        removed_stops=[{"stop_id": "A", "stop_name": "Haverhill", "arrival": "17:30:00", "departure": "17:30:00"}],
        added_stops=[{"stop_id": "B", "stop_name": "Haverhill - Busway", "arrival": "17:30:00", "departure": "17:30:00"}],
    )
    assert _candidate_score(renamed, True) < _candidate_score(clear, True)
