"""Historical schedule-transition evaluation with pinned public GTFS archives.

The runner verifies pinned archives by SHA-256, computes semantic trip
collisions for each old/new schedule pair, and replays synthetic GTFS-Realtime
protobuf updates (minimal and fully specified descriptors) against both
schedules with the real evaluator.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import heapq
import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from .evaluate import evaluate_feed
from .gtfs import Schedule, file_sha256
from .matching import compare_schedules, describe_trip_change
from .report import markdown_table, render_html, render_junit, write_csv, write_json, write_text
from .rt import generate_trip_update
from .timeutil import format_gtfs_date, format_gtfs_time

MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MESSAGE_VARIANTS = (
    "cancel_minimal",
    "cancel_route_date",
    "cancel_full_descriptor",
    "delay_stop_sequence",
    "skip_stop_id",
)
CATEGORY_FLAGS = (
    "route_changed",
    "direction_changed",
    "active_dates_changed",
    "frequencies_changed",
    "stop_ids_changed",
    "stop_added",
    "stop_removed",
    "stop_reordered",
    "stop_sequence_renumbered",
    "times_changed",
)
HIGH_CONFIDENCE_CRITERIA = {
    "name": "full-descriptor silent retarget with clear passenger-visible change",
    "conditions": [
        "trip_id exists in both schedules and has at least one common active service date D",
        "same route_id and same direction_id in both schedules",
        "same first arrival/departure time, so TripDescriptor(trip_id, route_id, direction_id, start_date, start_time) is valid in both",
        "stop ID sequence differs (stop added/removed/reordered) OR a matched stop time differs by at least 60 seconds",
        "the synthetic full-descriptor CANCELED protobuf message evaluates to SILENT_RETARGET against the real pair",
    ],
}


class HistoricalError(RuntimeError):
    pass


def load_manifest(path: str | os.PathLike[str]) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ensure_feed_file(entry: dict[str, Any], cache_dir: str | os.PathLike[str], *, allow_download: bool = True) -> Path:
    """Return a local archive path matching the pinned SHA-256, downloading it if needed (bounded)."""
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{entry['date']}.zip"
    expected = entry["sha256"]
    if path.exists():
        actual = file_sha256(path)
        if actual == expected:
            return path
        if not allow_download:
            raise HistoricalError(f"{path}: sha256 mismatch ({actual} != {expected})")
    if not allow_download:
        raise HistoricalError(f"{path}: missing and downloads are disabled")
    tmp = path.with_suffix(".zip.part")
    request = urllib.request.Request(entry["archive_url"], headers={"User-Agent": "tripswap/0.1"})
    total = 0
    with urllib.request.urlopen(request, timeout=120) as response, open(tmp, "wb") as handle:
        length = response.headers.get("Content-Length")
        if length is not None and int(length) > MAX_DOWNLOAD_BYTES:
            raise HistoricalError(f"{entry['archive_url']}: content-length {length} exceeds bound {MAX_DOWNLOAD_BYTES}")
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise HistoricalError(f"{entry['archive_url']}: download exceeds bound {MAX_DOWNLOAD_BYTES} bytes")
            handle.write(chunk)
    actual = file_sha256(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)
        raise HistoricalError(f"downloaded {entry['archive_url']} sha256 {actual} != pinned {expected}")
    os.replace(tmp, path)
    return path


def _midday_utc(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, 12, 0, tzinfo=dt.timezone.utc).timestamp())


def _first_time(summary: Any) -> int:
    return summary.first_arrival if summary.first_arrival >= 0 else summary.first_departure


_DIRECTIONAL_TOKENS = {
    "n",
    "s",
    "e",
    "w",
    "ne",
    "nw",
    "se",
    "sw",
    "nb",
    "sb",
    "eb",
    "wb",
    "opp",
    "opposite",
    "inbound",
    "outbound",
}


def normalize_stop_name(name: str) -> str:
    """Normalize a stop name for platform/directional-rename comparison.

    Example: "Wyoming Hill - Main St @ W Wyoming Ave" and
    "Wyoming Hill - Main St @ E Wyoming Ave" both normalize to
    "wyoming hill main st wyoming ave".
    """
    text = str(name).lower().replace("@", " ").replace("-", " ").replace("/", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(token for token in text.split() if token not in _DIRECTIONAL_TOKENS)


def _names_related(first: str, second: str) -> bool:
    """True if two normalized stop names are equal or one contains the other."""
    if not first or not second:
        return False
    return first == second or first in second or second in first


def _stop_pattern_changed(detail: dict[str, Any]) -> bool:
    """True when the stop pattern changes in a passenger-visible way.

    Counts pure stop additions/removals, stop reordering, and equal-count
    replacements of at least two stops with unrelated normalized names.
    Single 1:1 stop replacements and platform/directional/containment renames
    (same normalized name, or one name containing the other) are excluded.
    """
    if detail.get("stop_reordered"):
        return True
    removed = detail.get("removed_stops") or []
    added = detail.get("added_stops") or []
    if not removed and not added:
        return False
    if not removed or not added:
        # Pure stop addition or removal: the stop count changes.
        return True
    removed_names = [normalize_stop_name(stop.get("stop_name", "")) for stop in removed]
    added_names = [normalize_stop_name(stop.get("stop_name", "")) for stop in added]
    related_all = all(any(_names_related(r, a) for a in added_names) for r in removed_names) and all(
        any(_names_related(a, r) for r in removed_names) for a in added_names
    )
    if related_all:
        return False
    if len(removed) != len(added):
        return True
    if len(removed) == 1:
        # Conservative: one-for-one stop replacement at unchanged stop count is treated as a
        # stop/platform relocation unless matched stop times also shift by >= 60 s.
        return False
    return sorted(removed_names) != sorted(added_names)


def _max_time_delta(detail: dict[str, Any]) -> int:
    max_delta = 0
    for diff in detail.get("time_differences", []) or []:
        for key in ("arrival_delta", "departure_delta"):
            value = diff.get(key)
            if isinstance(value, int):
                max_delta = max(max_delta, abs(value))
    return max_delta


def _candidate_score(detail: dict[str, Any], full_descriptor: bool) -> int:
    score = 0
    if _stop_pattern_changed(detail):
        score += 1000 + 100 * (
            len(detail.get("removed_stops") or []) + len(detail.get("added_stops") or [])
        )
    if full_descriptor:
        score += 1000
    if detail.get("first_departure_delta") == 0:
        score += 500
    if detail.get("old_first_stop_id") == detail.get("new_first_stop_id"):
        score += 300
    score += min(_max_time_delta(detail), 3600)
    return score


def _clear_passenger_change(detail: dict[str, Any]) -> bool:
    if _stop_pattern_changed(detail):
        return True
    return _max_time_delta(detail) >= 60


# Public aliases used by the gate checker.
stop_pattern_changed = _stop_pattern_changed
clear_passenger_change = _clear_passenger_change


def _message_variants(
    old: Schedule,
    new: Schedule,
    trip_id: str,
    day: dt.date,
    old_summary: Any,
    old_sig: Any,
    feed_version: str,
) -> dict[str, Any]:
    timestamp = _midday_utc(day)
    start_date = format_gtfs_date(day)
    first_time = _first_time(old_summary)
    old_trip = old.trips[trip_id]
    direction_id = int(old_trip.direction_id) if old_trip.direction_id.isdigit() else None
    has_freq = bool(old_sig.frequencies)
    start_time_extra = format_gtfs_time(old_sig.frequencies[0].start_time) if has_freq else None
    full_start_time = start_time_extra if has_freq else (format_gtfs_time(first_time) if first_time >= 0 else None)

    messages: dict[str, Any] = {}
    messages["cancel_minimal"] = generate_trip_update(
        "cancel",
        trip_id,
        start_date=start_date if has_freq else None,
        start_time=start_time_extra,
        timestamp=timestamp,
        feed_version=feed_version,
    )
    messages["cancel_route_date"] = generate_trip_update(
        "cancel",
        trip_id,
        route_id=old_trip.route_id,
        start_date=start_date,
        start_time=start_time_extra,
        timestamp=timestamp,
        feed_version=feed_version,
    )
    messages["cancel_full_descriptor"] = generate_trip_update(
        "cancel",
        trip_id,
        route_id=old_trip.route_id,
        direction_id=direction_id,
        start_date=start_date,
        start_time=full_start_time,
        timestamp=timestamp,
        feed_version=feed_version,
    )
    stop_times = old_sig.stop_times
    if stop_times:
        middle = stop_times[len(stop_times) // 2]
        middle_seq = middle.stop_sequence
        middle_stop = middle.stop_id
    else:
        middle_seq = None
        middle_stop = None
    if middle_seq is not None:
        messages["delay_stop_sequence"] = generate_trip_update(
            "delay",
            trip_id,
            start_date=start_date,
            start_time=start_time_extra,
            stop_sequence=middle_seq,
            delay=300,
            timestamp=timestamp,
            feed_version=feed_version,
        )
        messages["skip_stop_id"] = generate_trip_update(
            "skip",
            trip_id,
            start_date=start_date,
            start_time=start_time_extra,
            stop_id=middle_stop,
            timestamp=timestamp,
            feed_version=feed_version,
        )
    return messages


def _analyze_pair(
    old: Schedule,
    new: Schedule,
    *,
    index: int,
    old_entry: dict[str, Any],
    new_entry: dict[str, Any],
    synthetic_limit: int = 5,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    diff = compare_schedules(old, new)
    old_sum = old.summaries()
    new_sum = new.summaries()
    candidates = list(diff.same_date_collision_ids)

    category_counts = {flag: 0 for flag in CATEGORY_FLAGS}
    full_descriptor_count = 0
    clear_change_count = 0
    high_confidence_analytic_count = 0
    common_date_counts: list[int] = []
    top_heap: list[tuple[int, str, dict[str, Any]]] = []

    for trip_id in candidates:
        old_dates = old.trip_active_dates(trip_id)
        new_dates = new.trip_active_dates(trip_id)
        common_dates = sorted(old_dates & new_dates)
        if not common_dates:
            continue  # defensive; same_date_collision_ids already checked
        day = common_dates[0]
        detail = describe_trip_change(old, new, trip_id)
        a = old_sum[trip_id]
        b = new_sum[trip_id]
        first_a = _first_time(a)
        first_b = _first_time(b)
        full_descriptor = (
            a.route_id == b.route_id
            and a.direction_id == b.direction_id
            and first_a == first_b
            and first_a >= 0
            and not old.frequencies.get(trip_id)
            and not new.frequencies.get(trip_id)
        )
        flags = set(detail["flags"])
        for flag in CATEGORY_FLAGS:
            if flag in flags:
                category_counts[flag] += 1
        clear_change = _clear_passenger_change(detail)
        if clear_change:
            clear_change_count += 1
        if full_descriptor:
            full_descriptor_count += 1
        if full_descriptor and clear_change:
            high_confidence_analytic_count += 1
        common_date_counts.append(len(common_dates))
        score = _candidate_score(detail, full_descriptor)
        candidate = {
            "trip_id": trip_id,
            "service_date": day.isoformat(),
            "common_dates_count": len(common_dates),
            "score": score,
            "full_descriptor_candidate": full_descriptor,
            "clear_passenger_change": clear_change,
            "high_confidence_candidate": full_descriptor and clear_change,
            "detail": detail,
            "old_summary": a.to_dict(),
            "new_summary": b.to_dict(),
        }
        entry = (score, trip_id, candidate)
        if len(top_heap) < synthetic_limit:
            heapq.heappush(top_heap, entry)
        elif entry[:2] > top_heap[0][:2]:
            heapq.heapreplace(top_heap, entry)

    top_candidates = sorted(top_heap, key=lambda item: (-item[0], item[1]))
    synthetic_counts: dict[str, dict[str, int]] = {variant: {} for variant in MESSAGE_VARIANTS}
    synthetic_total = 0
    verified_full_descriptor = 0
    analytic_vs_eval_mismatch = 0
    evaluated_candidates: list[dict[str, Any]] = []
    old_version = old.feed_version()

    for score, trip_id, candidate in top_candidates:
        old_sig = old.signature(trip_id)
        new_sig = new.signature(trip_id)
        day = dt.date.fromisoformat(candidate["service_date"])
        messages = _message_variants(old, new, trip_id, day, old_sum[trip_id], old_sig, old_version)
        results: list[dict[str, Any]] = []
        status_by_variant: dict[str, str] = {}
        for variant in MESSAGE_VARIANTS:
            message = messages.get(variant)
            if message is None:
                continue
            raw = message.SerializeToString()
            evaluation = evaluate_feed(raw, old, new, diff=diff)
            status = evaluation.message_status
            status_by_variant[variant] = status
            synthetic_total += 1
            variant_counts = synthetic_counts[variant]
            variant_counts[status] = variant_counts.get(status, 0) + 1
            entity = evaluation.entities[0] if evaluation.entities else None
            results.append(
                {
                    "variant": variant,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "protobuf_hex": raw.hex(),
                    "message_status": status,
                    "entity_statuses": [e.status for e in evaluation.entities],
                    "valid_old": entity.valid_old if entity else False,
                    "valid_new": entity.valid_new if entity else False,
                    "rule_codes_old": entity.old.codes if entity and entity.old else [],
                    "rule_codes_new": entity.new.codes if entity and entity.new else [],
                    "summary": entity.summary if entity else "",
                    "feed_version_relation": evaluation.feed_version_relation,
                }
            )
        full_status = status_by_variant.get("cancel_full_descriptor")
        if candidate["full_descriptor_candidate"]:
            if full_status == "SILENT_RETARGET":
                verified_full_descriptor += 1
            else:
                analytic_vs_eval_mismatch += 1
        candidate["messages"] = results
        candidate["old_signature_meta"] = {
            "route_id": old_sig.route_id,
            "direction_id": old_sig.direction_id,
            "n_stops": len(old_sig.stop_times),
            "first_arrival": format_gtfs_time(old_sig.first_stop_arrival())
            if old_sig.first_stop_arrival() >= 0
            else "",
            "active_date_count": len(old_sig.active_dates),
            "frequencies": [f.to_dict() for f in old_sig.frequencies],
        }
        candidate["new_signature_meta"] = {
            "route_id": new_sig.route_id,
            "direction_id": new_sig.direction_id,
            "n_stops": len(new_sig.stop_times),
            "first_arrival": format_gtfs_time(new_sig.first_stop_arrival())
            if new_sig.first_stop_arrival() >= 0
            else "",
            "active_date_count": len(new_sig.active_dates),
            "frequencies": [f.to_dict() for f in new_sig.frequencies],
        }
        if (
            candidate["full_descriptor_candidate"]
            and candidate["clear_passenger_change"]
            and full_status == "SILENT_RETARGET"
        ):
            candidate["high_confidence_verified"] = True
            evaluated_candidates.append(candidate)
        else:
            candidate["high_confidence_verified"] = False

    counts = dict(diff.counts)
    counts.update(
        {
            "collisions_with_common_service_date": len(candidates),
            "full_descriptor_collisions": full_descriptor_count,
            "clear_passenger_change_collisions": clear_change_count,
            "high_confidence_analytic": high_confidence_analytic_count,
            "full_descriptor_verified_in_synthetic_sample": verified_full_descriptor,
            "synthetic_candidates_evaluated": len(top_candidates),
            "synthetic_messages_evaluated": synthetic_total,
            "full_descriptor_analytic_vs_eval_mismatches": analytic_vs_eval_mismatch,
            "max_common_active_dates_for_a_collision": max(common_date_counts) if common_date_counts else 0,
        }
    )
    transition = {
        "index": index,
        "old": {
            "date": old_entry["date"],
            "archive_url": old_entry["archive_url"],
            "sha256": old_entry["sha256"],
            "size_bytes": old_entry["size_bytes"],
            "feed_version": old_version,
            "label": old.label,
        },
        "new": {
            "date": new_entry["date"],
            "archive_url": new_entry["archive_url"],
            "sha256": new_entry["sha256"],
            "size_bytes": new_entry["size_bytes"],
            "feed_version": new.feed_version(),
            "label": new.label,
        },
        "counts": counts,
        "collision_categories": category_counts,
        "synthetic_status_counts": synthetic_counts,
        "top_candidates": [
            {
                "trip_id": c["trip_id"],
                "service_date": c["service_date"],
                "common_dates_count": c["common_dates_count"],
                "score": c["score"],
                "full_descriptor_candidate": c["full_descriptor_candidate"],
                "high_confidence_verified": c.get("high_confidence_verified", False),
                "flags": c["detail"]["flags"],
                "old_route_id": c["detail"]["old_route_id"],
                "new_route_id": c["detail"]["new_route_id"],
                "old_first_departure": c["detail"]["old_first_departure"],
                "new_first_departure": c["detail"]["new_first_departure"],
                "old_n_stops": c["detail"]["old_n_stops"],
                "new_n_stops": c["detail"]["new_n_stops"],
                "old_first_stop_id": c["detail"]["old_first_stop_id"],
                "new_first_stop_id": c["detail"]["new_first_stop_id"],
                "removed_stops": c["detail"]["removed_stops"],
                "added_stops": c["detail"]["added_stops"],
                "synthetic_statuses": {r["variant"]: r["message_status"] for r in c.get("messages", [])},
            }
            for _, _, c in top_candidates
        ],
    }
    return transition, evaluated_candidates


def run_historical(
    manifest_path: str | os.PathLike[str],
    cache_dir: str | os.PathLike[str],
    reports_dir: str | os.PathLike[str],
    *,
    workdir: str | os.PathLike[str] | None = None,
    synthetic_limit: int = 5,
    example_count: int = 5,
    allow_download: bool = True,
    max_transitions: int | None = None,
) -> dict[str, Any]:
    """Evaluate the pinned transitions, write reports, and return the JSON payload."""
    manifest = load_manifest(manifest_path)
    feeds = {entry["date"]: entry for entry in manifest["feeds"]}
    transitions = manifest["transitions"]
    if max_transitions is not None:
        transitions = transitions[:max_transitions]
    if workdir is not None:
        Path(workdir).mkdir(parents=True, exist_ok=True)

    paths: dict[str, Path] = {}
    for entry in manifest["feeds"]:
        if not allow_download:
            cache = Path(cache_dir) / f"{entry['date']}.zip"
            if not cache.exists():
                continue
            paths[entry["date"]] = ensure_feed_file(entry, cache_dir, allow_download=False)
        else:
            paths[entry["date"]] = ensure_feed_file(entry, cache_dir, allow_download=True)

    results: list[dict[str, Any]] = []
    example_pool: list[dict[str, Any]] = []
    schedule: Schedule | None = None
    schedule_date: str | None = None
    try:
        for transition in transitions:
            old_date = transition["old"]
            new_date = transition["new"]
            if old_date not in paths or new_date not in paths:
                raise HistoricalError(f"missing archive for transition {old_date}->{new_date}")
            if schedule is None or schedule_date != old_date:
                if schedule is not None:
                    schedule.close()
                schedule = Schedule.from_zip(paths[old_date], label=f"mbta-{old_date}", workdir=workdir)
                schedule_date = old_date
            new_schedule = Schedule.from_zip(paths[new_date], label=f"mbta-{new_date}", workdir=workdir)
            try:
                record, candidates = _analyze_pair(
                    schedule,
                    new_schedule,
                    index=int(transition["index"]),
                    old_entry=feeds[old_date],
                    new_entry=feeds[new_date],
                    synthetic_limit=synthetic_limit,
                )
            finally:
                # The new schedule becomes the old schedule for the next adjacent transition.
                schedule.close()
                schedule = new_schedule
                schedule_date = new_date
            results.append(record)
            for candidate in candidates:
                example_pool.append(
                    {
                        **candidate,
                        "transition_index": record["index"],
                        "old_date": old_date,
                        "new_date": new_date,
                        "old_archive_url": feeds[old_date]["archive_url"],
                        "old_sha256": feeds[old_date]["sha256"],
                        "old_feed_version": record["old"]["feed_version"],
                        "new_archive_url": feeds[new_date]["archive_url"],
                        "new_sha256": feeds[new_date]["sha256"],
                        "new_feed_version": record["new"]["feed_version"],
                    }
                )
            print(
                f"transition {record['index']:02d} {old_date}->{new_date}: "
                f"collisions={record['counts']['collisions_with_common_service_date']} "
                f"full_descriptor={record['counts']['full_descriptor_collisions']} "
                f"full_descriptor_verified={record['counts']['full_descriptor_verified_in_synthetic_sample']}",
                flush=True,
            )
    finally:
        if schedule is not None:
            schedule.close()

    pool_sorted = sorted(
        example_pool,
        key=lambda c: (-int(c["score"]), int(c["transition_index"]), str(c["trip_id"])),
    )
    examples: list[dict[str, Any]] = []
    used_transitions: set[int] = set()
    used_routes: set[str] = set()
    selected_keys: set[tuple[int, str]] = set()
    for candidate in pool_sorted:
        if len(examples) >= example_count:
            break
        key = (int(candidate["transition_index"]), str(candidate["trip_id"]))
        if candidate["transition_index"] in used_transitions:
            continue
        route = str(candidate["detail"].get("old_route_id", ""))
        if route in used_routes and len(used_routes) < example_count:
            continue
        examples.append(candidate)
        selected_keys.add(key)
        used_transitions.add(candidate["transition_index"])
        used_routes.add(route)
    if len(examples) < example_count:
        for candidate in pool_sorted:
            if len(examples) >= example_count:
                break
            key = (int(candidate["transition_index"]), str(candidate["trip_id"]))
            if key in selected_keys or candidate["transition_index"] in used_transitions:
                continue
            examples.append(candidate)
            selected_keys.add(key)
            used_transitions.add(candidate["transition_index"])

    for example in examples:
        example["id"] = f"{example['old_date']}->{example['new_date']}:{example['trip_id']}"
    payload = _build_payload(manifest, results, examples, synthetic_limit)
    write_historical_reports(payload, reports_dir)
    return payload


def _sum_counts(results: list[dict[str, Any]], key: str) -> int:
    return sum(int(record["counts"].get(key, 0)) for record in results)


def _build_payload(
    manifest: dict[str, Any],
    results: list[dict[str, Any]],
    examples: list[dict[str, Any]],
    synthetic_limit: int,
) -> dict[str, Any]:
    total_collisions = _sum_counts(results, "collisions_with_common_service_date")
    total_full = _sum_counts(results, "full_descriptor_collisions")
    total_high_conf_analytic = _sum_counts(results, "high_confidence_analytic")
    category_totals = {
        flag: sum(int(record["collision_categories"].get(flag, 0)) for record in results) for flag in CATEGORY_FLAGS
    }
    synthetic_totals: dict[str, dict[str, int]] = {}
    for record in results:
        for variant, counts in record["synthetic_status_counts"].items():
            target = synthetic_totals.setdefault(variant, {})
            for status, count in counts.items():
                target[status] = target.get(status, 0) + int(count)
    summary = {
        "feeds_pinned": manifest["selection"]["selected_feed_count"],
        "transitions_evaluated": len(results),
        "transitions_with_collisions": sum(
            1 for record in results if record["counts"].get("collisions_with_common_service_date", 0) > 0
        ),
        "transitions_with_full_descriptor_collisions": sum(
            1 for record in results if record["counts"].get("full_descriptor_collisions", 0) > 0
        ),
        "total_common_trip_ids": _sum_counts(results, "common_ids"),
        "total_old_trips": _sum_counts(results, "old_trips"),
        "total_new_trips": _sum_counts(results, "new_trips"),
        "total_only_old_ids": _sum_counts(results, "only_old_ids"),
        "total_only_new_ids": _sum_counts(results, "only_new_ids"),
        "total_layout_retargeted_same_id": _sum_counts(results, "same_id_layout_retargeted"),
        "total_calendar_only_same_id": _sum_counts(results, "same_id_calendar_only"),
        "total_collisions_with_common_service_date": total_collisions,
        "total_full_descriptor_collisions": total_full,
        "total_clear_passenger_change_collisions": _sum_counts(results, "clear_passenger_change_collisions"),
        "total_high_confidence_analytic": total_high_conf_analytic,
        "synthetic_candidate_limit_per_transition": synthetic_limit,
        "synthetic_messages_evaluated": _sum_counts(results, "synthetic_messages_evaluated"),
        "full_descriptor_analytic_vs_eval_mismatches": _sum_counts(
            results, "full_descriptor_analytic_vs_eval_mismatches"
        ),
        "collision_categories": category_totals,
        "high_confidence_examples_in_report": len(examples),
    }
    return {
        "schema_version": 1,
        "dataset": manifest["dataset"],
        "source_archive_list_url": manifest["source_archive_list_url"],
        "archive_list_snapshot": manifest["archive_list_snapshot"],
        "archive_list_sha256": manifest["archive_list_sha256"],
        "selection": manifest["selection"],
        "caveats": manifest["caveats"],
        "high_confidence_criteria": HIGH_CONFIDENCE_CRITERIA,
        "summary": summary,
        "synthetic_evaluation": {
            "description": (
                "For the top synthetic_limit collision candidates per transition (ranked by score), five synthetic "
                "GTFS-Realtime protobuf messages generated from the old schedule were replayed against both schedules. "
                "Simulated updates are not evidence that any such RT update was actually published or reached passengers."
            ),
            "variant_descriptions": {
                "cancel_minimal": "TripUpdate CANCELED with trip_id only; header timestamp is noon UTC on the first common active date.",
                "cancel_route_date": "TripUpdate CANCELED with trip_id, old route_id and start_date.",
                "cancel_full_descriptor": "TripUpdate CANCELED with trip_id, old route_id, direction_id, start_date and start_time=old first arrival.",
                "delay_stop_sequence": "TripUpdate SCHEDULED with +300s delay at the old trip's middle stop_sequence (start_date only).",
                "skip_stop_id": "TripUpdate SCHEDULED with SKIPPED at the old trip's middle stop_id (start_date only).",
            },
            "status_counts_by_variant": synthetic_totals,
        },
        "transitions": results,
        "high_confidence_examples": examples,
    }


def write_historical_reports(payload: dict[str, Any], reports_dir: str | os.PathLike[str]) -> None:
    out = Path(reports_dir)
    summary = payload["summary"]
    write_json(out / "historical-transitions.json", payload)
    write_json(out / "historical-examples.json", {
        "schema_version": 1,
        "high_confidence_criteria": payload["high_confidence_criteria"],
        "caveats": payload["caveats"],
        "examples": payload["high_confidence_examples"],
    })

    rows: list[dict[str, Any]] = []
    for record in payload["transitions"]:
        counts = record["counts"]
        synth = record["synthetic_status_counts"]
        agg: dict[str, int] = {}
        for variant_counts in synth.values():
            for status, count in variant_counts.items():
                agg[status] = agg.get(status, 0) + int(count)
        rows.append(
            {
                "transition_index": record["index"],
                "old_date": record["old"]["date"],
                "new_date": record["new"]["date"],
                "old_archive_url": record["old"]["archive_url"],
                "new_archive_url": record["new"]["archive_url"],
                "old_sha256": record["old"]["sha256"],
                "new_sha256": record["new"]["sha256"],
                "old_feed_version": record["old"]["feed_version"],
                "new_feed_version": record["new"]["feed_version"],
                "old_trips": counts.get("old_trips", 0),
                "new_trips": counts.get("new_trips", 0),
                "common_ids": counts.get("common_ids", 0),
                "only_old_ids": counts.get("only_old_ids", 0),
                "only_new_ids": counts.get("only_new_ids", 0),
                "layout_retargeted_same_id": counts.get("same_id_layout_retargeted", 0),
                "calendar_only_same_id": counts.get("same_id_calendar_only", 0),
                "collisions_with_common_service_date": counts.get("collisions_with_common_service_date", 0),
                "full_descriptor_collisions": counts.get("full_descriptor_collisions", 0),
                "high_confidence_analytic": counts.get("high_confidence_analytic", 0),
                "clear_passenger_change_collisions": counts.get("clear_passenger_change_collisions", 0),
                "stops_changed": record["collision_categories"].get("stop_ids_changed", 0),
                "stop_added": record["collision_categories"].get("stop_added", 0),
                "stop_removed": record["collision_categories"].get("stop_removed", 0),
                "times_changed": record["collision_categories"].get("times_changed", 0),
                "route_changed": record["collision_categories"].get("route_changed", 0),
                "direction_changed": record["collision_categories"].get("direction_changed", 0),
                "synthetic_candidates": counts.get("synthetic_candidates_evaluated", 0),
                "synthetic_messages": counts.get("synthetic_messages_evaluated", 0),
                "synthetic_silent_retarget": agg.get("SILENT_RETARGET", 0),
                "synthetic_equivalent": agg.get("EQUIVALENT", 0),
                "synthetic_valid_old_only": agg.get("VALID_OLD_ONLY", 0),
                "synthetic_valid_new_only": agg.get("VALID_NEW_ONLY", 0),
                "synthetic_invalid_both": agg.get("INVALID_BOTH", 0),
            }
        )
    write_csv(
        out / "historical-transitions.csv",
        [
            "transition_index", "old_date", "new_date", "old_archive_url", "new_archive_url", "old_sha256", "new_sha256",
            "old_feed_version", "new_feed_version", "old_trips", "new_trips", "common_ids", "only_old_ids", "only_new_ids",
            "layout_retargeted_same_id", "calendar_only_same_id", "collisions_with_common_service_date",
            "full_descriptor_collisions", "high_confidence_analytic", "clear_passenger_change_collisions",
            "stops_changed", "stop_added", "stop_removed", "times_changed", "route_changed", "direction_changed",
            "synthetic_candidates", "synthetic_messages", "synthetic_silent_retarget", "synthetic_equivalent",
            "synthetic_valid_old_only", "synthetic_valid_new_only", "synthetic_invalid_both",
        ],
        rows,
    )

    junit_cases = [
        {
            "name": f"transition_{record['index']:02d}_{record['old']['date']}_{record['new']['date']}",
            "classname": "tripswap.historical.mbta",
            "passed": record["counts"].get("full_descriptor_analytic_vs_eval_mismatches", 0) == 0,
            "message": "full-descriptor analytic/evaluation mismatch"
            if record["counts"].get("full_descriptor_analytic_vs_eval_mismatches", 0)
            else "evaluated",
            "detail": json.dumps(
                {
                    "collisions": record["counts"].get("collisions_with_common_service_date"),
                    "full_descriptor": record["counts"].get("full_descriptor_collisions"),
                }
            ),
        }
        for record in payload["transitions"]
    ]
    write_text(out / "historical-eval.junit.xml", render_junit("tripswap.historical.mbta", junit_cases))

    md_lines = [
        "# TripSwap historical schedule-transition report",
        "",
        f"Dataset: {payload['dataset']} — {summary['feeds_pinned']} pinned feeds, "
        f"{summary['transitions_evaluated']} transitions evaluated.",
        "",
        "Selection rule: " + payload["selection"]["rule"],
        "",
        "## Summary",
        "",
        markdown_table(
            ["Metric", "Value"],
            [
                ["Transitions evaluated", summary["transitions_evaluated"]],
                ["Transitions with >=1 collision (same trip_id, layout diff, common active date)", summary["transitions_with_collisions"]],
                ["Transitions with >=1 full-descriptor collision", summary["transitions_with_full_descriptor_collisions"]],
                ["Total common trip IDs across transitions", summary["total_common_trip_ids"]],
                ["Same-ID layout-retargeted trips (no date intersection required)", summary["total_layout_retargeted_same_id"]],
                ["Same-ID calendar-only changes", summary["total_calendar_only_same_id"]],
                ["Collisions with a common active service date", summary["total_collisions_with_common_service_date"]],
                ["Full-descriptor collisions (same route, direction and first time)", summary["total_full_descriptor_collisions"]],
                ["High-confidence analytic collisions", summary["total_high_confidence_analytic"]],
                ["Synthetic protobuf messages evaluated", summary["synthetic_messages_evaluated"]],
                ["Analytic-vs-evaluation mismatches", summary["full_descriptor_analytic_vs_eval_mismatches"]],
            ],
        ),
        "",
        "## Collision categories (trip/transition candidates; categories can overlap)",
        "",
        markdown_table(["Flag", "Count"], [[flag, count] for flag, count in summary["collision_categories"].items()]),
        "",
        "## Transitions",
        "",
        markdown_table(
            ["#", "Old feed", "New feed", "Common IDs", "Collisions", "Full descriptor", "Stops changed", "Times changed", "Synthetic silent"],
            [
                [
                    r["transition_index"], r["old_date"], r["new_date"], r["common_ids"],
                    r["collisions_with_common_service_date"], r["full_descriptor_collisions"], r["stops_changed"],
                    r["times_changed"], r["synthetic_silent_retarget"],
                ]
                for r in rows
            ],
        ),
        "",
        "## High-confidence examples",
        "",
    ]
    for example in payload["high_confidence_examples"]:
        detail = example["detail"]
        md_lines.extend(
            [
                f"### {example['old_date']} -> {example['new_date']} · trip `{example['trip_id']}`",
                "",
                f"- Service date: {example['service_date']} ({example['common_dates_count']} common active dates)",
                f"- Route: {detail['old_route_id']} -> {detail['new_route_id']}; direction {detail['old_direction_id']} -> {detail['new_direction_id']}",
                f"- First departure: {detail['old_first_departure']} -> {detail['new_first_departure']}; stops: {detail['old_n_stops']} -> {detail['new_n_stops']}",
                f"- Flags: {', '.join(detail['flags'])}",
                f"- Old archive: {example['old_archive_url']} (sha256 `{example['old_sha256']}`)",
                f"- New archive: {example['new_archive_url']} (sha256 `{example['new_sha256']}`)",
                "",
            ]
        )
    md_lines.extend(
        [
            "## Synthetic protobuf evaluation counts",
            "",
            markdown_table(
                ["Variant", "Status counts"],
                [
                    [variant, ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))]
                    for variant, counts in payload["synthetic_evaluation"]["status_counts_by_variant"].items()
                ],
            ),
            "",
            "## Caveats",
            "",
            *[f"- {caveat}" for caveat in payload["caveats"]],
            "",
        ]
    )
    write_text(out / "historical-summary.md", "\n".join(md_lines))

    transition_table_rows = [
        [
            r["transition_index"], r["old_date"], r["new_date"], r["common_ids"], r["collisions_with_common_service_date"],
            r["full_descriptor_collisions"], r["stops_changed"], r["times_changed"], r["synthetic_messages"],
            r["synthetic_silent_retarget"], r["synthetic_valid_old_only"], r["synthetic_equivalent"],
        ]
        for r in rows
    ]
    example_rows = [
        [
            example["old_date"], example["new_date"], example["trip_id"], example["service_date"],
            example["detail"]["old_route_id"], example["detail"]["old_n_stops"], example["detail"]["new_n_stops"],
            example["detail"]["old_first_departure"], example["detail"]["new_first_departure"],
            ", ".join(example["detail"]["flags"]),
            next((m["message_status"] for m in example.get("messages", []) if m["variant"] == "cancel_full_descriptor"), ""),
        ]
        for example in payload["high_confidence_examples"]
    ]
    html_text = render_html(
        "TripSwap historical schedule-transition report",
        "<p>Generated by <code>experiments/run_historical.py</code> from pinned MBTA GTFS archives. "
        "Synthetic GTFS-Realtime protobuf updates were generated from the old schedule and replayed against both schedules; "
        "they are not evidence that any such update was published or reached passengers.</p>",
        [
            {
                "heading": "Summary",
                "kpis": [
                    ("Transitions", summary["transitions_evaluated"]),
                    ("With collisions", summary["transitions_with_collisions"]),
                    ("Collisions w/ common date", summary["total_collisions_with_common_service_date"]),
                    ("Full-descriptor collisions", summary["total_full_descriptor_collisions"]),
                    ("Synthetic messages", summary["synthetic_messages_evaluated"]),
                ],
                "paragraphs": [
                    "Selection rule: " + payload["selection"]["rule"],
                ],
            },
            {
                "heading": "Transitions",
                "table": {
                    "columns": [
                        "#", "Old feed", "New feed", "Common IDs", "Collisions", "Full descriptor", "Stops changed",
                        "Times changed", "Synthetic msgs", "Synthetic silent", "Synthetic old-only", "Synthetic equivalent",
                    ],
                    "rows": transition_table_rows,
                },
            },
            {
                "heading": "High-confidence examples",
                "table": {
                    "columns": [
                        "Old feed", "New feed", "Trip ID", "Service date", "Route", "Old stops", "New stops",
                        "Old first dep", "New first dep", "Flags", "Full descriptor status",
                    ],
                    "rows": example_rows,
                },
            },
            {
                "heading": "Synthetic protobuf evaluation",
                "paragraphs": [payload["synthetic_evaluation"]["description"]],
                "table": {
                    "columns": ["Variant", "Status counts"],
                    "rows": [
                        [variant, ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))]
                        for variant, counts in payload["synthetic_evaluation"]["status_counts_by_variant"].items()
                    ],
                },
            },
        ],
    )
    write_text(out / "historical-results.html", html_text)
