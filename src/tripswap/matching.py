"""Cross-schedule trip matching by semantic signatures, with explicit ambiguity."""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from .gtfs import Schedule, TripSignature, combine_semantic_fingerprint
from .timeutil import format_gtfs_time

MATCH_TYPES = ("exact", "layout", "none")


@dataclass(frozen=True)
class TripMatch:
    old_trip_id: str
    new_trip_ids: tuple[str, ...]
    match_type: str
    ambiguous: bool
    same_id_in_new: bool
    same_id_semantic_equal: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_trip_id": self.old_trip_id,
            "new_trip_ids": list(self.new_trip_ids),
            "match_type": self.match_type,
            "ambiguous": self.ambiguous,
            "same_id_in_new": self.same_id_in_new,
            "same_id_semantic_equal": self.same_id_semantic_equal,
        }


@dataclass
class ScheduleDiff:
    old_label: str
    new_label: str
    old_feed_version: str
    new_feed_version: str
    old_digest: str
    new_digest: str
    old_variant_digest: str
    new_variant_digest: str
    counts: dict[str, int] = field(default_factory=dict)
    retargeted_ids: list[str] = field(default_factory=list)
    layout_retargeted_ids: list[str] = field(default_factory=list)
    calendar_only_ids: list[str] = field(default_factory=list)
    same_date_collision_ids: list[str] = field(default_factory=list)
    swapped_pairs: list[tuple[str, str]] = field(default_factory=list)
    ambiguous_old_ids: list[str] = field(default_factory=list)
    ambiguous_new_ids: list[str] = field(default_factory=list)
    duplicate_semantic_old_ids: list[str] = field(default_factory=list)
    duplicate_semantic_new_ids: list[str] = field(default_factory=list)
    only_old: list[str] = field(default_factory=list)
    only_new: list[str] = field(default_factory=list)
    matches: dict[str, TripMatch] = field(default_factory=dict)

    def to_dict(self, *, include_matches: bool = False, limit: int | None = None) -> dict[str, Any]:
        def capped(values: list[Any]) -> list[Any]:
            if limit is None:
                return list(values)
            return list(values[:limit])

        data: dict[str, Any] = {
            "old": {
                "label": self.old_label,
                "sha256": self.old_digest,
                "variant_digest": self.old_variant_digest,
                "feed_version": self.old_feed_version,
            },
            "new": {
                "label": self.new_label,
                "sha256": self.new_digest,
                "variant_digest": self.new_variant_digest,
                "feed_version": self.new_feed_version,
            },
            "feed_version_same": bool(self.old_feed_version and self.old_feed_version == self.new_feed_version),
            "counts": dict(self.counts),
            "retargeted_ids": capped(self.retargeted_ids),
            "layout_retargeted_ids": capped(self.layout_retargeted_ids),
            "calendar_only_ids": capped(self.calendar_only_ids),
            "same_date_collision_ids": capped(self.same_date_collision_ids),
            "swapped_pairs": [list(pair) for pair in capped(self.swapped_pairs)],
            "ambiguous_old_ids": capped(self.ambiguous_old_ids),
            "ambiguous_new_ids": capped(self.ambiguous_new_ids),
            "duplicate_semantic_old_ids": capped(self.duplicate_semantic_old_ids),
            "duplicate_semantic_new_ids": capped(self.duplicate_semantic_new_ids),
            "only_old": capped(self.only_old),
            "only_new": capped(self.only_new),
        }
        if include_matches:
            data["matches"] = [self.matches[tid].to_dict() for tid in sorted(self.matches)]
        return data


