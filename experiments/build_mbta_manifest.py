#!/usr/bin/env python3
"""Build the pinned MBTA 51-feed / 50-transition sample manifest from the archived feed list snapshot.

Selection rule (deterministic): take feeds with feed_start_date >= 2022-01-01 from the
pinned archived_feeds.txt snapshot, sort by feed_start_date, let N be the count, and
pick indices round(i*(N-1)/50) for i in 0..50. Consecutive selected feeds define 50
transitions. The script downloads any missing selected archive into the feed cache,
verifies/records its SHA-256, and writes experiments/mbta_sample.json.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SNAPSHOT = ROOT / "experiments" / "mbta_archived_feeds_20261227.txt"
DEFAULT_MANIFEST = ROOT / "experiments" / "mbta_sample.json"
DEFAULT_CACHE = ROOT / ".runtime" / "feeds"
TRANSITIONS = 50
FILTER_START = "20220101"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", default=str(DEFAULT_SNAPSHOT))
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    args = parser.parse_args()

    snapshot_path = Path(args.snapshot)
    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(snapshot_path.open(encoding="utf-8", newline="")))
    eligible = sorted(
        [row for row in rows if row["feed_start_date"] >= FILTER_START],
        key=lambda row: row["feed_start_date"],
    )
    n = len(eligible)
    indices = [round(i * (n - 1) / TRANSITIONS) for i in range(TRANSITIONS + 1)]
    selected = [eligible[index] for index in indices]

    feeds = []
    for row in selected:
        date = row["feed_start_date"]
        target = cache_dir / f"{date}.zip"
        if not target.exists():
            tmp = target.with_suffix(".zip.part")
            urllib.request.urlretrieve(row["archive_url"], tmp)
            os.replace(tmp, target)
        feeds.append(
            {
                "date": date,
                "feed_start_date": row["feed_start_date"],
                "feed_end_date": row["feed_end_date"],
                "archive_url": row["archive_url"],
                "archive_feed_version": row["feed_version"],
                "archive_note": row.get("archive_note", ""),
                "sha256": sha256_file(target),
                "size_bytes": target.stat().st_size,
            }
        )
    transitions = [
        {"index": i, "old": feeds[i]["date"], "new": feeds[i + 1]["date"]} for i in range(TRANSITIONS)
    ]
    manifest = {
        "schema_version": 1,
        "dataset": "MBTA historical GTFS archive",
        "source_archive_list_url": "https://cdn.mbta.com/archive/archived_feeds.txt",
        "archive_list_snapshot": snapshot_path.name,
        "archive_list_sha256": sha256_file(snapshot_path),
        "selection": {
            "rule": (
                "Feeds in the pinned archived_feeds.txt snapshot with feed_start_date >= 2022-01-01, "
                "sorted ascending by feed_start_date; N=%d; selected indices round(i*(N-1)/%d) for i=0..%d; "
                "adjacent selected feeds form %d transitions." % (n, TRANSITIONS, TRANSITIONS, TRANSITIONS)
            ),
            "filter_start": FILTER_START,
            "eligible_feed_count": n,
            "selected_feed_count": len(feeds),
            "transition_count": len(transitions),
            "selected_indices": indices,
        },
        "feeds": feeds,
        "transitions": transitions,
        "caveats": [
            "MBTA's archive is curated: feed_info dates were adjusted and erroneous feeds were replaced rather than added.",
            "Selected feeds are adjacent in the systematic sample, not necessarily consecutive archive entries.",
            "Counts describe exposure to silent retargeting in archived schedule pairs, not observed passenger incidents.",
            "All realtime messages in this study are generated synthetically from the old schedule and replayed against both schedules.",
        ],
    }
    manifest_path = Path(args.manifest)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote manifest with {len(feeds)} feeds and {len(transitions)} transitions to {manifest_path}")
    for feed in feeds:
        print(feed["date"], feed["size_bytes"], feed["sha256"][:16])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
