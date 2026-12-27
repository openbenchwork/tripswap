# TripSwap historical schedule-transition report

Dataset: MBTA historical GTFS archive — 51 pinned feeds, 50 transitions evaluated.

Selection rule: Feeds in the pinned archived_feeds.txt snapshot with feed_start_date >= 2022-01-01, sorted ascending by feed_start_date; N=542; selected indices round(i*(N-1)/50) for i=0..50; adjacent selected feeds form 50 transitions.

## Summary

| Metric | Value |
| --- | --- |
| Transitions evaluated | 50 |
| Transitions with >=1 collision (same trip_id, layout diff, common active date) | 29 |
| Transitions with >=1 full-descriptor collision | 28 |
| Total common trip IDs across transitions | 2352267 |
| Same-ID layout-retargeted trips (no date intersection required) | 29273 |
| Same-ID calendar-only changes | 1841320 |
| Collisions with a common active service date | 26927 |
| Full-descriptor collisions (same route, direction and first time) | 26891 |
| High-confidence analytic collisions | 10765 |
| Synthetic protobuf messages evaluated | 695 |
| Analytic-vs-evaluation mismatches | 0 |

## Collision categories (trip/transition candidates; categories can overlap)

| Flag | Count |
| --- | --- |
| route_changed | 6 |
| direction_changed | 0 |
| active_dates_changed | 22916 |
| frequencies_changed | 0 |
| stop_ids_changed | 14576 |
| stop_added | 10073 |
| stop_removed | 8914 |
| stop_reordered | 0 |
| stop_sequence_renumbered | 12282 |
| times_changed | 275 |

## Transitions