def compare_schedules(old: Schedule, new: Schedule, *, include_matches: bool = False) -> ScheduleDiff:
    """Compare trips across two schedules using semantic fingerprints and mark ambiguous matches."""
    old_sum = old.summaries()
    new_sum = new.summaries()

    calendar_fp_old: dict[str, str] = {}
    old_fp: dict[str, str] = {}
    for trip_id, summary in old_sum.items():
        svc = summary.service_id
        if svc not in calendar_fp_old:
            calendar_fp_old[svc] = old.calendar_fingerprint(svc)
        old_fp[trip_id] = combine_semantic_fingerprint(summary.layout_hash, calendar_fp_old[svc])

    calendar_fp_new: dict[str, str] = {}
    new_fp: dict[str, str] = {}
    for trip_id, summary in new_sum.items():
        svc = summary.service_id
        if svc not in calendar_fp_new:
            calendar_fp_new[svc] = new.calendar_fingerprint(svc)
        new_fp[trip_id] = combine_semantic_fingerprint(summary.layout_hash, calendar_fp_new[svc])

    index_new_fp: dict[str, list[str]] = {}
    index_new_layout: dict[str, list[str]] = {}
    for trip_id in sorted(new_sum):
        summary = new_sum[trip_id]
        index_new_fp.setdefault(new_fp[trip_id], []).append(trip_id)
        index_new_layout.setdefault(summary.layout_hash, []).append(trip_id)

    old_ids = set(old_sum)
    new_ids = set(new_sum)
    only_old = sorted(old_ids - new_ids)
    only_new = sorted(new_ids - old_ids)
    common = sorted(old_ids & new_ids)

    matches: dict[str, TripMatch] = {}
    retargeted_ids: list[str] = []
    layout_retargeted_ids: list[str] = []
    calendar_only_ids: list[str] = []
    same_date_collision_ids: list[str] = []
    ambiguous_old_ids: list[str] = []
    renamed_exact = 0
    same_id_unchanged = 0
    exact_moved = 0
    unmatched_old = 0
    only_layout_match = 0

    for trip_id in sorted(old_ids):
        exact = index_new_fp.get(old_fp[trip_id])
        layout = index_new_layout.get(old_sum[trip_id].layout_hash)
        if exact:
            match_type = "exact"
            candidates = tuple(exact)
        elif layout:
            match_type = "layout"
            candidates = tuple(layout)
        else:
            match_type = "none"
            candidates = ()
        ambiguous = len(candidates) > 1
        same_id = trip_id in new_sum
        semantic_equal = (old_fp[trip_id] == new_fp[trip_id]) if same_id else None
        match = TripMatch(
            old_trip_id=trip_id,
            new_trip_ids=candidates,
            match_type=match_type,
            ambiguous=ambiguous,
            same_id_in_new=same_id,
            same_id_semantic_equal=semantic_equal,
        )
        if include_matches:
            matches[trip_id] = match

        if ambiguous:
            ambiguous_old_ids.append(trip_id)
        if match_type == "exact":
            if not same_id and candidates:
                renamed_exact += 1
            elif same_id and candidates != (trip_id,):
                exact_moved += 1
        elif match_type == "layout":
            only_layout_match += 1
        else:
            if not same_id:
                unmatched_old += 1

        if same_id:
            if semantic_equal:
                same_id_unchanged += 1
            else:
                retargeted_ids.append(trip_id)
                if old_sum[trip_id].layout_hash == new_sum[trip_id].layout_hash:
                    calendar_only_ids.append(trip_id)
                else:
                    layout_retargeted_ids.append(trip_id)
                    if old.trip_active_dates(trip_id) & new.trip_active_dates(trip_id):
                        same_date_collision_ids.append(trip_id)

    # Ambiguous *definitions*: new/old trips that share a semantic fingerprint with another trip in the same feed.
    new_fp_groups: dict[str, list[str]] = {}
    for trip_id in new_sum:
        new_fp_groups.setdefault(new_fp[trip_id], []).append(trip_id)
    ambiguous_new_ids = sorted(tid for group in new_fp_groups.values() if len(group) > 1 for tid in group)
    old_fp_groups: dict[str, list[str]] = {}
    for trip_id in old_sum:
        old_fp_groups.setdefault(old_fp[trip_id], []).append(trip_id)
    duplicate_semantic_old_ids = sorted(
        tid for group in old_fp_groups.values() if len(group) > 1 for tid in group
    )
    ambiguous_model_ids = set(duplicate_semantic_old_ids)

    # Detect swapped IDs: old t1 == new t2 and old t2 == new t1, with t1 != t2 and the journeys changed.
    swapped_pairs: list[tuple[str, str]] = []
    for t1 in common:
        if old_fp[t1] == new_fp[t1]:
            continue
        candidates = index_new_fp.get(old_fp[t1], [])
        if len(candidates) != 1:
            continue
        t2 = candidates[0]
        if t2 == t1 or t2 not in old_ids:
            continue
        back = index_new_fp.get(old_fp[t2], [])
        if back == [t1] and t1 < t2:
            swapped_pairs.append((t1, t2))

    counts = {
        "old_trips": len(old_sum),
        "new_trips": len(new_sum),
        "common_ids": len(common),
        "only_old_ids": len(only_old),
        "only_new_ids": len(only_new),
        "same_id_unchanged": same_id_unchanged,
        "same_id_retargeted": len(retargeted_ids),
        "same_id_layout_retargeted": len(layout_retargeted_ids),
        "same_id_calendar_only": len(calendar_only_ids),
        "same_id_layout_retargeted_with_common_service_date": len(same_date_collision_ids),
        "renamed_exact_matches": renamed_exact,
        "exact_journey_moved_to_other_id": exact_moved,
        "only_layout_matches": only_layout_match,
        "unmatched_old_ids": unmatched_old,
        "ambiguous_old_matches": len(ambiguous_old_ids),
        "ambiguous_old_trip_definitions": len(ambiguous_model_ids),
        "ambiguous_new_trip_definitions": len(ambiguous_new_ids),
        "swapped_id_pairs": len(swapped_pairs),
    }
    return ScheduleDiff(
        old_label=old.label,
        new_label=new.label,
        old_feed_version=old.feed_version(),
        new_feed_version=new.feed_version(),
        old_digest=old.digest,
        new_digest=new.digest,
        old_variant_digest=old.variant_digest,
        new_variant_digest=new.variant_digest,
        counts=counts,
        retargeted_ids=retargeted_ids,
        layout_retargeted_ids=layout_retargeted_ids,
        calendar_only_ids=calendar_only_ids,
        same_date_collision_ids=same_date_collision_ids,
        swapped_pairs=swapped_pairs,
        ambiguous_old_ids=ambiguous_old_ids,
        ambiguous_new_ids=ambiguous_new_ids,
        duplicate_semantic_old_ids=duplicate_semantic_old_ids,
        duplicate_semantic_new_ids=ambiguous_new_ids,
        only_old=only_old,
        only_new=only_new,
        matches=matches,
    )


