# Changelog

All notable changes to TripSwap are documented in this file.

## v0.1.0 — 2026-12-27

First gated release.

### Added

- Static GTFS loader (`tripswap.gtfs`): reads ZIP archives or in-memory tables,
  resolves `calendar.txt` + `calendar_dates.txt` exceptions, parses `>24:00:00`
  service-day times, reads `frequencies.txt` and optional `feed_info.txt`
  (`feed_version`, dates), keeps `stop_times` in a disk-backed SQLite index for
  bounded memory, and writes byte-deterministic GTFS ZIPs.
- Semantic trip signatures (route, stop sequence, arrival/departure times,
  active service dates, frequencies) and cross-schedule matching with explicit
  ambiguity marking (`ambiguous_*_ids`, duplicate semantic definitions, swapped
  ID pairs, renamed semantic matches, layout-only matches).
- GTFS-Realtime protobuf handling with `gtfs-realtime-bindings==3.0.0` /
  `protobuf==7.37.1`: build/decode `FeedMessage` entities (`TripUpdate`,
  `Alert`, `VehiclePosition`), synthetic cancel/delay/skip generation.
- Dual-schedule evaluator (`tripswap.evaluate`): CUTR-inspired validity checks
  (E001-E051 subset) plus service-date rules, and effect comparison producing
  `SILENT_RETARGET`, `EQUIVALENT`, `VALID_OLD_ONLY`, `VALID_NEW_ONLY`,
  `INVALID_BOTH` per entity, with feed_version relation and ambiguity flags.
- Greedy repro minimizer (`tripswap.minimize`) that strips unrelated trips,
  stop_times, routes, stops, frequencies and compacts calendars while preserving
  the evaluation status (e.g. 27 trips / 81 stop_times → 1 / 1 for the bloated
  fixture).
- Deterministic fixture corpus (`fixtures/corpus/`, 65 fixtures: 33
  silent-retarget fixtures + 32 clean controls) covering swapped IDs, reused
  IDs, service-day exceptions, `>24h` times, stop-sequence changes, ambiguous
  matches, frequencies, feed_version cases, timezone handling, alerts, vehicle
  positions, multi-entity messages and minimization.
- CLI (`tripswap`): `digest`, `diff`, `replay`/`evaluate`, `generate-rt`,
  `minimize`, `materialize-fixture`, `corpus`, `historical`.
- Reports: JSON, standalone HTML, JUnit XML, CSV and Markdown for fixtures,
  replay and pinned historical evaluation.
- Historical evaluation of 51 pinned MBTA GTFS archives (50 transitions) with
  synthetic protobuf replay of five message variants per top candidate;
  high-confidence example extraction with pinned URLs/hashes and protobuf hex.
- Gate-first deliverables: `GATE.md`, `experiments/check_gate.py` →
  `reports/gate.json`, `experiments/check_prior_art.py` →
  `reports/prior-art-check.json`, manual review artifact
  `reports/high-confidence-review.json`.
- Tests: offline unit/corpus/CLI/report/gate tests and a live test against a
  pinned real MBTA pair; GitHub Actions offline + live jobs.

### Notes and limitations

- Realtime messages in fixtures and historical evaluation are synthetic; they
  are not evidence that any update was published or reached passengers.
- MBTA's archive is curated; counts describe exposure in archived schedule
  pairs, not confirmed passenger incidents (candidate; not
  maintainer-confirmed).
- CUTR/MobilityData and veodyn validators are cited prior art and rule sources;
  they were not executed in this release.