| # | Old feed | New feed | Common IDs | Collisions | Full descriptor | Stops changed | Times changed | Synthetic silent |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | 20220103 | 20220302 | 38951 | 3 | 0 | 3 | 0 | 12 |
| 1 | 20220302 | 20220325 | 55042 | 1508 | 1508 | 1508 | 0 | 25 |
| 2 | 20220325 | 20220430 | 45670 | 572 | 572 | 572 | 0 | 25 |
| 3 | 20220430 | 20220602 | 39023 | 90 | 90 | 89 | 1 | 20 |
| 4 | 20220602 | 20220720 | 37049 | 6167 | 6167 | 438 | 0 | 25 |
| 5 | 20220720 | 20220823 | 25171 | 442 | 442 | 442 | 0 | 25 |
| 6 | 20220823 | 20220923 | 70989 | 614 | 614 | 614 | 0 | 25 |
| 7 | 20220923 | 20221104 | 63827 | 30 | 30 | 2 | 30 | 25 |
| 8 | 20221104 | 20221213 | 27926 | 388 | 388 | 388 | 0 | 25 |
| 9 | 20221213 | 20230131 | 63302 | 382 | 382 | 382 | 0 | 25 |
| 10 | 20230131 | 20230312 | 2885 | 0 | 0 | 0 | 0 | 0 |
| 11 | 20230312 | 20230408 | 64101 | 0 | 0 | 0 | 0 | 0 |
| 12 | 20230408 | 20230519 | 56942 | 25 | 25 | 22 | 3 | 25 |
| 13 | 20230519 | 20230620 | 34967 | 22 | 2 | 2 | 20 | 20 |
| 14 | 20230620 | 20230721 | 33819 | 0 | 0 | 0 | 0 | 0 |
| 15 | 20230721 | 20230830 | 1822 | 0 | 0 | 0 | 0 | 0 |
| 16 | 20230830 | 20230922 | 75640 | 111 | 111 | 111 | 0 | 25 |
| 17 | 20230922 | 20231114 | 59062 | 6561 | 6554 | 0 | 8 | 22 |
| 18 | 20231114 | 20231215 | 24387 | 0 | 0 | 0 | 0 | 0 |
| 19 | 20231215 | 20240125 | 55718 | 0 | 0 | 0 | 0 | 0 |
| 20 | 20240125 | 20240304 | 35154 | 35 | 35 | 35 | 0 | 25 |
| 21 | 20240304 | 20240405 | 27302 | 1 | 1 | 1 | 0 | 5 |
| 22 | 20240405 | 20240517 | 42574 | 9 | 9 | 7 | 7 | 24 |
| 23 | 20240517 | 20240703 | 1859 | 0 | 0 | 0 | 0 | 0 |
| 24 | 20240703 | 20240807 | 34101 | 0 | 0 | 0 | 0 | 0 |
| 25 | 20240807 | 20240925 | 1653 | 0 | 0 | 0 | 0 | 0 |
| 26 | 20240925 | 20241025 | 62085 | 297 | 297 | 297 | 0 | 25 |
| 27 | 20241025 | 20241208 | 30712 | 59 | 59 | 59 | 0 | 25 |
| 28 | 20241208 | 20250128 | 59298 | 1787 | 1781 | 1787 | 4 | 20 |
| 29 | 20250128 | 20250305 | 40416 | 0 | 0 | 0 | 0 | 0 |
| 30 | 20250305 | 20250404 | 25803 | 176 | 176 | 176 | 85 | 25 |
| 31 | 20250404 | 20250513 | 44372 | 0 | 0 | 0 | 0 | 0 |
| 32 | 20250513 | 20250608 | 33954 | 0 | 0 | 0 | 0 | 0 |
| 33 | 20250608 | 20250715 | 35041 | 220 | 220 | 220 | 105 | 25 |
| 34 | 20250715 | 20250807 | 36939 | 0 | 0 | 0 | 0 | 0 |
| 35 | 20250807 | 20250904 | 86990 | 12 | 12 | 5 | 12 | 25 |
| 36 | 20250904 | 20251021 | 81314 | 0 | 0 | 0 | 0 | 0 |
| 37 | 20251021 | 20251127 | 68448 | 1370 | 1370 | 1370 | 0 | 25 |
| 38 | 20251127 | 20251231 | 112351 | 318 | 318 | 318 | 0 | 23 |
| 39 | 20251231 | 20260212 | 87593 | 0 | 0 | 0 | 0 | 0 |
| 40 | 20260212 | 20260314 | 51701 | 0 | 0 | 0 | 0 | 0 |
| 41 | 20260314 | 20260407 | 1692 | 0 | 0 | 0 | 0 | 0 |
| 42 | 20260407 | 20260513 | 77243 | 2038 | 2038 | 2038 | 0 | 25 |
| 43 | 20260513 | 20260610 | 45052 | 0 | 0 | 0 | 0 | 0 |
| 44 | 20260610 | 20260714 | 75966 | 1017 | 1017 | 1017 | 0 | 25 |
| 45 | 20260714 | 20260810 | 74805 | 0 | 0 | 0 | 0 | 0 |
| 46 | 20260810 | 20260909 | 1951 | 0 | 0 | 0 | 0 | 0 |
| 47 | 20260909 | 20261007 | 113769 | 1439 | 1439 | 1439 | 0 | 25 |
| 48 | 20261007 | 20261116 | 84752 | 1234 | 1234 | 1234 | 0 | 25 |
| 49 | 20261116 | 20261217 | 1084 | 0 | 0 | 0 | 0 | 0 |

## High-confidence examples

### 20241208 -> 20250128 · trip `67253643`

- Service date: 2025-02-18 (4 common active dates)
- Route: 33 -> 33; direction 0 -> 0
- First departure: 08:07:00 -> 08:07:00; stops: 27 -> 38
- Flags: active_dates_changed, stop_ids_changed, stop_removed, stop_added
- Old archive: https://cdn.mbtace.com/archive/20241208.zip (sha256 `f29114007f9136758946f210cf85f07eddaa49d4976c0858f9368135c6107605`)
- New archive: https://cdn.mbtace.com/archive/20250128.zip (sha256 `d0d8153873a3b600cc4ced3b87df949718b44808b038e91a66603c0471ee3429`)

