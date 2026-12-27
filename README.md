# TripSwap

**Detect when a valid GTFS-Realtime update silently refers to a different train or bus trip after a static GTFS timetable publication.**

Transit agencies republish static GTFS schedules; trip IDs are only unique
within one publication. If a realtime producer and a consumer hold different
schedule versions, a cancellation or stop-time update can pass referential
validation against *both* schedules while applying to a different passenger
journey. TripSwap builds semantic trip signatures from two static GTFS ZIPs,
matches trips across them (marking ambiguous matches), replays real
GTFS-Realtime protobuf messages against both schedules, and reports whether
each update is a **silent retarget**, equivalent, or invalid in one/both
schedules. It also emits minimized schedule-pair repros.

- License: Apache-2.0
- Python 3.12 (package supports 3.11+), pinned deps: `gtfs-realtime-bindings==3.0.0`, `protobuf==7.37.1`
- Pre-registered gate: [`GATE.md`](GATE.md) → [`reports/gate.json`](reports/gate.json)

## Snapshot (2026-12-27, v0.1.0)

Gate **PASSED**: `gate_passed=true`, `all_success_passed=true`, `kill_triggered=false`. Full data in [`reports/gate.json`](reports/gate.json), [`reports/findings.md`](reports/findings.md) and report files below.

- **Fixture corpus:** 65 fixtures = 33 silent-retarget fixtures detected (33/33) + 32 clean controls (0 false positives); all fixture expectations matched.
- **Real historical transitions:** 51 pinned MBTA archives → 50 transitions evaluated (2022–2026); 29 transitions with ≥1 collision (22 with ≥1 substantive clear-change collision); 26927 same-ID layout collisions with a common active date; 26891 full-descriptor collisions (same route, direction and first time); 10801 substantive (clear passenger-visible change) collisions; 0 analytic-vs-replay mismatches.
- **Realtime protobuf replay:** 695 synthetic messages replayed against real MBTA schedule pairs (cancel_full_descriptor: SILENT_RETARGET 133, VALID_OLD_ONLY 6, cancel_minimal: SILENT_RETARGET 139, cancel_route_date: SILENT_RETARGET 139, delay_stop_sequence: SILENT_RETARGET 135, VALID_OLD_ONLY 4, skip_stop_id: SILENT_RETARGET 125, VALID_OLD_ONLY 14).
- **High-confidence examples and review:** 5 examples reported, 5/5 independently re-verified against the pinned archives, manual review 5/5 true positives (precision 1.000).
- **Prior art check:** pinned `gtfs-semantic-diff` commit `c8a971e8fa8ebb1ee48f2e711d69863170d8804d` had 0 GTFS-Realtime/protobuf symbol hits across 47 source files (K2 not triggered).
- **Tests:** 90 offline tests (unit, fixtures, CLI, reports, gate; no network) + 5 live tests against the pinned real MBTA pair = 95 collected; CI runs them in separate `offline` and `live` jobs.

## Quick start

```bash
uv sync --extra dev

# Materialize a fixture into demo/swap_cancel_t1/{old.zip,new.zip,rt.pb}
uv run tripswap materialize-fixture swap_cancel_t1 --out-dir demo

# Replay the update against old and new schedules (exit 2 because SILENT_RETARGET was found)
uv run tripswap replay --old demo/swap_cancel_t1/old.zip --new demo/swap_cancel_t1/new.zip \
  --rt demo/swap_cancel_t1/rt.pb --service-date 2026-11-02 --no-fail

# Generate a stale cancellation from the old schedule and replay it
uv run tripswap generate-rt --feed demo/swap_cancel_t1/old.zip --trip-id t1 --kind cancel \
  --start-date 2026-11-02 --out demo/cancel.pb
uv run tripswap replay --old demo/swap_cancel_t1/old.zip --new demo/swap_cancel_t1/new.zip \
  --rt demo/cancel.pb --no-fail

# Semantic diff and matching between two schedules
uv run tripswap diff --old demo/swap_cancel_t1/old.zip --new demo/swap_cancel_t1/new.zip

# Minimize a schedule pair while preserving the verdict
uv run tripswap minimize --old demo/swap_cancel_t1/old.zip --new demo/swap_cancel_t1/new.zip \
  --rt demo/swap_cancel_t1/rt.pb --service-date 2026-11-02 --out-dir demo/repro
```

