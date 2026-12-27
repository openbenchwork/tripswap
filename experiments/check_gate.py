#!/usr/bin/env python3
"""Automated TripSwap gate check (GATE.md).

Reads the checked-in fixture corpus, historical reports, manual-review artifact and
prior-art evidence; re-evaluates the fixture corpus fresh; computes every criterion;
writes reports/gate.json; exits 0 only when gate_passed is true.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from google.transit import gtfs_realtime_pb2 as rt  # noqa: E402

from tripswap.corpus import evaluate_fixture, load_corpus  # noqa: E402
from tripswap.historical import clear_passenger_change  # noqa: E402

DEFAULT_CORPUS = ROOT / "fixtures" / "corpus"
DEFAULT_REPORTS = ROOT / "reports"
DEFAULT_MANIFEST = ROOT / "experiments" / "mbta_sample.json"
PINNED_SEMANTIC_DIFF_COMMIT = "c8a971e8fa8ebb1ee48f2e711d69863170d8804d"

THRESHOLDS = {
    "S1": {
        "min_silent_expected": 30,
        "silent_detection_rate": 1.0,
        "fixture_mismatches": 0,
    },
    "S2": {"min_transitions": 30, "pinned_hash_mismatches": 0},
    "S3": {"min_verified_examples": 3},
    "S4": {"min_reviewed": 5, "min_precision": 0.95, "coverage": "all reported examples"},
    "K1": {"required_transitions": 50, "min_substantive_collisions": 2},
    "K2": {"equivalent_realtime_consequences_with_trivial_config": False},
    "K3": {"max_control_false_positives": 1, "min_precision": 0.95},
}


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def check_s1(corpus_dir: Path) -> dict[str, Any]:
    fixtures = load_corpus(corpus_dir)
    results = [evaluate_fixture(fixture) for fixture in fixtures]
    expected_silent = [
        result for result in results if result["expected"].get("message_status") == "SILENT_RETARGET"
    ]
    controls = [result for result in results if result["expected"].get("message_status") != "SILENT_RETARGET"]
    detected_silent = [
        result
        for result in expected_silent
        if result["observed"]["message_status"] == "SILENT_RETARGET"
        and all(result["observed"]["valid_old"])
        and all(result["observed"]["valid_new"])
        and result["passed"]
    ]
    control_false_positives = [
        result for result in controls if result["observed"]["message_status"] == "SILENT_RETARGET"
    ]
    mismatches = [result["id"] for result in results if not result["passed"]]
    observed = {
        "total_fixtures": len(results),
        "silent_expected": len(expected_silent),
        "silent_detected": len(detected_silent),
        "silent_detection_rate": (len(detected_silent) / len(expected_silent)) if expected_silent else 0.0,
        "controls_total": len(controls),
        "control_false_positive_count": len(control_false_positives),
        "control_false_positive_ids": [r["id"] for r in control_false_positives],
        "fixture_mismatches": len(mismatches),
        "mismatch_ids": mismatches,
        "categories": sorted({result["category"] for result in results}),
    }
    passed = (
        observed["silent_expected"] >= THRESHOLDS["S1"]["min_silent_expected"]
        and len(detected_silent) == len(expected_silent)
        and len(mismatches) == 0
    )
    return {
        "id": "S1",
        "description": "Detect all deliberately constructed silent-retarget fixtures (>=30 expected-silent fixtures, 100% detected, all fixture expectations matched).",
        "threshold": THRESHOLDS["S1"],
        "observed": observed,
        "passed": passed,
        "_control_false_positives_for_k3": len(control_false_positives),
    }


def _example_ids(reported: list[dict[str, Any]]) -> list[str]:
    return [str(example.get("id", f"{example.get('old_date')}->{example.get('new_date')}:{example.get('trip_id')}")) for example in reported]


def check_examples(
    reports_dir: Path, manifest: dict[str, Any], transitions_payload: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    feeds = {entry["date"]: entry for entry in manifest["feeds"]}
    examples_payload = _read_json(reports_dir / "historical-examples.json")
    reported = (examples_payload or {}).get("examples", [])
    reports_problems: list[str] = []
    verified = 0
    review_cross_refs: dict[str, dict[str, Any]] = {}

    transition_index = {}
    if transitions_payload:
        for record in transitions_payload.get("transitions", []):
            transition_index[(record["old"]["date"], record["new"]["date"])] = record

    for example in reported:
        problems: list[str] = []
        example_id = str(example.get("id", f"{example.get('old_date')}->{example.get('new_date')}:{example.get('trip_id')}"))
        trip_id = example.get("trip_id")
        old_date = example.get("old_date")
        new_date = example.get("new_date")
        detail = example.get("detail", {}) or {}
        old_entry = feeds.get(old_date)
        new_entry = feeds.get(new_date)
        if old_entry is None or new_entry is None:
            problems.append("archive date not in pinned manifest")
        else:
            if example.get("old_sha256") != old_entry["sha256"] or example.get("old_archive_url") != old_entry["archive_url"]:
                problems.append("old archive URL/SHA-256 does not match manifest")
            if example.get("new_sha256") != new_entry["sha256"] or example.get("new_archive_url") != new_entry["archive_url"]:
                problems.append("new archive URL/SHA-256 does not match manifest")
        if not example.get("service_date") or int(example.get("common_dates_count", 0)) < 1:
            problems.append("missing concrete common active service date")
        if detail.get("old_route_id") != detail.get("new_route_id"):
            problems.append("route differs; full descriptor would not be valid in both")
        if detail.get("old_direction_id") != detail.get("new_direction_id"):
            problems.append("direction differs; full descriptor would not be valid in both")
        if detail.get("first_departure_delta") != 0:
            problems.append("first departure differs; full descriptor start_time would not match both")
        if not clear_passenger_change(detail):
            problems.append("no clear passenger-visible stop/time change (platform rename, single stop replacement, or sub-60s difference)")
        record = transition_index.get((old_date, new_date))
        if record is None:
            problems.append("no matching transition record")
        elif not any(c.get("trip_id") == trip_id for c in record.get("top_candidates", [])):
            problems.append("trip_id not among evaluated top_candidates of transition")
        messages = {msg.get("variant"): msg for msg in example.get("messages", []) or []}
        full = messages.get("cancel_full_descriptor")
        full_sha = ""
        if full is None:
            problems.append("missing cancel_full_descriptor message")
        else:
            full_sha = str(full.get("sha256", ""))
            try:
                raw = bytes.fromhex(str(full.get("protobuf_hex", "")))
            except ValueError:
                raw = b""
                problems.append("invalid protobuf hex")
            if raw:
                if hashlib.sha256(raw).hexdigest() != full_sha:
                    problems.append("protobuf hex does not match recorded sha256")
                try:
                    message = rt.FeedMessage()
                    message.ParseFromString(raw)
                    trip = message.entity[0].trip_update.trip
                    if message.entity[0].trip_update.trip.schedule_relationship != rt.TripDescriptor.CANCELED:
                        problems.append("full-descriptor protobuf is not CANCELED")
                    if trip.trip_id != trip_id:
                        problems.append("protobuf trip_id mismatch")
                    if trip.route_id != detail.get("old_route_id"):
                        problems.append("protobuf route_id mismatch")
                    direction = str(detail.get("old_direction_id", ""))
                    if direction.isdigit() and (not trip.HasField("direction_id") or str(trip.direction_id) != direction):
                        problems.append("protobuf direction_id missing/mismatch")
                    if not trip.HasField("start_date") or trip.start_date != str(example.get("service_date", "")).replace("-", ""):
                        problems.append("protobuf start_date mismatch")
                    if not trip.HasField("start_time") or not trip.start_time:
                        problems.append("protobuf start_time missing")
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"protobuf decode failed: {exc}")
            if full.get("message_status") != "SILENT_RETARGET":
                problems.append("full-descriptor protobuf not recorded as SILENT_RETARGET")
            if not (full.get("valid_old") is True and full.get("valid_new") is True):
                problems.append("full-descriptor protobuf not valid in both schedules")
        if problems:
            reports_problems.extend(f"{example_id}: {problem}" for problem in problems)
        else:
            verified += 1
        review_cross_refs[example_id] = {
            "trip_id": trip_id,
            "old_date": old_date,
            "new_date": new_date,
            "old_sha256": example.get("old_sha256", ""),
            "new_sha256": example.get("new_sha256", ""),
            "full_descriptor_sha256": full_sha,
        }

    s3_observed = {
        "reported_examples": len(reported),
        "verified_high_confidence_examples": verified,
        "problems": reports_problems,
    }
    s3_passed = verified >= THRESHOLDS["S3"]["min_verified_examples"] and len(reported) >= THRESHOLDS["S3"]["min_verified_examples"]
    s3 = {
        "id": "S3",
        "description": "At least three independently reviewable high-confidence collision examples (pinned archives, clear passenger-visible change, decoded full-descriptor protobuf valid in both with recorded SILENT_RETARGET).",
        "threshold": THRESHOLDS["S3"],
        "observed": s3_observed,
        "passed": s3_passed,
    }

    # S4 / review evidence
    review = _read_json(reports_dir / "high-confidence-review.json")
    reported_ids = _example_ids(reported)
    review_problems: list[str] = []
    items = (review or {}).get("items", []) if isinstance(review, dict) else []
    reviewed_ids = [str(item.get("id", "")) for item in items if isinstance(item, dict)]
    verdicts: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            review_problems.append("non-object review item")
            continue
        item_id = str(item.get("id", ""))
        verdict = str(item.get("verdict", ""))
        if verdict not in {"true_positive", "false_positive"}:
            review_problems.append(f"{item_id}: invalid verdict {verdict!r}")
            continue
        verdicts[item_id] = verdict
        expected = review_cross_refs.get(item_id)
        if expected is None:
            review_problems.append(f"{item_id}: reviewed item not in reported examples")
            continue
        for key in ("trip_id", "old_date", "new_date", "old_sha256", "new_sha256", "full_descriptor_sha256"):
            if item.get(key) != expected[key]:
                review_problems.append(f"{item_id}: {key} does not match reported example")
        checks = item.get("checks")
        if not isinstance(checks, dict) or not checks or not all(isinstance(v, bool) for v in checks.values()):
            review_problems.append(f"{item_id}: missing boolean checklist")
        if not str(item.get("notes", "")).strip():
            review_problems.append(f"{item_id}: missing review notes")
    if review is None:
        review_problems.append("reports/high-confidence-review.json missing")
    reviewed_total = len(verdicts)
    true_positives = sum(1 for verdict in verdicts.values() if verdict == "true_positive")
    precision = (true_positives / reviewed_total) if reviewed_total else 0.0
    missing_ids = sorted(set(reported_ids) - set(reviewed_ids))
    extra_ids = sorted(set(reviewed_ids) - set(reported_ids))
    if missing_ids:
        review_problems.append(f"unreviewed reported examples: {missing_ids}")
    if extra_ids:
        review_problems.append(f"reviewed ids not reported: {extra_ids}")
    s4_observed = {
        "reported_examples": len(reported_ids),
        "reviewed_total": reviewed_total,
        "true_positives": true_positives,
        "false_positives": reviewed_total - true_positives,
        "precision": precision,
        "missing_review_ids": missing_ids,
        "review_problems": review_problems,
    }
    s4_passed = (
        reviewed_total >= THRESHOLDS["S4"]["min_reviewed"]
        and reviewed_total == len(reported_ids)
        and set(reviewed_ids) == set(reported_ids)
        and precision >= THRESHOLDS["S4"]["min_precision"]
        and not review_problems
    )
    s4 = {
        "id": "S4",
        "description": "Precision >= 95% on manually reviewed high-confidence reports; every reported example is reviewed with explicit checklist and notes.",
        "threshold": THRESHOLDS["S4"],
        "observed": s4_observed,
        "passed": s4_passed,
    }
    return s3, s4


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", default=str(DEFAULT_CORPUS))
    parser.add_argument("--reports-dir", default=str(DEFAULT_REPORTS))
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    reports_dir = Path(args.reports_dir)
    out = Path(args.out) if args.out else reports_dir / "gate.json"
    manifest = _read_json(Path(args.manifest)) or {"feeds": [], "transitions": [], "selection": {}}
    feeds = {entry["date"]: entry for entry in manifest.get("feeds", [])}

    s1 = check_s1(Path(args.corpus_dir))
    control_false_positives = s1.pop("_control_false_positives_for_k3")

    transitions_payload = _read_json(reports_dir / "historical-transitions.json")
    transitions = (transitions_payload or {}).get("transitions", [])
    pinned_mismatches: list[str] = []
    for record in transitions:
        for side in ("old", "new"):
            side_info = record.get(side, {})
            entry = feeds.get(side_info.get("date"))
            if entry is None:
                pinned_mismatches.append(f"{record.get('index')}:{side}:date-not-pinned")
            elif side_info.get("sha256") != entry["sha256"] or side_info.get("archive_url") != entry["archive_url"]:
                pinned_mismatches.append(f"{record.get('index')}:{side}:hash-or-url-mismatch")
    manifest_transition_dates = [(t["old"], t["new"]) for t in manifest.get("transitions", [])]
    report_transition_dates = [(r["old"]["date"], r["new"]["date"]) for r in transitions]
    transitions_match_manifest = report_transition_dates == manifest_transition_dates
    substantive = sum(int(record.get("counts", {}).get("clear_passenger_change_collisions", 0)) for record in transitions)
    s2_observed = {
        "feeds_pinned": manifest.get("selection", {}).get("selected_feed_count", 0),
        "manifest_transition_count": manifest.get("selection", {}).get("transition_count", 0),
        "transitions_evaluated": len(transitions),
        "pinned_hash_mismatches": len(pinned_mismatches),
        "pinned_mismatch_details": pinned_mismatches[:10],
        "report_transitions_match_manifest": transitions_match_manifest,
        "total_common_trip_ids": sum(int(r.get("counts", {}).get("common_ids", 0)) for r in transitions),
    }
    s2_passed = (
        len(transitions) >= THRESHOLDS["S2"]["min_transitions"]
        and len(pinned_mismatches) == 0
        and transitions_match_manifest
    )
    s2 = {
        "id": "S2",
        "description": "Evaluate at least 30 real public historical GTFS schedule transitions using pinned archives verified by SHA-256.",
        "threshold": THRESHOLDS["S2"],
        "observed": s2_observed,
        "passed": s2_passed,
    }

    s3, s4 = check_examples(reports_dir, manifest, transitions_payload)

    # K1
    k1_triggered = len(transitions) < THRESHOLDS["K1"]["required_transitions"] or substantive < THRESHOLDS["K1"]["min_substantive_collisions"]
    k1 = {
        "id": "K1",
        "description": "Fewer than two substantive collisions across 50 representative transitions.",
        "observed": {
            "transitions_evaluated": len(transitions),
            "required_transitions": THRESHOLDS["K1"]["required_transitions"],
            "substantive_collisions": substantive,
            "min_substantive_collisions": THRESHOLDS["K1"]["min_substantive_collisions"],
            "transitions_with_collisions": sum(
                1 for r in transitions if int(r.get("counts", {}).get("clear_passenger_change_collisions", 0)) > 0
            ),
        },
        "triggered": k1_triggered,
    }

    # K2
    prior = _read_json(reports_dir / "prior-art-check.json")
    if prior is None or "gtfs_semantic_diff" not in prior:
        k2_observed = {"evidence_present": False, "pinned_commit_matches": False}
        k2_triggered = True
    else:
        sem = prior["gtfs_semantic_diff"]
        observed_kill = prior.get("kill_k2", {}).get("observed", {})
        pinned_matches = sem.get("pinned_commit") == PINNED_SEMANTIC_DIFF_COMMIT and sem.get("checked_out_commit") == PINNED_SEMANTIC_DIFF_COMMIT
        reads_rt = bool(observed_kill.get("reads_gtfs_realtime", sem.get("reads_gtfs_realtime", True)))
        old_new_static = bool(observed_kill.get("supports_old_new_static_diff", sem.get("supports_old_new_static_diff", False)))
        trivial_equiv = bool(
            observed_kill.get(
                "equivalent_realtime_consequences_with_trivial_config",
                sem.get("equivalent_realtime_consequences_with_trivial_config", True),
            )
        )
        k2_observed = {
            "evidence_present": True,
            "tool": observed_kill.get("tool", "niyalist/gtfs-semantic-diff"),
            "pinned_commit": sem.get("pinned_commit"),
            "checked_out_commit": sem.get("checked_out_commit"),
            "pinned_commit_matches": pinned_matches,
            "realtime_symbol_hit_count": int(observed_kill.get("realtime_symbol_hit_count", sem.get("realtime_symbol_hit_count", 0))),
            "reads_gtfs_realtime": reads_rt,
            "supports_old_new_static_diff": old_new_static,
            "equivalent_realtime_consequences_with_trivial_config": trivial_equiv,
        }
        k2_triggered = (not pinned_matches) or trivial_equiv or (reads_rt and old_new_static)
    k2 = {
        "id": "K2",
        "description": "Existing semantic-diff tooling can produce equivalent realtime consequences with a trivial configuration change.",
        "observed": k2_observed,
        "triggered": k2_triggered,
    }

    # K3
    precision = s4["observed"]["precision"]
    review_available = s4["observed"]["reviewed_total"] > 0
    k3_triggered = control_false_positives >= 2 or (not review_available) or precision < THRESHOLDS["K3"]["min_precision"]
    k3 = {
        "id": "K3",
        "description": "Ordinary timetable changes repeatedly produce indistinguishable false positives (>=2 clean-control false positives, or reviewed high-confidence precision <95%).",
        "observed": {
            "control_false_positives": control_false_positives,
            "controls_total": s1["observed"]["controls_total"],
            "review_precision": precision if review_available else None,
            "min_precision": THRESHOLDS["K3"]["min_precision"],
        },
        "triggered": k3_triggered,
    }

    criteria = [s1, s2, s3, s4]
    kill_criteria = [k1, k2, k3]
    all_success_passed = all(item["passed"] for item in criteria)
    kill_triggered = any(item["triggered"] for item in kill_criteria)
    gate_payload = {
        "schema_version": 1,
        "project": "tripswap",
        "criteria_source": "proposals/batch-04-codex.md lines 23-105; gate protocol 2026-12-27",
        "thresholds": THRESHOLDS,
        "criteria": criteria,
        "kill_criteria": kill_criteria,
        "all_success_passed": all_success_passed,
        "kill_triggered": kill_triggered,
        "gate_passed": all_success_passed and not kill_triggered,
        "evidence_files": [
            "fixtures/corpus/*.json",
            "fixtures/manifest.json",
            "experiments/mbta_sample.json",
            "reports/historical-transitions.json",
            "reports/historical-examples.json",
            "reports/high-confidence-review.json",
            "reports/prior-art-check.json",
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(gate_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(f"gate_passed={gate_payload['gate_passed']} all_success_passed={all_success_passed} kill_triggered={kill_triggered}")
    for item in criteria:
        print(f"  {item['id']}: passed={item['passed']} observed={json.dumps(item['observed'], sort_keys=True)}")
    for item in kill_criteria:
        print(f"  {item['id']}: triggered={item['triggered']} observed={json.dumps(item['observed'], sort_keys=True)}")
    return 0 if gate_payload["gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
