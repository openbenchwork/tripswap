# TripSwap methodology

## 1. Problem statement and terms

A static GTFS schedule is republished periodically. GTFS-Realtime (RT) messages
reference static trips by ID (`TripDescriptor.trip_id`, optionally `route_id`,
`direction_id`, `start_date`, `start_time`). IDs are only unique inside one
schedule publication; a trip ID can be reused for a different journey or swap
meaning after a publication.

For an RT message M and two schedules A (old) and B (new), TripSwap answers:

1. Is each referenced entity semantically **valid** against A? Against B?
2. If valid in both, does the entity refer to the **same passenger journey**
   under both schedules?
3. If valid in both but the journey differs, the message is a
   **silent retarget**: ordinary referential validation accepts it in both
   schedules, yet applying it under the wrong schedule changes which journey is
   cancelled, delayed, skipped or alerted.
4. If valid in only one schedule, the mismatch is detectable by referential
   validation alone (`VALID_OLD_ONLY`: valid in A, invalid in B; `VALID_NEW_ONLY`:
   valid in B, invalid in A).

All realtime payloads are real GTFS-Realtime protobuf bytes
(`gtfs-realtime-bindings==3.0.0`, `protobuf==7.37.1`).

## 2. Static GTFS loading

`Schedule.from_zip()` streams `stop_times.txt` into a temporary SQLite index
(`trip_id, seq, arr, dep, stop_id`, index on `(trip_id, seq)`), while small
tables (`agency`, `routes`, `trips`, `stops`, `calendar`, `calendar_dates`,
`frequencies`, `feed_info`) live in memory. This keeps a full MBTA feed
(3–5 million stop_times rows) at roughly 300–600 MB peak RSS instead of
materialising Python objects.

- **Times**: `H:MM:SS`/`HH:MM:SS` parsed to integer seconds since service-day
  midnight; hours may exceed 24 (e.g. `24:10:00` = 87,000 s). Blank
  arrival/departure fields are stored as `-1`.
- **Service dates**: `calendar.txt` weekly patterns expanded over
  `[start_date, end_date]` (span capped at 3,660 days); `calendar_dates.txt`
  rows are then applied in file order (`exception_type=1` adds, `2` removes).
  Services that exist only in `calendar_dates.txt` are supported.
- **Service day vs clock day**: a service date D with a `25:00:00` departure
  runs at 01:00 on clock day D+1. All comparisons use seconds since service-day
  midnight, never wall-clock strings or lexicographic order.
- **Frequencies**: `frequencies.txt` rows are parsed (`start_time`, `end_time`,
  `headway_secs`, `exact_times`) and included in trip signatures.
- **Timezone**: the first `agency_timezone` (default `UTC` if no `agency.txt`)
  converts message header timestamps to local service dates.
- **Duplicates/ordering**: stop_times are ordered by `stop_sequence` regardless
  of file order; duplicate sequences keep the first row. Stop_times referencing
  unknown trip IDs are ignored with a warning. Duplicate trip/route/stop IDs
  keep the first row with a warning.
- **Feed metadata**: `feed_info.feed_version` (optional) and the ZIP SHA-256
  are recorded; the 8-hex `variant_digest` follows the Multiple Feed Variants
  gist (first 4 bytes of SHA-256).

## 3. Semantic trip signatures

For each trip, `TripSignature` contains:

- `route_id` and `direction_id` (metadata; `direction_id` is not part of the
  layout hash),
- `active_dates`: sorted set of service dates resolved from calendar and
  exceptions,
- `stop_times`: ordered tuple of `(stop_sequence, stop_id, arrival, departure)`,
- `frequencies`: ordered frequency windows.

Canonical hashes (SHA-256, versioned prefixes, delimiter-escaped fields):

- `layout_hash` = hash(route_id, stop_times, frequencies) — the journey ignoring
  calendar;
- `calendar_hash` = hash(sorted active dates);
- `semantic_hash` = hash(layout_hash, calendar_hash).

`trip_headsign`, `block_id`, `shape_id` and other descriptive fields are
excluded: they do not change which stops/times a passenger experiences.

## 4. Matching trips across schedules

`compare_schedules(A, B)` computes lightweight per-trip `LayoutSummary` records
from one ordered SQLite scan, then fingerprints each trip using its service's
calendar hash. It reports:

- `same_id_unchanged` / `same_id_retargeted` (the same ID in both schedules has
  a different semantic hash):
  - `same_id_layout_retargeted`: route/stops/times/frequencies differ;
  - `same_id_calendar_only`: layout same, active dates differ;
  - `same_id_layout_retargeted_with_common_service_date`: layout differs and
    there is at least one date active in both schedules.
- **Exact semantic matches** across IDs: old trip fingerprint equals a new trip
  fingerprint. If an old trip ID exists in both schedules but its old journey
  moved to another new ID, it is counted as `exact_journey_moved_to_other_id`;
  if the old ID disappeared and the journey persists under another ID it is a
  `renamed_exact_match`.
- **Layout-only matches** (`only_layout_matches`): same journey layout but
  different active dates.
- **Ambiguity**: when an old trip has more than one candidate under its
  fingerprint (or layout fallback), `ambiguous_old_ids` records it; trips whose
  semantic definition is duplicated inside old/new feeds are recorded in
  `duplicate_semantic_old_ids` / `duplicate_semantic_new_ids`. RT entities
  referencing any of these IDs get `ambiguous_match=true`.
- **Swapped IDs**: pairs `(t1, t2)` in both feeds where `old_fp[t1] ==
  new_fp[t2]`, `old_fp[t2] == new_fp[t1]`, and `old_fp[t1] != new_fp[t1]`.
- `describe_trip_change(old, new, id)` produces flags (`route_changed`,
  `direction_changed`, `active_dates_changed`, `frequencies_changed`,
  `stop_ids_changed`, `stop_added`, `stop_removed`, `stop_reordered`,
  `stop_sequence_renumbered`, `times_changed`) and stop/time details.

## 5. Validity rules

Rules are aligned with the CUTR/MobilityData GTFS-Realtime validator rule set
(`RULES.md`, 48 error sections inspected) where they fit a static comparison,
plus project-specific rules. Header issues are warnings, not entity
invalidations, because entity semantics are the unit of classification.

### Trip descriptor and frequency rules

| Code | Meaning |
|---|---|
| `E003_TRIP_NOT_FOUND` | `trip_id` missing or not in static schedule |
| `E004_ROUTE_NOT_FOUND` | `route_id` not in `routes.txt` |
| `E024_DIRECTION_MISMATCH` | `direction_id` differs from static `trips.direction_id` |
| `E035_TRIP_ROUTE_MISMATCH` | `trip.route_id` differs from static trip route |
| `E016_ADDED_TRIP_EXISTS` | `ADDED`/`NEW` trip_id already exists in static feed |
| `TS002_ADDED_TRIP_ID_REQUIRED` | `ADDED`/`NEW` without trip_id (project rule) |
| `E020_INVALID_START_TIME` / `E021_INVALID_START_DATE` | malformed `H:MM:SS` / `YYYYMMDD` |
| `E023_START_TIME_MISMATCH` | non-frequency `start_time` differs from first static arrival (or departure if arrival blank) |
| `E023_START_TIME_UNVERIFIABLE` | start_time given but trip has no first time |
| `TS001_SERVICE_DATE_NOT_ACTIVE` | `start_date` is not an active service date for the trip (project rule) |
| `E006_FREQ_MISSING_START_TIME` / `E006_FREQ_MISSING_START_DATE` | frequency-based trip missing required descriptor fields |
| `E019_FREQ_START_TIME_OUT_OF_WINDOW` / `E019_FREQ_START_TIME_NOT_ALIGNED` | start_time outside all frequency windows / not a headway multiple for `exact_times=1` |
| `E013_FREQ0_SCHEDULED_RELATIONSHIP` | explicit `SCHEDULED` on `exact_times=0` frequency trip |
| `E_UNKNOWN_SCHEDULE_RELATIONSHIP` | unknown TripDescriptor enum value |

`SCHEDULED`, `CANCELED`, `REPLACEMENT`, `DUPLICATED`, `DELETED` reference a
static trip. `ADDED` and `NEW` are free trips: trip_id must not exist in the
static feed, optional route must exist, and stop updates are validated against
`stops.txt` plus event/ordering rules; `NEW`/`REPLACEMENT` require complete
stop updates (`TS003_NEW_TRIP_STU_INCOMPLETE`). `UNSCHEDULED` with an existing
static trip follows frequency rules; without one it is treated as a free trip.
`DUPLICATED`/`REPLACEMENT` skip the first-arrival `start_time` check.

### TripUpdate stop-time rules