Example output:

```text
rt.pb: SILENT_RETARGET [SILENT_RETARGET]
  - e1: SILENT_RETARGET | CANCELED trip t1 route R1 -> R1, first departure 07:00:00 -> 08:00:00 on 2026-11-02
```

Regenerate all evidence and run the gate:

```bash
uv run python experiments/run_corpus.py             # fixtures/corpus + reports/fixture-*
uv run python experiments/run_historical.py         # pinned MBTA sample -> reports/historical-*
uv run python experiments/check_prior_art.py        # reports/prior-art-check.json
uv run python experiments/review_high_confidence.py --validate
uv run python experiments/check_gate.py             # writes reports/gate.json, exit 0 iff gate passes
```

## What it checks

**Static schedules (two GTFS ZIPs).** `routes`, `trips`, `stops`, `stop_times`,
`calendar`, `calendar_dates` (added/removed dates), `frequencies`, `feed_info`
(`feed_version`) and `agency_timezone`. Times exceed 24:00:00 for after-midnight
service-day trips. `stop_times` is streamed into a temporary SQLite index so
full MBTA feeds stay well under 2 GB RSS. ZIPs are hashed; the 8-hex
`variant_digest` follows the Multiple Feed Variants gist (first 4 bytes of
SHA-256).

**Semantic trip signatures.** `(route_id, active service dates, ordered
(stop_sequence, stop_id, arrival, departure), frequencies)` hashed with SHA-256.
`layout_hash` ignores calendar; `semantic_hash` includes active dates.

**Cross-schedule matching.** Exact semantic matches (including renamed trip IDs),
layout-only matches (different calendars), reused IDs, and swapped-ID pairs.
Trips whose semantic definition or candidate match is duplicated are marked
**ambiguous** explicitly (`ambiguous_match=true` on realtime entities).

**Realtime evaluation against BOTH schedules.** Real GTFS-Realtime protobuf
entities (`TripUpdate` cancellations, stop-time delays/skips/no-data; `Alert`;
`VehiclePosition`) are validated under each schedule using CUTR-inspired rules
(E003 trip existence, E004/E035/E024 route/direction, E020/E021/E023 start
time/date, E006/E019 frequency rules, E040/E045/E051 stop references,
E036/E002 ordering, E041/E043/E044/E042/E025 event rules, etc.) plus project
rules for service-day activity (`TS001`) and free trips. When valid in both
schedules, canonical effect signatures are compared — journey, service date,
frequency windows, resolved stop-update targets (stop + scheduled times),
alerts/vehicle stop/sequence mapping.

| Classification | Meaning |
|---|---|
| `SILENT_RETARGET` | Valid in old **and** new, but the update applies to different journeys / stop targets / service dates. A consumer on the wrong schedule silently misapplies it. |
| `EQUIVALENT` | Valid and passenger-effect-equivalent in both schedules. |
| `VALID_OLD_ONLY` | Valid in old, invalid in new (detectable by referential validation; e.g. removed trip, `start_time`/`route_id` mismatch). |
| `VALID_NEW_ONLY` | Valid in new, invalid in old (e.g. newly added trip). |
| `INVALID_BOTH` | Invalid under both schedules (unknown trip, malformed/contradictory update). |

Additional flags: `calendar_mismatch` (equal on the evaluated date, but full
active-date sets differ), `ambiguous_match`, and `feed_version_relation`
(`absent`, `matches_old_only`, `matches_new_only`, `matches_both`,
`matches_neither`). Service dates come from `TripDescriptor.start_date`, else
`--service-date`, else the header timestamp converted with the agency timezone.
See [`docs/methodology.md`](docs/methodology.md) for all rules and effect keys.

