"""TripSwap command-line interface."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

from . import __version__
from .corpus import load_corpus, materialize_fixture, run_corpus
from .errors import GtfsError, RtError, TripswapError
from .evaluate import STATUS_SILENT_RETARGET, FeedEvaluation, evaluate_feed
from .gtfs import (
    Schedule,
    _read_csv_member,
    file_sha256,
    load_gtfs_tables_from_zip,
    write_gtfs_zip,
)
from .historical import run_historical
from .matching import compare_schedules, describe_trip_change
from .minimize import minimize_repro
from .report import (
    markdown_table,
    render_html,
    render_junit,
    status_badge,
    write_csv,
    write_json,
    write_text,
)
from .rt import generate_trip_update
from .timeutil import format_gtfs_date, format_gtfs_time, parse_iso_date


def _schedule_info(schedule: Schedule) -> dict[str, Any]:
    return {
        "label": schedule.label,
        "sha256": schedule.digest,
        "variant_digest": schedule.variant_digest,
        "feed_version": schedule.feed_version(),
        "feed_start_date": schedule.feed_info.start_date,
        "feed_end_date": schedule.feed_info.end_date,
        "timezone": schedule.timezone,
    }


# ----------------------------------------------------------------------------- digest
def cmd_digest(args: argparse.Namespace) -> int:
    path = Path(args.feed)
    if not path.is_file():
        print(f"error: feed not found: {path}", file=sys.stderr)
        return 2
    digest = file_sha256(path)
    info: dict[str, Any] = {}
    try:
        with zipfile.ZipFile(path) as zf:
            rows = _read_csv_member(zf, "feed_info.txt")
            info = rows[0] if rows else {}
    except zipfile.BadZipFile:
        print(f"error: not a ZIP archive: {path}", file=sys.stderr)
        return 2
    payload = {
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": digest,
        "variant_digest": digest[:8],
        "feed_version": info.get("feed_version", ""),
        "feed_start_date": info.get("feed_start_date", ""),
        "feed_end_date": info.get("feed_end_date", ""),
        "feed_id": info.get("feed_id", ""),
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


# ----------------------------------------------------------------------------- diff
def cmd_diff(args: argparse.Namespace) -> int:
    with Schedule.from_zip(args.old, label=Path(args.old).name, workdir=args.workdir) as old:
        with Schedule.from_zip(args.new, label=Path(args.new).name, workdir=args.workdir) as new:
            diff = compare_schedules(old, new)
            changes: list[dict[str, Any]] = []
            if args.limit > 0:
                for trip_id in diff.same_date_collision_ids[: args.limit]:
                    detail = describe_trip_change(old, new, trip_id)
                    detail["trip_id"] = trip_id
                    detail["common_active_date_count"] = len(
                        old.trip_active_dates(trip_id) & new.trip_active_dates(trip_id)
                    )
                    changes.append(detail)
            payload = diff.to_dict(limit=args.limit if args.limit >= 0 else None)
            payload["same_date_collision_details"] = changes
            if args.json:
                write_json(args.json, payload)
    if args.json:
        print(
            f"old={diff.old_label} new={diff.new_label} common={diff.counts['common_ids']} "
            f"retargeted={diff.counts['same_id_retargeted']} (layout={diff.counts['same_id_layout_retargeted']}, "
            f"same-date-collisions={diff.counts['same_id_layout_retargeted_with_common_service_date']}) "
            f"swapped_pairs={diff.counts['swapped_id_pairs']} "
            f"ambiguous_old={diff.counts['ambiguous_old_matches']}"
        )
    else:
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


# ----------------------------------------------------------------------------- replay / evaluate
def _collect_rt_files(path: Path) -> list[Path]:
    if path.is_dir():
        files = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in {".pb", ".pbf", ".bin", ""})
        return files
    return [path] if path.is_file() else []


def _write_replay_reports(
    evaluations: list[tuple[str, FeedEvaluation]],
    old: Schedule,
    new: Schedule,
    explicit_date: dt.date | None,
    *,
    json_path: str | None,
    html_path: str | None,
    junit_path: str | None,
    csv_path: str | None,
    md_path: str | None,
) -> dict[str, Any]:
    message_status_counts: dict[str, int] = {}
    entity_status_counts: dict[str, int] = {}
    for _, evaluation in evaluations:
        message_status_counts[evaluation.message_status] = message_status_counts.get(evaluation.message_status, 0) + 1
        for entity in evaluation.entities:
            entity_status_counts[entity.status] = entity_status_counts.get(entity.status, 0) + 1
    silent_messages = sum(1 for _, ev in evaluations if ev.message_status == STATUS_SILENT_RETARGET)
    decode_errors = sum(1 for _, ev in evaluations if ev.message_status == "DECODE_ERROR")
    payload = {
        "schema_version": 1,
        "old_schedule": _schedule_info(old),
        "new_schedule": _schedule_info(new),
        "explicit_service_date": explicit_date.isoformat() if explicit_date else None,
        "summary": {
            "messages": len(evaluations),
            "silent_retarget_messages": silent_messages,
            "decode_errors": decode_errors,
            "message_status_counts": dict(sorted(message_status_counts.items())),
            "entity_status_counts": dict(sorted(entity_status_counts.items())),
        },
        "messages": [{**evaluation.to_dict(), "source": source} for source, evaluation in evaluations],
    }
    if json_path:
        write_json(json_path, payload)

    rows: list[dict[str, Any]] = []
    for source, evaluation in evaluations:
        for entity in evaluation.entities:
            rows.append(
                {
                    "source": source,
                    "message_sha256": evaluation.message_sha256,
                    "message_status": evaluation.message_status,
                    "entity_id": entity.entity_id,
                    "entity_type": entity.entity_type,
                    "status": entity.status,
                    "trip_ids": ";".join(entity.trip_ids),
                    "schedule_relationship": entity.schedule_relationship,
                    "service_date": entity.service_date.isoformat() if entity.service_date else "",
                    "valid_old": str(entity.valid_old).lower(),
                    "valid_new": str(entity.valid_new).lower(),
                    "ambiguous_match": str(entity.ambiguous_match).lower(),
                    "calendar_mismatch": str(entity.calendar_mismatch).lower(),
                    "change_flags": ";".join(entity.change_flags),
                    "feed_version_relation": evaluation.feed_version_relation,
                    "summary": entity.summary,
                    "detail": entity.detail,
                }
            )
        if not evaluation.entities:
            rows.append(
                {
                    "source": source,
                    "message_sha256": evaluation.message_sha256,
                    "message_status": evaluation.message_status,
                    "entity_id": "",
                    "entity_type": "",
                    "status": evaluation.message_status,
                    "trip_ids": "",
                    "schedule_relationship": "",
                    "service_date": evaluation.explicit_service_date.isoformat()
                    if evaluation.explicit_service_date
                    else "",
                    "valid_old": "",
                    "valid_new": "",
                    "ambiguous_match": "",
                    "calendar_mismatch": "",
                    "change_flags": "",
                    "feed_version_relation": evaluation.feed_version_relation,
                    "summary": evaluation.parse_error or "no entities",
                    "detail": "",
                }
            )
    if csv_path:
        write_csv(
            csv_path,
            [
                "source", "message_sha256", "message_status", "entity_id", "entity_type", "status", "trip_ids",
                "schedule_relationship", "service_date", "valid_old", "valid_new", "ambiguous_match",
                "calendar_mismatch", "change_flags", "feed_version_relation", "summary", "detail",
            ],
            rows,
        )
    if junit_path:
        cases = []
        for source, evaluation in evaluations:
            passed = evaluation.message_status not in {STATUS_SILENT_RETARGET, "DECODE_ERROR"}
            cases.append(
                {
                    "name": source,
                    "classname": "tripswap.replay",
                    "passed": passed,
                    "message": f"{evaluation.message_status}: {evaluation.parse_error or ''}".strip(": "),
                    "detail": json.dumps(evaluation.to_dict(), indent=2),
                }
            )
        write_text(junit_path, render_junit("tripswap.replay", cases))
    if md_path:
        md = [
            "# TripSwap replay report",
            "",
            f"- Old schedule: `{old.label}` ({old.feed_version() or 'no feed_version'})",
            f"- New schedule: `{new.label}` ({new.feed_version() or 'no feed_version'})",
            f"- Explicit service date: {explicit_date.isoformat() if explicit_date else 'none'}",
            f"- Messages: {len(evaluations)}; silent retarget: {silent_messages}; decode errors: {decode_errors}",
            "",
            markdown_table(
                ["Source", "Message status", "Entity", "Entity status", "Trip IDs", "Valid old", "Valid new", "Ambiguous", "Summary"],
                [
                    [
                        row["source"], row["message_status"], row["entity_id"], row["status"], row["trip_ids"],
                        row["valid_old"], row["valid_new"], row["ambiguous_match"], row["summary"],
                    ]
                    for row in rows
                ],
            ),
            "",
        ]
        write_text(md_path, "\n".join(md))
    if html_path:
        entity_rows = [
            [
                row["source"], status_badge(row["message_status"]), row["entity_id"], row["entity_type"],
                status_badge(row["status"]), row["trip_ids"], row["schedule_relationship"], row["service_date"],
                row["valid_old"], row["valid_new"], row["ambiguous_match"], row["calendar_mismatch"],
                row["feed_version_relation"], row["summary"],
            ]
            for row in rows
        ]
        html_text = render_html(
            "TripSwap replay report",
            f"<p>Old schedule <code>{html.escape(old.label)}</code> vs new schedule <code>{html.escape(new.label)}</code>; "
            f"explicit service date: {html.escape(explicit_date.isoformat() if explicit_date else 'none')}.</p>",
            [
                {
                    "heading": "Summary",
                    "kpis": [
                        ("Messages", len(evaluations)),
                        ("Silent retarget", silent_messages),
                        ("Decode errors", decode_errors),
                        ("Entities", sum(len(ev.entities) for _, ev in evaluations)),
                    ],
                },
                {
                    "heading": "Entities",
                    "table": {
                        "columns": [
                            "Source", "Message status", "Entity ID", "Type", "Entity status", "Trip IDs", "Relationship",
                            "Service date", "Valid old", "Valid new", "Ambiguous", "Calendar mismatch",
                            "Feed version", "Summary",
                        ],
                        "rows": entity_rows,
                    },
                },
            ],
        )
        write_text(html_path, html_text)
    return payload


def cmd_replay(args: argparse.Namespace) -> int:
    rt_path = Path(args.rt)
    files = _collect_rt_files(rt_path)
    if not files:
        print(f"error: no realtime protobuf files found at {rt_path}", file=sys.stderr)
        return 2
    explicit_date = parse_iso_date(args.service_date) if args.service_date else None
    evaluations: list[tuple[str, FeedEvaluation]] = []
    with Schedule.from_zip(args.old, label=Path(args.old).name, workdir=args.workdir) as old:
        with Schedule.from_zip(args.new, label=Path(args.new).name, workdir=args.workdir) as new:
            diff = compare_schedules(old, new)
            for file in files:
                raw = file.read_bytes()
                evaluation = evaluate_feed(
                    raw,
                    old,
                    new,
                    service_date=explicit_date,
                    diff=diff,
                    source_name=str(file),
                )
                evaluations.append((file.name, evaluation))
            payload = _write_replay_reports(
                evaluations,
                old,
                new,
                explicit_date,
                json_path=args.json,
                html_path=args.html,
                junit_path=args.junit,
                csv_path=args.csv,
                md_path=args.md,
            )
    for source, evaluation in evaluations:
        statuses = ",".join(e.status for e in evaluation.entities) or evaluation.message_status
        print(f"{source}: {evaluation.message_status} [{statuses}]")
        for entity in evaluation.entities:
            print(f"  - {entity.entity_id}: {entity.status} | {entity.summary}")
            for side_name, side in (("old", entity.old), ("new", entity.new)):
                if side is not None and not side.valid:
                    print(f"    {side_name} invalid: {'; '.join(side.messages)}")
    failed = payload["summary"]["silent_retarget_messages"] > 0 or payload["summary"]["decode_errors"] > 0
    if failed and not args.no_fail:
        return 2
    return 0


# ----------------------------------------------------------------------------- generate-rt
def _parse_timestamp(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    text = value.strip()
    if text.isdigit():
        return int(text)
    parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return int(parsed.timestamp())


def cmd_generate_rt(args: argparse.Namespace) -> int:
    with Schedule.from_zip(args.feed, label=Path(args.feed).name, workdir=args.workdir) as schedule:
        trip = schedule.trips.get(args.trip_id)
        if trip is None:
            print(f"error: trip_id {args.trip_id!r} not found in {args.feed}", file=sys.stderr)
            return 2
        sig = schedule.signature(args.trip_id)
        route_id = args.route_id
        direction_id: int | None = None
        if args.direction_id is not None and args.direction_id != "":
            direction_id = int(args.direction_id)
        start_time = args.start_time
        if args.full_descriptor:
            if route_id is None:
                route_id = trip.route_id
            if direction_id is None and trip.direction_id.isdigit():
                direction_id = int(trip.direction_id)
            if start_time is None:
                if sig.frequencies:
                    start_time = format_gtfs_time(sig.frequencies[0].start_time)
                else:
                    first = sig.first_stop_arrival()
                    if first >= 0:
                        start_time = format_gtfs_time(first)
        feed_version = args.feed_version
        if feed_version == "auto":
            feed_version = schedule.feed_version() or None
        elif feed_version == "none":
            feed_version = None
        start_date = format_gtfs_date(parse_iso_date(args.start_date)) if args.start_date else None
        message = generate_trip_update(
            args.kind,
            args.trip_id,
            route_id=route_id,
            direction_id=direction_id,
            start_date=start_date,
            start_time=start_time,
            stop_sequence=args.stop_sequence,
            stop_id=args.stop_id,
            delay=args.delay,
            feed_version=feed_version,
            timestamp=_parse_timestamp(args.timestamp),
            entity_id=args.entity_id,
        )
        raw = message.SerializeToString()
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
    print(
        json.dumps(
            {
                "out": str(out),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size_bytes": len(raw),
                "kind": args.kind,
                "trip_id": args.trip_id,
                "feed_version": feed_version,
                "route_id": route_id,
                "direction_id": direction_id,
                "start_date": start_date,
                "start_time": start_time,
                "stop_sequence": args.stop_sequence,
                "stop_id": args.stop_id,
                "delay": args.delay if args.kind == "delay" else None,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


# ----------------------------------------------------------------------------- minimize
def cmd_minimize(args: argparse.Namespace) -> int:
    old_tables, _ = load_gtfs_tables_from_zip(args.old)
    new_tables, _ = load_gtfs_tables_from_zip(args.new)
    message_bytes = Path(args.rt).read_bytes()
    result = minimize_repro(
        old_tables,
        new_tables,
        message_bytes,
        service_date=args.service_date,
        target_status=args.target_status,
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_gtfs_zip(result.old_tables, out_dir / "old.zip")
    write_gtfs_zip(result.new_tables, out_dir / "new.zip")
    (out_dir / "rt.pb").write_bytes(result.message_bytes)
    summary = result.summary_dict()
    write_json(out_dir / "repro.json", summary)
    if args.json:
        write_json(args.json, summary)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


# ----------------------------------------------------------------------------- fixtures
def cmd_materialize_fixture(args: argparse.Namespace) -> int:
    corpus = {fixture.id: fixture for fixture in load_corpus(args.corpus)}
    for fixture_id in args.fixture_id:
        if fixture_id not in corpus:
            print(f"error: unknown fixture {fixture_id!r}", file=sys.stderr)
            return 2
        paths = materialize_fixture(corpus[fixture_id], Path(args.out_dir) / fixture_id)
        print(json.dumps({"fixture": fixture_id, **paths}, sort_keys=True))
    return 0


def cmd_corpus(args: argparse.Namespace) -> int:
    result = run_corpus(args.corpus, args.out_dir)
    summary = result["summary"]
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["failed"] == 0 else 1


# ----------------------------------------------------------------------------- historical
def cmd_historical(args: argparse.Namespace) -> int:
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


# ----------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tripswap", description=__doc__)
    parser.add_argument("--version", action="version", version=f"tripswap {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("digest", help="print feed_version, sha256 and 8-hex variant digest for a GTFS ZIP")
    p.add_argument("--feed", required=True)
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("diff", help="semantic trip diff and matching between two static GTFS ZIPs")
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    p.add_argument("--json", help="write JSON output to this path instead of stdout")
    p.add_argument("--limit", type=int, default=20, help="maximum retargeted trip details (default 20; -1 = all)")
    p.add_argument("--workdir", help="directory for temporary SQLite indexes")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("replay", aliases=["evaluate"], help="replay GTFS-Realtime protobuf message(s) against both schedules")
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    p.add_argument("--rt", required=True, help="protobuf file or directory of .pb files")
    p.add_argument("--service-date", help="fallback service date (YYYY-MM-DD) when the message has no start_date/timestamp")
    p.add_argument("--json")
    p.add_argument("--html")
    p.add_argument("--junit")
    p.add_argument("--csv")
    p.add_argument("--md")
    p.add_argument("--no-fail", action="store_true", help="exit 0 even when SILENT_RETARGET or decode errors are found")
    p.add_argument("--workdir")
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("generate-rt", help="generate a synthetic GTFS-Realtime protobuf update from a static trip")
    p.add_argument("--feed", required=True)
    p.add_argument("--trip-id", required=True)
    p.add_argument("--kind", choices=["cancel", "delay", "skip"], required=True)
    p.add_argument("--stop-sequence", type=int)
    p.add_argument("--stop-id")
    p.add_argument("--delay", type=int, default=300)
    p.add_argument("--route-id")
    p.add_argument("--direction-id")
    p.add_argument("--start-date", help="service date YYYY-MM-DD (written as YYYYMMDD into TripDescriptor)")
    p.add_argument("--start-time", help="HH:MM:SS written to TripDescriptor.start_time")
    p.add_argument("--feed-version", default="auto", help="'auto' (static feed_version), 'none', or a literal string")
    p.add_argument("--timestamp", help="header timestamp (POSIX seconds or ISO-8601)")
    p.add_argument("--full-descriptor", action="store_true", help="populate route_id, direction_id and start_time from the static trip")
    p.add_argument("--entity-id", default="tripswap-1")
    p.add_argument("--out", required=True)
    p.add_argument("--workdir")
    p.set_defaults(func=cmd_generate_rt)

    p = sub.add_parser("minimize", help="minimize a schedule pair while preserving the realtime evaluation verdict")
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    p.add_argument("--rt", required=True)
    p.add_argument("--service-date")
    p.add_argument("--target-status", help="expected status of the input message (default: observed status)")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--json", help="also write the summary JSON to this path")
    p.add_argument("--workdir")
    p.set_defaults(func=cmd_minimize)

    p = sub.add_parser("materialize-fixture", help="write old.zip, new.zip and rt.pb from fixture JSON")
    p.add_argument("fixture_id", nargs="+")
    p.add_argument("--corpus", default="fixtures/corpus")
    p.add_argument("--out-dir", required=True)
    p.set_defaults(func=cmd_materialize_fixture)

    p = sub.add_parser("corpus", help="evaluate the fixture corpus and write JSON/HTML/JUnit/CSV/Markdown reports")
    p.add_argument("--corpus", default="fixtures/corpus")
    p.add_argument("--out-dir", default="reports")
    p.set_defaults(func=cmd_corpus)

    p = sub.add_parser("historical", help="run pinned historical schedule-transition evaluation")
    p.add_argument("--manifest", default="experiments/mbta_sample.json")
    p.add_argument("--cache-dir", default=".runtime/feeds")
    p.add_argument("--reports-dir", default="reports")
    p.add_argument("--workdir", default=".runtime/sqlite_tmp")
    p.add_argument("--synthetic-limit", type=int, default=5)
    p.add_argument("--examples", type=int, default=5)
    p.add_argument("--offline", action="store_true", help="never download; use only verified cached archives")
    p.add_argument("--max-transitions", type=int)
    p.set_defaults(func=cmd_historical)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except (TripswapError, GtfsError, RtError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
