#!/usr/bin/env python3
"""Regenerate pinned MBTA historical schedule-transition reports.

Downloads only missing archives into .runtime/feeds (ignored), verifies every archive
against the pinned SHA-256 in experiments/mbta_sample.json, and writes:
  reports/historical-transitions.json, historical-transitions.csv, historical-summary.md,
  historical-eval.junit.xml, historical-results.html, historical-examples.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tripswap.historical import run_historical  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(ROOT / "experiments" / "mbta_sample.json"))
    parser.add_argument("--cache-dir", default=str(ROOT / ".runtime" / "feeds"))
    parser.add_argument("--reports-dir", default=str(ROOT / "reports"))
    parser.add_argument("--workdir", default=str(ROOT / ".runtime" / "sqlite_tmp"))
    parser.add_argument("--synthetic-limit", type=int, default=5)
    parser.add_argument("--examples", type=int, default=5)
    parser.add_argument("--offline", action="store_true", help="use only verified cached archives")
    parser.add_argument("--max-transitions", type=int)
    args = parser.parse_args()
    payload = run_historical(
        args.manifest,
        args.cache_dir,
        args.reports_dir,
        workdir=args.workdir,
        synthetic_limit=args.synthetic_limit,
        example_count=args.examples,
        allow_download=not args.offline,
        max_transitions=args.max_transitions,
    )
    print(json.dumps(payload["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
