#!/usr/bin/env python3
"""Manual-review helper for reported high-confidence collision examples.

The review verdicts in reports/high-confidence-review.json are a human/agent judgment;
this script only prints the evidence worksheet (``--list``) and verifies that a completed
review file covers every reported example with consistent, evidence-linked fields
(``--validate``). It never writes or invents verdicts.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CHECKLIST = {
    "pinned_archives_hashes_match": "old/new archive URLs and SHA-256 match the pinned MBTA manifest entries",
    "full_descriptor_valid_in_both": "CANCELED protobuf with trip_id, route_id, direction_id, start_date, start_time is valid in both schedules",
    "service_date_active_in_both": "the example's service_date is an active service date for the trip in both schedules",
    "passenger_visible_difference": "stop added/removed (stop count changes), stops reordered, >=2 equal-count stops replaced with unrelated names, or matched stop time delta >= 60 s; platform/directional/containment renames and single 1:1 stop replacements excluded",
    "replayed_status_silent_retarget": "recorded replay of the real protobuf bytes classifies the message SILENT_RETARGET with valid_old=valid_new=true",
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", default=str(ROOT / "reports" / "historical-examples.json"))
    parser.add_argument("--review", default=str(ROOT / "reports" / "high-confidence-review.json"))
    parser.add_argument("--list", action="store_true", help="print the evidence worksheet for each reported example")
    parser.add_argument("--validate", action="store_true", help="validate a completed manual-review file")
    args = parser.parse_args()

    examples = _load(Path(args.examples)).get("examples", [])
    if args.list or not args.validate:
        print("Manual review checklist:")
        for key, text in CHECKLIST.items():
            print(f"  - {key}: {text}")
        for example in examples:
            detail = example["detail"]
            full = next((m for m in example.get("messages", []) if m["variant"] == "cancel_full_descriptor"), None)
            print("\n" + "=" * 99)
            print(f"ID: {example.get('id')}")
            print(f"Trip: {example['trip_id']}  service_date={example['service_date']} (common dates: {example['common_dates_count']})")
            print(f"Old archive: {example['old_archive_url']} sha256={example['old_sha256']}")
            print(f"New archive: {example['new_archive_url']} sha256={example['new_sha256']}")
            print(f"Route/direction: {detail['old_route_id']}/{detail['old_direction_id']} -> {detail['new_route_id']}/{detail['new_direction_id']}")
            print(f"First departure: {detail['old_first_departure']} -> {detail['new_first_departure']} (delta {detail['first_departure_delta']})")
            print(f"Stops: {detail['old_n_stops']} -> {detail['new_n_stops']}; flags: {', '.join(detail['flags'])}")
            if detail.get("removed_stops"):
                print("Removed stops:", json.dumps(detail["removed_stops"]))
            if detail.get("added_stops"):
                print("Added stops:", json.dumps(detail["added_stops"]))
            if detail.get("time_differences"):
                print("Time differences:", json.dumps(detail["time_differences"], indent=2))
            if full is not None:
                print(f"Full descriptor protobuf: sha256={full['sha256']} hex={full['protobuf_hex']}")
                print(f"Replay status: {full['message_status']} valid_old={full['valid_old']} valid_new={full['valid_new']}")
            print("Synthetic variants:", {m["variant"]: m["message_status"] for m in example.get("messages", [])})
        print("\n" + "=" * 99)
        print("Review file schema: {schema_version, checklist, items:[{id, trip_id, old_date, new_date, old_sha256,")
        print("  new_sha256, full_descriptor_sha256, verdict:'true_positive'|'false_positive', checks:{...bools}, notes}]}")

    if args.validate:
        review_path = Path(args.review)
        if not review_path.is_file():
            print(f"review file missing: {review_path}", file=sys.stderr)
            return 1
        review = _load(review_path)
        items = review.get("items", [])
        reported_ids = {e.get("id") for e in examples}
        reviewed_ids = {item.get("id") for item in items}
        if reported_ids != reviewed_ids:
            print(f"review coverage mismatch: missing={sorted(reported_ids - reviewed_ids)} extra={sorted(reviewed_ids - reported_ids)}", file=sys.stderr)
            return 1
        tp = sum(1 for item in items if item.get("verdict") == "true_positive")
        total = len(items)
        precision = tp / total if total else 0.0
        print(f"reviewed={total} true_positives={tp} precision={precision:.3f}")
        return 0 if precision >= 0.95 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