### 20250807 -> 20250904 · trip `Boat-F1-1440-Long-BF2H-B-Weekday-Fall-25`

- Service date: 2025-10-13 (44 common active dates)
- Route: Boat-F1 -> Boat-F1; direction 0 -> 0
- First departure: 14:40:00 -> 14:40:00; stops: 3 -> 4
- Flags: active_dates_changed, stop_ids_changed, stop_added, times_changed
- Old archive: https://cdn.mbtace.com/archive/20250807.zip (sha256 `9c0c56c2e6a97d51fb281a6b5e4a85a4c8785b9397d63bfdf6cb589029ee2f73`)
- New archive: https://cdn.mbtace.com/archive/20250904.zip (sha256 `0530bde49c31b2d80c71e74afdb61e15fb3d913998e41ee56655266e4b940b09`)

### 20220325 -> 20220430 · trip `51092156`

- Service date: 2022-05-02 (34 common active dates)
- Route: 11 -> 11; direction 0 -> 0
- First departure: 23:20:00 -> 23:20:00; stops: 34 -> 31
- Flags: active_dates_changed, stop_ids_changed, stop_removed, stop_added
- Old archive: https://cdn.mbtace.com/archive/20220325.zip (sha256 `0a823a3991ca97acb0455bc9eae79cb8bd9873094f4bf90bbab4abf9f85526d8`)
- New archive: https://cdn.mbtace.com/archive/20220430.zip (sha256 `58fa46dd37eca55eed0358949625bcaeb830584f8607424e993fcf348a633090`)

### 20240405 -> 20240517 · trip `Boat-F6-0630-Winthrop-BWN-01-Weekday-Summer-24`

- Service date: 2024-05-17 (20 common active dates)
- Route: Boat-F6 -> Boat-F6; direction 1 -> 1
- First departure: 06:30:00 -> 06:30:00; stops: 4 -> 5
- Flags: active_dates_changed, stop_ids_changed, stop_added, times_changed
- Old archive: https://cdn.mbtace.com/archive/20240405.zip (sha256 `18be211a59fd119511f0c2ab9fdc9df64a82c065bc8bda3428b61a15bd87b9ae`)
- New archive: https://cdn.mbtace.com/archive/20240517.zip (sha256 `56457b6f3b8584c10e16f829bb931f20383b52343dde78099143342aa8a0b86e`)

### 20251021 -> 20251127 · trip `71701033`

- Service date: 2025-11-28 (1 common active dates)
- Route: 71 -> 71; direction 0 -> 0
- First departure: 08:02:00 -> 08:02:00; stops: 22 -> 20
- Flags: active_dates_changed, stop_ids_changed, stop_removed
- Old archive: https://cdn.mbtace.com/archive/20251021.zip (sha256 `b669a3e3538f8717ab8335e751a2c42d9da7194a6d569f02c4bd88ec53b6aa50`)
- New archive: https://cdn.mbtace.com/archive/20251127.zip (sha256 `a85a605250e4b82a1589e311ecc22dd5d33617677d34299c7b83070d3b96a6d4`)

## Synthetic protobuf evaluation counts

| Variant | Status counts |
| --- | --- |
| cancel_minimal | SILENT_RETARGET: 139 |
| cancel_route_date | SILENT_RETARGET: 139 |
| cancel_full_descriptor | SILENT_RETARGET: 133, VALID_OLD_ONLY: 6 |
| delay_stop_sequence | SILENT_RETARGET: 135, VALID_OLD_ONLY: 4 |
| skip_stop_id | SILENT_RETARGET: 125, VALID_OLD_ONLY: 14 |

## Caveats

- MBTA's archive is curated: feed_info dates were adjusted and erroneous feeds were replaced rather than added.
- Selected feeds are adjacent in the systematic sample, not necessarily consecutive archive entries.
- Counts describe exposure to silent retargeting in archived schedule pairs, not observed passenger incidents.
- All realtime messages in this study are generated synthetically from the old schedule and replayed against both schedules.