**Minimization.** `tripswap minimize` greedily removes unrelated trips,
stop_times, routes, stops, frequencies and compacts calendars to the service
dates that matter, preserving both message and per-entity statuses. The bloated
fixture shrinks from 27 trips / 81 stop_times / 4 routes / 11 stops per schedule
to 1 trip / 1 stop_time / 1 route / 1 stop / 1 `calendar_dates` row.

## CLI

```text
tripswap digest --feed old.zip
tripswap diff --old old.zip --new new.zip [--json diff.json] [--limit N]
tripswap replay --old old.zip --new new.zip --rt msg.pb|dir [--service-date YYYY-MM-DD]
       [--json FILE] [--html FILE] [--junit FILE] [--csv FILE] [--md FILE] [--no-fail]
tripswap generate-rt --feed old.zip --trip-id T --kind cancel|delay|skip
       [--stop-sequence N] [--stop-id S] [--delay SEC] [--route-id R]
       [--direction-id D] [--start-date YYYY-MM-DD] [--start-time HH:MM:SS]
       [--feed-version auto|none|VALUE] [--timestamp UNIX|ISO] [--full-descriptor]
       [--out msg.pb]
tripswap minimize --old old.zip --new new.zip --rt msg.pb [--service-date YYYY-MM-DD]
       [--target-status STATUS] --out-dir repro/
tripswap materialize-fixture ID [ID ...] [--corpus fixtures/corpus] --out-dir DIR
tripswap corpus [--corpus fixtures/corpus] [--out-dir reports]
tripswap historical [--manifest experiments/mbta_sample.json] [--offline]
```

`replay` (alias `evaluate`) exits `2` if any message is `SILENT_RETARGET` or
fails to decode, `0` otherwise (`--no-fail` forces 0). Reports are written as
JSON, standalone HTML, JUnit XML, CSV and Markdown.

## Python API

```python
from tripswap.gtfs import Schedule
from tripswap.rt import load_rt_file
from tripswap.evaluate import evaluate_feed
from tripswap.matching import compare_schedules, describe_trip_change

with Schedule.from_zip("old.zip") as old, Schedule.from_zip("new.zip") as new:
    diff = compare_schedules(old, new)
    print(diff.swapped_pairs, diff.same_date_collision_ids)
    ev = evaluate_feed(load_rt_file("msg.pb"), old, new, service_date="2026-11-02", diff=diff)
    print(ev.message_status, ev.entities[0].summary)
    print(describe_trip_change(old, new, "t1")["flags"])
```

Other entry points: `tripswap.minimize.minimize_repro`,
`tripswap.corpus.run_corpus`, `tripswap.historical.run_historical`,
`tripswap.rt.generate_trip_update`, `tripswap.rt.build_feed_message`.

## Snapshot evidence

### Fixture corpus

| Category | Fixtures | Silent-retarget fixtures |
| --- | --- | --- |
| ambiguous_matches | 2 | 2 |
| clean_controls | 20 | 0 |
| extended_hours | 5 | 4 |
| feed_version | 3 | 3 |
| frequencies | 5 | 3 |
| minimization | 1 | 1 |
| multi_entity | 1 | 1 |
| reused_ids | 5 | 2 |
| service_day_exceptions | 7 | 5 |
| stop_sequence_changes | 9 | 6 |
| swapped_ids | 7 | 6 |

Observed message statuses: EMPTY: 1, EQUIVALENT: 8, INVALID_BOTH: 5, SILENT_RETARGET: 33, VALID_NEW_ONLY: 5, VALID_OLD_ONLY: 13.
Reports: [`fixture-results.json`](reports/fixture-results.json), [`fixture-results.html`](reports/fixture-results.html),
[`fixture-results.junit.xml`](reports/fixture-results.junit.xml), [`fixture-summary.csv`](reports/fixture-summary.csv),
[`fixture-summary.md`](reports/fixture-summary.md).

### Pinned MBTA historical sample (51 feeds → 50 transitions)