| Code | Meaning |
|---|---|
| `E041_NO_STOP_TIME_UPDATES` | `SCHEDULED`/`UNSCHEDULED` TripUpdate has no stop_time_update |
| `E040_STU_NO_STOP_REF` | stop_time_update has neither stop_sequence nor stop_id |
| `E051_STU_UNKNOWN_SEQUENCE` | stop_sequence not in the trip |
| `E045_STU_STOP_SEQUENCE_MISMATCH` | stop_sequence and stop_id disagree |
| `E045_STU_STOP_NOT_IN_TRIP` | stop_id exists but is not served by the trip |
| `E011_STU_UNKNOWN_STOP` | stop_id not in `stops.txt` |
| `E009_STOP_REPEATED_NEEDS_SEQUENCE` | stop_id-only update for a stop visited more than once |
| `E036_DUPLICATE_STOP_SEQUENCE` / `E002_STU_NOT_SORTED` | stop updates not strictly increasing |
| `E043_STU_MISSING_EVENTS` | `SCHEDULED` stop update has neither arrival nor departure |
| `E044_STU_EVENT_MISSING_DELAY_OR_TIME` | event present but neither delay nor time |
| `E042_NO_DATA_WITH_EVENTS` | `NO_DATA` stop update carries arrival/departure |
| `E025_DEPARTURE_BEFORE_ARRIVAL` | absolute departure time earlier than arrival time |
| `E001_NOT_POSIX_TIME` | negative absolute event time |
| `E013_STU_UNSCHEDULED_REQUIRES_TRIP_UNSCHEDULED` | stop update `UNSCHEDULED` without trip-level `UNSCHEDULED` |
| `E_STU_UNKNOWN_RELATIONSHIP` | unknown StopTimeUpdate enum |

Warnings: both delay and time set (`W_EVENT_DELAY_AND_TIME`, time takes
precedence per spec), unverifiable direction (`W_DIRECTION_UNVERIFIED`).

### Alert and VehiclePosition rules

- Alert: `E032` no informed_entity; `E033` selector with no specifier;
  `E004`/`E011`/`E034` unknown route/stop/agency; trip selectors reuse trip
  descriptor validation; `E030_ALERT_TRIP_ROUTE_MISMATCH` when selector
  `route_id` differs from the trip's route; selector `stop_id` must be served
  by the trip.
- VehiclePosition: trip descriptor validation; optional `stop_id` must exist
  and be served by the trip; `current_stop_sequence` must exist in the trip;
  position latitude/longitude range (`E026_INVALID_POSITION`).
- Header warnings: `E038` invalid/missing version, `E048` missing timestamp,
  `E049` missing incrementality, `W_DIFFERENTIAL_UNSUPPORTED` for
  `DIFFERENTIAL`.

## 6. Service date resolution

For each entity, per schedule:

1. If `TripDescriptor.start_date` is present and valid, it defines the service
   date (entity-level dates override the message fallback).
2. Otherwise the fallback is `--service-date` if supplied, else the header
   timestamp converted to the schedule's agency timezone.
3. Otherwise no service date is used: service-day activity is not checked and
   the full active-date set participates in the effect.

If `start_date` is present but malformed or inactive, the entity is invalid for
that schedule.

## 7. Effect key and classification

For every valid side, TripSwap constructs a canonical effect key:

- **Static trip update**: schedule relationship, journey (
  `route_id`, stop_times, frequencies, and service date if known; or full
  active-date tuple if no date context), plus the message-defined start time
  for frequency/duplicated/replacement trips, trip-level delay, and resolved
  stop targets. A stop target resolves stop_sequence/stop_id against the static
  trip and records the target stop, scheduled arrival/departure, relationship
  and arrival/departure event specs. `CANCELED`/`DELETED` ignore stop updates
  (trip-level relationship takes precedence per GTFS-RT).
- **Free trip** (`ADDED`/`NEW`/free `UNSCHEDULED`): descriptor fields plus
  message-defined stop updates.
- **Alert**: ordered selector tuple with static/free trip journeys or
  route/stop/agency selectors.
- **VehiclePosition**: trip journey + `stop_id` (with matching sequences) +
  `current_stop_sequence` (with mapped stop/time), or position-only identity.

Classification for one entity:

| Valid in old | Valid in new | Effect keys | Status |
|---|---|---|---|
| yes | yes | equal | `EQUIVALENT` |
| yes | yes | differ | `SILENT_RETARGET` |
| yes | no | — | `VALID_OLD_ONLY` (invalid in new) |
| no | yes | — | `VALID_NEW_ONLY` (invalid in old) |
| no | no | — | `INVALID_BOTH` |
| unsupported entity type | — | — | `UNSUPPORTED` |

Additional flags:

- `calendar_mismatch=true` when both valid and equivalent on the evaluated
  date, but the full semantic hashes (including all active dates) differ.
  Without a date context, differing active-date sets make the effect keys
  differ, producing `SILENT_RETARGET` (a cancellation applies to a different
  set of days).
- `ambiguous_match=true` when any referenced trip ID is in the ambiguous /
  duplicate lists from `compare_schedules`.

Message-level status precedence: `SILENT_RETARGET` > `VALID_OLD_ONLY` >
`VALID_NEW_ONLY` > `INVALID_BOTH` > `EQUIVALENT`; `EMPTY` for zero entities,
`DECODE_ERROR` for invalid protobuf, `UNSUPPORTED` when only unsupported entity
types exist.

### feed_version relation

`FeedHeader.feed_version` (optional) is compared with both schedules'
`feed_info.feed_version` values: `absent`, `matches_old_only`,
`matches_new_only`, `matches_both`, or `matches_neither`; whether both
schedules share the same version is also recorded. The relation does not change
the status; it shows whether the stale-RT scenario is attributable.

## 8. Minimization

`minimize_repro(old_tables, new_tables, message, service_date, target_status)`
uses a greedy predicate-preserving removal loop (max 4 passes):

1. remove trips not referenced by the message (and never protected referenced
   trip IDs);
2. remove stop_times (at least one row per remaining trip is kept);
3. remove unused routes, stops, frequencies, and service rows;
4. compact each remaining service's calendar/calendar_dates to
   `calendar_dates` add rows for the pinned service dates that matter;
5. repeat until no removal preserves the verdict.

The predicate re-materializes both schedules from tables and re-runs the full
evaluator on the real protobuf bytes, requiring the message-level status and
the per-entity status list to match the original. The bloated fixture goes from
27 trips / 81 stop_times / 4 routes / 11 stops / 5 calendar rows / 2 frequency
rows to 1 trip / 1 stop_time / 1 route / 1 stop / 1 calendar_dates row per
schedule in 0.2 s. The minimizer works on in-memory GTFS tables (fixture-sized
or pre-filtered feeds); the CLI guards at 1,000,000 stop_times rows. Greedy
removal is not a proof of global minimality.

## 9. Fixture corpus

`experiments/generate_fixtures.py` deterministically writes 65 fixtures
(`fixtures/corpus/*.json`, `fixtures/manifest.json`): 33 expected
`SILENT_RETARGET` fixtures and 32 clean controls. Categories: `swapped_ids` (7),
`reused_ids` (5), `service_day_exceptions` (7), `extended_hours` (5),
`stop_sequence_changes` (9), `ambiguous_matches` (2), `frequencies` (5),
`feed_version` (3), `multi_entity` (1), `minimization` (1), `clean_controls`
(20). Fixtures are materialized to deterministic GTFS ZIP bytes and real
protobuf bytes for evaluation. Observed message statuses (all 65 pass): 33
`SILENT_RETARGET`, 8 `EQUIVALENT`, 13 `VALID_OLD_ONLY`, 5 `VALID_NEW_ONLY`, 5
`INVALID_BOTH`, 1 `EMPTY`.

## 10. Historical evaluation design

### Sampling

- Source: MBTA historical GTFS archive (`cdn.mbta.com/archive/archived_feeds.txt`),
  snapshot `experiments/mbta_archived_feeds_20261227.txt` (SHA-256
  `2e0d71f39ce17a05543d21af624ae41361c4302b7ce46bae56503a67230b33b2`).
- Rule (fixed before evaluating): feeds with `feed_start_date >= 2022-01-01`
  sorted by date (N = 542); indices `round(i*(N-1)/50)` for `i=0..50`; adjacent
  selected feeds form 50 transitions (51 archives, ~895 MB total). Every
  archive is fetched from MBTA (or reused from `.runtime/feeds`) and verified
  against its pinned SHA-256.
- This is a systematic sample across the archive, not a random sample of
  agencies or of all publications; selected feeds are adjacent in the sample,
  not necessarily consecutive archive entries. MBTA's archive is curated
  (feed dates adjusted; erroneous feeds replaced), so counts are exposure in
  archived pairs, not live incident counts.