def _stop_time_rows(sig: TripSignature) -> list[tuple[int, str, int, int]]:
    return [(st.stop_sequence, st.stop_id, st.arrival, st.departure) for st in sig.stop_times]


def _fmt_time(seconds: int) -> str:
    return format_gtfs_time(seconds) if seconds >= 0 else ""


def time_delta(a: int, b: int) -> int | None:
    if a < 0 or b < 0:
        return None
    return b - a


def describe_trip_change(old: Schedule, new: Schedule, old_trip_id: str, new_trip_id: str | None = None) -> dict[str, Any]:
    """Explain how a journey differs between two schedules (optionally under different trip_ids)."""
    new_trip_id = new_trip_id or old_trip_id
    old_sig = old.signature(old_trip_id)
    new_sig = new.signature(new_trip_id)

    old_rows = _stop_time_rows(old_sig)
    new_rows = _stop_time_rows(new_sig)
    old_ids = [row[1] for row in old_rows]
    new_ids = [row[1] for row in new_rows]
    old_seqs = [row[0] for row in old_rows]
    new_seqs = [row[0] for row in new_rows]

    flags: list[str] = []
    if old_sig.route_id != new_sig.route_id:
        flags.append("route_changed")
    if old_sig.direction_id != new_sig.direction_id:
        flags.append("direction_changed")
    if old_sig.active_dates != new_sig.active_dates:
        flags.append("active_dates_changed")
    if old_sig.frequencies != new_sig.frequencies:
        flags.append("frequencies_changed")

    removed_stops: list[dict[str, Any]] = []
    added_stops: list[dict[str, Any]] = []
    reordered = False
    times_changed = False
    matched_time_diffs: list[dict[str, Any]] = []

    matcher = difflib.SequenceMatcher(a=old_ids, b=new_ids, autojunk=False)
    if old_ids != new_ids:
        flags.append("stop_ids_changed")
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(i2 - i1):
                    oi = i1 + offset
                    nj = j1 + offset
                    if old_rows[oi][2:] != new_rows[nj][2:]:
                        diff = {
                            "stop_id": old_ids[oi],
                            "old_stop_sequence": old_rows[oi][0],
                            "new_stop_sequence": new_rows[nj][0],
                            "old_arrival": _fmt_time(old_rows[oi][2]),
                            "new_arrival": _fmt_time(new_rows[nj][2]),
                            "old_departure": _fmt_time(old_rows[oi][3]),
                            "new_departure": _fmt_time(new_rows[nj][3]),
                            "arrival_delta": time_delta(old_rows[oi][2], new_rows[nj][2]),
                            "departure_delta": time_delta(old_rows[oi][3], new_rows[nj][3]),
                        }
                        matched_time_diffs.append(diff)
            elif tag in {"delete", "replace"}:
                for oi in range(i1, i2):
                    removed_stops.append(
                        {
                            "stop_id": old_ids[oi],
                            "stop_name": old.stop_name(old_ids[oi]),
                            "stop_sequence": old_rows[oi][0],
                            "index": oi,
                            "arrival": _fmt_time(old_rows[oi][2]),
                            "departure": _fmt_time(old_rows[oi][3]),
                        }
                    )
            if tag in {"insert", "replace"}:
                for nj in range(j1, j2):
                    added_stops.append(
                        {
                            "stop_id": new_ids[nj],
                            "stop_name": new.stop_name(new_ids[nj]),
                            "stop_sequence": new_rows[nj][0],
                            "index": nj,
                            "arrival": _fmt_time(new_rows[nj][2]),
                            "departure": _fmt_time(new_rows[nj][3]),
                        }
                    )
        # Detect pure reordering (same multiset of stop_ids, different order).
        if sorted(old_ids) == sorted(new_ids) and old_ids != new_ids:
            reordered = True
            flags.append("stop_reordered")
        if removed_stops:
            flags.append("stop_removed")
        if added_stops:
            flags.append("stop_added")
    elif old_seqs != new_seqs:
        flags.append("stop_sequence_renumbered")

    if matched_time_diffs:
        times_changed = True
    if old_ids == new_ids and [r[2:] for r in old_rows] != [r[2:] for r in new_rows]:
        times_changed = True
        if not matched_time_diffs:
            for oi, (old_row, new_row) in enumerate(zip(old_rows, new_rows, strict=True)):
                if old_row[2:] != new_row[2:]:
                    matched_time_diffs.append(
                        {
                            "stop_id": old_ids[oi],
                            "old_stop_sequence": old_row[0],
                            "new_stop_sequence": new_row[0],
                            "old_arrival": _fmt_time(old_row[2]),
                            "new_arrival": _fmt_time(new_row[2]),
                            "old_departure": _fmt_time(old_row[3]),
                            "new_departure": _fmt_time(new_row[3]),
                            "arrival_delta": time_delta(old_row[2], new_row[2]),
                            "departure_delta": time_delta(old_row[3], new_row[3]),
                        }
                    )
    if times_changed:
        flags.append("times_changed")

    added_dates = sorted(set(new_sig.active_dates) - set(old_sig.active_dates))
    removed_dates = sorted(set(old_sig.active_dates) - set(new_sig.active_dates))

    first_old = old_rows[0] if old_rows else None
    first_new = new_rows[0] if new_rows else None
    return {
        "old_trip_id": old_trip_id,
        "new_trip_id": new_trip_id,
        "old_route_id": old_sig.route_id,
        "new_route_id": new_sig.route_id,
        "old_direction_id": old_sig.direction_id,
        "new_direction_id": new_sig.direction_id,
        "old_n_stops": len(old_rows),
        "new_n_stops": len(new_rows),
        "old_first_stop_id": first_old[1] if first_old else "",
        "new_first_stop_id": first_new[1] if first_new else "",
        "old_first_stop_name": old.stop_name(first_old[1]) if first_old else "",
        "new_first_stop_name": new.stop_name(first_new[1]) if first_new else "",
        "old_first_departure": _fmt_time(first_old[3]) if first_old else "",
        "new_first_departure": _fmt_time(first_new[3]) if first_new else "",
        "first_departure_delta": time_delta(first_old[3], first_new[3]) if first_old and first_new else None,
        "old_last_departure": _fmt_time(old_rows[-1][3]) if old_rows else "",
        "new_last_departure": _fmt_time(new_rows[-1][3]) if new_rows else "",
        "old_stop_ids": old_ids,
        "new_stop_ids": new_ids,
        "old_stop_sequences": old_seqs,
        "new_stop_sequences": new_seqs,
        "removed_stops": removed_stops,
        "added_stops": added_stops,
        "stop_reordered": reordered,
        "times_changed": times_changed,
        "time_differences": matched_time_diffs[:20],
        "time_difference_count": len(matched_time_diffs),
        "active_dates_added_count": len(added_dates),
        "active_dates_removed_count": len(removed_dates),
        "active_dates_added_sample": [d.isoformat() for d in added_dates[:5]],
        "active_dates_removed_sample": [d.isoformat() for d in removed_dates[:5]],
        "frequencies_changed": old_sig.frequencies != new_sig.frequencies,
        "old_frequencies": [f.to_dict() for f in old_sig.frequencies],
        "new_frequencies": [f.to_dict() for f in new_sig.frequencies],
        "flags": flags,
    }