- Selection rule: feeds with `feed_start_date >= 2022-01-01` in the pinned archive-list snapshot (`N=542`), indices `round(i*(N-1)/50)`, adjacent feeds form transitions; URLs, sizes and SHA-256 pinned in [`experiments/mbta_sample.json`](experiments/mbta_sample.json).
- Transitions with ≥1 collision: 29/50 (any layout collision with a common active date); 22/50 with ≥1 substantive (clear passenger-visible change) collision; 28/50 with ≥1 full-descriptor collision.
- Category counts (overlapping, candidate/transition pairs): active_dates_changed=22916, direction_changed=0, frequencies_changed=0, route_changed=6, stop_added=10073, stop_ids_changed=14576, stop_removed=8914, stop_reordered=0, stop_sequence_renumbered=12282, times_changed=275.
- Reports: [`historical-transitions.json`](reports/historical-transitions.json), [`historical-transitions.csv`](reports/historical-transitions.csv),
[`historical-summary.md`](reports/historical-summary.md), [`historical-results.html`](reports/historical-results.html),
[`historical-eval.junit.xml`](reports/historical-eval.junit.xml), [`historical-examples.json`](reports/historical-examples.json).

### High-confidence examples

- `20241208->20250128:67253643` — route 33, first departure 08:07:00 → 08:07:00, stops 27 → 38, flags: active_dates_changed, stop_ids_changed, stop_removed, stop_added
- `20250807->20250904:Boat-F1-1440-Long-BF2H-B-Weekday-Fall-25` — route Boat-F1, first departure 14:40:00 → 14:40:00, stops 3 → 4, flags: active_dates_changed, stop_ids_changed, stop_added, times_changed
- `20220325->20220430:51092156` — route 11, first departure 23:20:00 → 23:20:00, stops 34 → 31, flags: active_dates_changed, stop_ids_changed, stop_removed, stop_added
- `20240405->20240517:Boat-F6-0630-Winthrop-BWN-01-Weekday-Summer-24` — route Boat-F6, first departure 06:30:00 → 06:30:00, stops 4 → 5, flags: active_dates_changed, stop_ids_changed, stop_added, times_changed
- `20251021->20251127:71701033` — route 71, first departure 08:02:00 → 08:02:00, stops 22 → 20, flags: active_dates_changed, stop_ids_changed, stop_removed

Each example includes pinned archive URLs + SHA-256, stop/time diffs, five synthetic protobuf variants (hex + SHA-256 + evaluation), and independent verification in [`reports/example-verification.json`](reports/example-verification.json). Manual review: [`reports/high-confidence-review.json`](reports/high-confidence-review.json).

## Prior art and gap (honest status)

- **GTFS Realtime Multiple Feed Variants proposal** (derhuerst gist,
  `f0b6c9cf28b90746770464eb8e5b918f`): explicitly describes the swapped-ID
  cancellation scenario and proposes feed variant digests plus content
  negotiation; `FeedHeader.feed_version` is optional in the official GTFS-RT
  reference. TripSwap implements detection/minimization against existing
  protobuf messages and reports `feed_version` relations; it does not implement
  content negotiation.
- **gtfs-semantic-diff** (`niyalist/gtfs-semantic-diff`, MIT): mature static
  GTFS semantic diff with ID-independent matching (significant adjacent prior
  art). At pinned commit `c8a971e8fa8ebb1ee48f2e711d69863170d8804d`, a scan of
  47 Python source files, `pyproject.toml` and README found **0**
  GTFS-Realtime/protobuf symbols and CLI commands `fetch`, `compare`,
  `identity`; it compares two static feeds and does not consume realtime
  protobuf or classify per-message dual-schedule effects. See
  `reports/prior-art-check.json` (bounded check; not proof of universal
  novelty).
- **CUTR / MobilityData GTFS-Realtime validator** (`RULES.md`): single-schedule
  rule validator; 48 error rule sections inspected and used to align rule codes
  (E001–E052 subset). Not executed in this release. Latest development is at
  MobilityData/gtfs-realtime-validator per the CUTR README.
- **veodyn/gtfs-rt-validator**: Python single-static-feed RT rule validator
  (`-gtfs feed.zip -rt TripUpdates.pb`); documentation inspected, not executed.
