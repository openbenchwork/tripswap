#!/usr/bin/env python3
"""Independently re-verify reported high-confidence examples against the pinned real archives.

For every example in reports/historical-examples.json:
  - verifies both archive files against the pinned SHA-256 (downloads if missing unless --offline),
  - loads both schedules,
  - checks the example service date is active for the trip in both schedules,
  - regenerates the full-descriptor CANCELED protobuf from the old schedule and compares its
    SHA-256 with the reported message, then replays it against both schedules with the real evaluator,
  - recomputes the stop/time diff and compares it with the reported detail.

Schedules are loaded and closed one example at a time to keep memory bounded.
Writes reports/example-verification.json. Deterministic (no timestamps).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tripswap.evaluate import evaluate_feed  # noqa: E402
from tripswap.gtfs import Schedule  # noqa: E402
from tripswap.historical import ensure_feed_file, load_manifest  # noqa: E402
from tripswap.matching import compare_schedules, describe_trip_change  # noqa: E402
from tripswap.rt import generate_trip_update  # noqa: E402
from tripswap.timeutil import format_gtfs_date, format_gtfs_time  # noqa: E402


def _midday_utc(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, 12, 0, tzinfo=dt.timezone.utc).timestamp())


def verify_example(
    example: dict[str, Any],
    feeds: dict[str, dict[str, Any]],
    *,
    cache_dir: str,
    workdir: str,
    allow_download: bool,
) -> dict[str, Any]:
    problems: list[str] = []
    old_date, new_date = example["old_date"], example["new_date"]
    old_entry = feeds.get(old_date)
    new_entry = feeds.get(new_date)
    if old_entry is None or new_entry is None:
        return {"id": example.get("id"), "verified": False, "problems": ["archive date not in pinned manifest"]}
    if old_entry["sha256"] != example["old_sha256"] or new_entry["sha256"] != example["new_sha256"]:
        problems.append("archive sha256 mismatch with pinned manifest")
    old_path = ensure_feed_file(old_entry, cache_dir, allow_download=allow_download)
    new_path = ensure_feed_file(new_entry, cache_dir, allow_download=allow_download)
    with Schedule.from_zip(old_path, label=f"mbta-{old_date}", workdir=workdir) as old:
        with Schedule.from_zip(new_path, label=f"mbta-{new_date}", workdir=workdir) as new:
            trip_id = example["trip_id"]
            detail = describe_trip_change(old, new, trip_id)
            day = dt.date.fromisoformat(example["service_date"])
            common_active = old.active_on(trip_id, day) and new.active_on(trip_id, day)
            old_sig = old.signature(trip_id)
            first_time = old_sig.first_stop_arrival()
            old_trip = old.trips[trip_id]
            direction = int(old_trip.direction_id) if old_trip.direction_id.isdigit() else None
            regenerated = generate_trip_update(
                "cancel",
                trip_id,
                route_id=old_trip.route_id,
                direction_id=direction,
                start_date=format_gtfs_date(day),
                start_time=format_gtfs_time(first_time) if first_time >= 0 else None,
                timestamp=_midday_utc(day),
                feed_version=old.feed_version(),
            )
            raw = regenerated.SerializeToString()
            regen_sha = hashlib.sha256(raw).hexdigest()
            reported_full = next(
                (m for m in example.get("messages", []) if m["variant"] == "cancel_full_descriptor"), None
            )
            reported_sha = reported_full.get("sha256") if reported_full else None
            if reported_sha != regen_sha:
                problems.append(f"regenerated full-descriptor sha256 {regen_sha} != reported {reported_sha}")
            diff = compare_schedules(old, new)
            evaluation = evaluate_feed(raw, old, new, diff=diff)
            entity = evaluation.entities[0]
            if evaluation.message_status != "SILENT_RETARGET":
                problems.append(f"replayed status {evaluation.message_status} != SILENT_RETARGET")
            if not (entity.valid_old and entity.valid_new):
                problems.append("full descriptor not valid in both schedules")
            if not common_active:
                problems.append("service date not active in both schedules")
            if detail["flags"] != example["detail"]["flags"]:
                problems.append("recomputed detail flags differ from report")
            return {
                "id": example.get("id"),
                "trip_id": trip_id,
                "old_date": old_date,
                "new_date": new_date,
                "service_date": day.isoformat(),
                "verified": not problems,
                "problems": problems,
                "regenerated_full_descriptor_sha256": regen_sha,
                "reported_full_descriptor_sha256": reported_sha,
                "replayed_message_status": evaluation.message_status,
                "valid_old": entity.valid_old,
                "valid_new": entity.valid_new,
                "common_active_on_service_date": common_active,
                "old_first_departure": detail["old_first_departure"],
                "new_first_departure": detail["new_first_departure"],
                "first_departure_delta": detail["first_departure_delta"],
                "old_route_id": detail["old_route_id"],
                "new_route_id": detail["new_route_id"],
                "old_n_stops": detail["old_n_stops"],
                "new_n_stops": detail["new_n_stops"],
                "flags": detail["flags"],
                "removed_stops": detail["removed_stops"],
                "added_stops": detail["added_stops"],
                "time_difference_count": detail["time_difference_count"],
                "time_differences": detail["time_differences"][:5],
                "old_stop_ids": detail["old_stop_ids"],
                "new_stop_ids": detail["new_stop_ids"],
            }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(ROOT / "experiments" / "mbta_sample.json"))
    parser.add_argument("--examples", default=str(ROOT / "reports" / "historical-examples.json"))
    parser.add_argument("--cache-dir", default=str(ROOT / ".runtime" / "feeds"))
    parser.add_argument("--workdir", default=str(ROOT / ".runtime" / "sqlite_tmp"))
    parser.add_argument("--output", default=str(ROOT / "reports" / "example-verification.json"))
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    manifest = load_manifest(args.manifest)
    feeds = {entry["date"]: entry for entry in manifest["feeds"]}
    examples = json.loads(Path(args.examples).read_text(encoding="utf-8")).get("examples", [])
    Path(args.workdir).mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for example in examples:
        result = verify_example(
            example,
            feeds,
            cache_dir=args.cache_dir,
            workdir=args.workdir,
            allow_download=not args.offline,
        )
        results.append(result)
        print(example.get("id"), "verified" if result["verified"] else result["problems"], flush=True)

    payload = {
        "schema_version": 1,
        "description": "Independent re-evaluation of reported high-confidence examples against pinned real archives.",
        "examples_checked": len(examples),
        "examples_verified": sum(1 for item in results if item.get("verified")),
        "results": results,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"verified {payload['examples_verified']}/{payload['examples_checked']} examples -> {output}")
    return 0 if payload["examples_verified"] == payload["examples_checked"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
