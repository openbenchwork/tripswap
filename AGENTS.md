# AGENTS.md — tripswap

## Project

TripSwap detects when a valid GTFS-Realtime update silently refers to a
different train/bus journey after a static GTFS timetable publication (trip IDs
reused/swapped or journeys edited under a stable ID). It loads two static GTFS
ZIPs, builds semantic trip signatures, matches trips across schedules, replays
or generates real GTFS-Realtime protobuf messages against both schedules, and
classifies every referenced entity.

Public repo (once the gate passes): `openbenchwork/tripswap` (Apache-2.0).

## Gate-first rules (active 2026-12-27)

- `GATE.md` pre-registers the proposal's success/kill criteria in locally
  decidable form. `experiments/check_gate.py` writes `reports/gate.json` from
  fresh fixture evaluation + checked-in historical/prior-art/review evidence.
- **Do not create/push a public repo, tag, or release unless `gate_passed` is
  true and no kill criterion is triggered.** If gate fails, stop and report
  per-criterion observed vs threshold.
- Never hardcode gate values or weaken thresholds; regenerate evidence with the
  scripts below. Do not hand-edit generated reports (`reports/fixture-*`,
  `reports/historical-*`, `reports/prior-art-check.json`, `reports/gate.json`).
- `reports/high-confidence-review.json` is a manual-review artifact: update it
  only after reading `experiments/review_high_confidence.py --list` output, and
  keep verdicts honest (a false positive must be recorded as such).
- Work only in this repo; no workspace/sibling/service/timer/secret changes.
  CPU-only, sequential/low-priority historical runs, memory below 2 GB.
  No automatic upstream issues/PRs.

## Pinned versions and data

- Python 3.12 (`.python-version`), `uv` lockfile.
- Runtime: `gtfs-realtime-bindings==3.0.0`, `protobuf==7.37.1` (protobuf bindings
  enum numbers: CANCELED=3, REPLACEMENT=5, DUPLICATED=6, DELETED=7, NEW=8).
- Dev: `pytest==9.2.0`, `ruff==0.17.8`.
- MBTA historical sample: 51 feeds / 50 transitions selected by
  `experiments/build_mbta_manifest.py` from the pinned archive-list snapshot
  `experiments/mbta_archived_feeds_20261227.txt`; manifest
  `experiments/mbta_sample.json` pins URLs + SHA-256 + sizes. Archives are
  cached in ignored `.runtime/feeds/` and verified on every run.
- Live CI test uses a separate pinned pair (MBTA `20251206` → `20260212`,
  ~53 MB total) and a tmp cache; set `TRIPSWAP_LIVE_CACHE` and
  `TRIPSWAP_LIVE_WORKDIR` to reuse local files.

## Commands

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest -q -m "not live"          # offline tests
uv run pytest -q -m live                # downloads pinned real MBTA pair (bounded)

uv run python experiments/run_corpus.py             # fixtures/corpus + reports/fixture-*
uv run python experiments/run_corpus.py --check     # freshness check
uv run python experiments/run_historical.py         # 50 pinned MBTA transitions -> reports/historical-*
uv run python experiments/check_prior_art.py        # reports/prior-art-check.json (needs network unless .runtime/prior-art clone exists)
uv run python experiments/verify_examples.py        # reports/example-verification.json (uses pinned archive cache)
uv run python experiments/review_high_confidence.py --list
uv run python experiments/review_high_confidence.py --validate
uv run python experiments/check_gate.py             # writes reports/gate.json, exit 0 iff gate passes
uv build
```

## CLI quick reference

```bash
uv run tripswap digest --feed old.zip
uv run tripswap diff --old old.zip --new new.zip --json diff.json
uv run tripswap replay --old old.zip --new new.zip --rt msg.pb --service-date 2026-11-02 \
  --json r.json --html r.html --junit r.junit.xml --csv r.csv --md r.md
uv run tripswap generate-rt --feed old.zip --trip-id t1 --kind cancel \
  --start-date 2026-11-02 --out msg.pb
uv run tripswap minimize --old old.zip --new new.zip --rt msg.pb \
  --service-date 2026-11-02 --out-dir repro/
uv run tripswap materialize-fixture swap_cancel_t1 --out-dir demo/
uv run tripswap corpus --corpus fixtures/corpus --out-dir reports
uv run tripswap historical --offline
```

`replay` exits `2` when any message is `SILENT_RETARGET` or fails to decode
(use `--no-fail` to force 0). `materialize-fixture` takes fixture IDs from
`fixtures/corpus` and writes `old.zip`, `new.zip`, and `rt.pb` to `--out-dir`.

## Layout and gotchas

- `src/tripswap/gtfs.py` — GTFS loader (SQLite-backed stop_times, calendars,
  exceptions, >24h times, frequencies), semantic hashes, deterministic ZIPs.
- `src/tripswap/matching.py` — cross-schedule semantic matching, ambiguity,
  swapped pairs, change descriptions.
- `src/tripswap/rt.py` — GTFS-Realtime protobuf build/decode and synthetic
  update helpers.
- `src/tripswap/evaluate.py` — dual-schedule validity rules, effect keys,
  statuses, feed_version relation.
- `src/tripswap/minimize.py` — greedy schedule-pair/repro minimizer.
- `src/tripswap/historical.py` — pinned MBTA transition evaluation + reports.
- `src/tripswap/corpus.py`, `report.py`, `cli.py` — fixtures, exporters, CLI.
- `experiments/` — deterministic generators/checks; `fixtures/` — corpus JSON;
  `reports/` — generated evidence + manual review + gate.json.
- Time formats: static GTFS dates are `YYYYMMDD`; CLI `--service-date` is
  `YYYY-MM-DD`; `H:MM:SS` hours may exceed 24. `parse_iso_date` rejects
  non-hyphenated dates.
- SQLite temp DBs go under `.runtime/sqlite_tmp` when `--workdir` is given
  (avoid `/tmp` on memory-constrained hosts); each is removed on `Schedule.close()`.
- Historical reports are deterministic (no wall-clock timestamps); re-running
  `experiments/run_historical.py` on the pinned feeds must reproduce them.
- Prior-art check needs network once to fetch docs/clone the pinned
  `gtfs-semantic-diff` commit into `.runtime/prior-art/`; `reports/prior-art-check.json`
  is checked in so offline gate runs do not need the network.