- **Gap addressed here**: no dedicated tool in this bounded search constructed
  the old/new schedule × realtime compatibility matrix, classified
  valid-in-both-but-different-journey updates, and emitted minimal repros. The
  underlying operational problem is already understood; this project makes it
  executable in CI.

## Success/kill/gate summary

Criteria and thresholds are pre-registered in [`GATE.md`](GATE.md) and computed
by `experiments/check_gate.py` into [`reports/gate.json`](reports/gate.json).
External adoption/maintainer clauses are not part of the gate.

| ID | Threshold | Result |
|---|---|---|
| S1 | ≥30 constructed silent-retarget fixtures, 100% detected, all fixture expectations matched | PASS — 33/33 silent fixtures, 0/32 control false positives |
| S2 | ≥30 pinned real historical transitions evaluated, 0 hash mismatches | PASS — 50 transitions, 0 hash mismatches |
| S3 | ≥3 independently reviewable verified high-confidence collision examples | PASS — 5 verified examples |
| S4 | ≥95% precision on manually reviewed high-confidence reports (all reported examples reviewed) | PASS — 5/5 true positives (precision 1.000) |
| K1 | Fewer than 2 substantive collisions across 50 representative transitions | not triggered — 10801 substantive collisions (threshold ≥ 2) across 50 transitions |
| K2 | Existing semantic-diff tooling reproduces equivalent RT consequences via trivial config | not triggered — pinned gtfs-semantic-diff RT symbol hits: 0; trivial-config equivalence: False |
| K3 | ≥2 clean-control false positives or reviewed precision <95% | not triggered — 0 control false positives; review precision 1.0 |

## Limitations and non-claims

- **Simulated updates are not evidence they reached passengers.** Realtime
  messages in fixtures and historical replay are generated from the old
  schedule; they demonstrate what would happen if such an RT update were
  produced/consumed, not that any agency published it or that riders were
  affected. Real-feed collisions are **candidates; not maintainer-confirmed**.
- **MBTA archive curation**: archived feeds have adjusted `feed_info` dates and
  replaced erroneous feeds; the 50-transition systematic sample is not a random
  or prevalence-representative sample of agencies.
- **Rule coverage is a subset** of CUTR/MobilityData: no freshness/timestamp,
  differential-state, shape/vehicle-path, occupancy or fares checks. Alert and
  VehiclePosition handling is basic; `NEW`/`DELETED`/`DUPLICATED`/`REPLACEMENT`
  support is limited and documented.
- **Stop IDs matter**: a changed stop_id with the same stop name/time counts as
  a layout difference in matching but is excluded from "clear
  passenger-visible" high-confidence examples.
- **Single timezone per feed** (first `agency_timezone`); multi-agency feeds
  with mixed timezones are not specially handled.
- **Minimizer** works on in-memory tables (fixture-scale; CLI guard 1,000,000
  stop_times rows) and is greedy, not a proof of global minimality.
- **feed_version** is optional and sometimes identical across distinct
  schedules; TripSwap reports the relation but does not require it.
- **CUTR/MobilityData and veodyn validators were not executed**; they are
  cited from the proposal and inspected rule/documentation text.

## Repository layout

```text
GATE.md                  pre-registered gate criteria
src/tripswap/            package: gtfs, matching, rt, evaluate, minimize, historical, corpus, report, cli
fixtures/corpus/         65 deterministic fixture specs + fixtures/manifest.json
experiments/             generators, historical/prior-art/review/gate scripts, pinned MBTA manifest
reports/                 checked-in evidence: fixtures, historical, examples, review, prior-art, gate.json, findings.md
docs/methodology.md      semantics, rules, sampling, review protocol, limits
tests/                   offline unit/corpus/CLI/report/gate tests + live pinned-feed test
```

## Development

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest -q -m "not live"     # fast offline suite
uv run pytest -q -m live           # downloads 2 pinned MBTA archives (~53 MB total), verifies SHA-256
uv build
```

CI runs an offline job (lint, offline tests, deterministic fixture/report
freshness, gate check, build) and a live job (pinned MBTA pair test + gate
freshness) on `ubuntu-latest`. No paid APIs, secrets, GPUs or services are used.