### Collision metrics

- `same_id_layout_retargeted`: same `trip_id` in both feeds with different
  `layout_hash`.
- `collisions_with_common_service_date`: subset with at least one active service
  date in both schedules.
- `full_descriptor_collisions`: subset with same route, same direction, and same
  first arrival time, so a descriptor with `trip_id`, `route_id`,
  `direction_id`, `start_date`, `start_time` validates in both.
- `clear_passenger_change_collisions` (substantive): clear stop-pattern change
  beyond platform/stop relocations: stop added or removed (stop count changes),
  stops reordered, ≥2 stops replaced at equal count with unrelated normalized
  names, or a matched stop time delta ≥ 60 s. Normalization lowercases, strips
  punctuation and directional/platform tokens (N/S/E/W/opp/inbound/outbound),
  and treats containment as related; single 1:1 stop replacements and
  platform/directional/containment renames (e.g. "Salem" → "Salem - Busway",
  W/E directional variants) are excluded. Used for kill criterion K1.
- `high_confidence_analytic`: full-descriptor AND clear passenger-visible
  change. Example selection additionally requires the replayed full-descriptor
  protobuf to be `SILENT_RETARGET` with `valid_old = valid_new = true`.

Per transition, the top `synthetic_limit=5` collision candidates by a
deterministic clarity score are replayed with five synthetic protobuf
variants generated from the old schedule: `cancel_minimal` (trip_id only,
date from header timestamp at noon UTC on the first common date),
`cancel_route_date` (adds old route + start_date), `cancel_full_descriptor`
(adds direction + start_time = old first arrival), `delay_stop_sequence`
(+300 s at the old middle stop_sequence), and `skip_stop_id` (SKIPPED at the
old middle stop_id). Analytic full-descriptor flags are cross-checked against
actual protobuf evaluation; mismatches are counted (expected 0).

### High-confidence examples and manual review

Up to five examples are selected deterministically from verified candidates,
preferring distinct transitions and routes. Each example records pinned archive
URLs/SHA-256, service date, full stop/time diff, generation metadata, and all
five protobuf messages (hex + SHA-256 + evaluation). A manual review of every
reported example is recorded in `reports/high-confidence-review.json` with an
explicit checklist (archive hashes, full descriptor valid both, active date,
passenger-visible difference, replayed status). The gate requires review
coverage of all reported examples and precision ≥ 95%.

## 11. Prior-art check

`experiments/check_prior_art.py` clones `niyalist/gtfs-semantic-diff` at pinned
commit `c8a971e8fa8ebb1ee48f2e711d69863170d8804d`, scans all 47 Python source
files, `pyproject.toml` and `README.md` for GTFS-Realtime/protobuf symbols
(0 hits), extracts CLI commands (`fetch`, `compare`, `identity`), and hashes
the Multiple Feed Variants gist, CUTR `RULES.md`, the veodyn README and the
official GTFS-Realtime reference. It concludes that the pinned static-diff tool
does not consume GTFS-Realtime protobuf, so it cannot produce TripSwap's
per-message dual-schedule classification with a configuration change. This is
a bounded check, not proof of universal novelty; CUTR/MobilityData and veodyn
validators were inspected as documentation/rules, not executed.

## 12. Limits and non-claims

- Simulated GTFS-Realtime messages (fixtures and historical replay) are **not**
  evidence that any agency published such an update or that passengers were
  affected. "Candidate; not maintainer-confirmed" applies to real-feed
  collisions.
- The evaluator covers a subset of CUTR rules (no GTFS-RT freshness, vehicle
  position/shape, occupancy, or differential-feed state checks); alert and
  vehicle handling is basic; `NEW`/`DELETED`/`DUPLICATED`/`REPLACEMENT` follow
  the bindings' enum numbers and limited rules documented above.
- A single agency timezone per feed is used; multi-agency feeds with differing
  timezones are not specially handled.
- Stop IDs matter: a stop_id change with identical (or directional/containment
  related) stop name and time, or a single 1:1 stop replacement, is counted as a
  layout collision in matching, but excluded from "clear passenger-visible"
  high-confidence examples.
- Full historical reports regenerate deterministically from the pinned archive
  cache; rebuilding requires ~895 MB of downloads and ~10–25 minutes single
  process, below 2 GB RSS.
