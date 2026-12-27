"""Fixture corpus loading, materialization, evaluation, and report generation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .evaluate import FeedEvaluation, evaluate_feed
from .gtfs import GtfsTables, Schedule, gtfs_zip_bytes
from .report import (
    markdown_table,
    render_html,
    render_junit,
    status_badge,
    write_csv,
    write_json,
    write_text,
)
from .rt import build_feed_message
from .timeutil import parse_iso_date


@dataclass
class Fixture:
    id: str
    category: str
    description: str
    service_date: str | None
    old: GtfsTables
    new: GtfsTables
    rt: dict[str, Any]
    expected: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)


def load_fixture(path: str | Path) -> Fixture:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Fixture(
        id=str(data["id"]),
        category=str(data.get("category", "uncategorized")),
        description=str(data.get("description", "")),
        service_date=data.get("service_date"),
        old=GtfsTables.from_dict(data.get("old", {})),
        new=GtfsTables.from_dict(data.get("new", {})),
        rt=dict(data.get("rt", {})),
        expected=dict(data.get("expected", {})),
        raw=data,
    )


def load_corpus(corpus_dir: str | Path) -> list[Fixture]:
    fixtures: list[Fixture] = []
    for path in sorted(Path(corpus_dir).glob("*.json")):
        if path.name == "manifest.json":
            continue
        fixtures.append(load_fixture(path))
    fixtures.sort(key=lambda f: f.id)
    return fixtures


def fixture_paths(fixture: Fixture) -> tuple[bytes, str, bytes, str, bytes]:
    old_zip = gtfs_zip_bytes(fixture.old)
    new_zip = gtfs_zip_bytes(fixture.new)
    rt_bytes = build_feed_message(fixture.rt).SerializeToString()
    return (
        old_zip,
        hashlib.sha256(old_zip).hexdigest(),
        new_zip,
        hashlib.sha256(new_zip).hexdigest(),
        rt_bytes,
    )


def materialize_fixture(fixture: Fixture, out_dir: str | Path) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    old_zip, old_sha, new_zip, new_sha, rt_bytes = fixture_paths(fixture)
    old_path = out / "old.zip"
    new_path = out / "new.zip"
    rt_path = out / "rt.pb"
    old_path.write_bytes(old_zip)
    new_path.write_bytes(new_zip)
    rt_path.write_bytes(rt_bytes)
    return {
        "old_zip": str(old_path),
        "new_zip": str(new_path),
        "rt_pb": str(rt_path),
        "old_sha256": old_sha,
        "new_sha256": new_sha,
        "rt_sha256": hashlib.sha256(rt_bytes).hexdigest(),
    }


def _check_expected(fixture: Fixture, evaluation: FeedEvaluation) -> list[str]:
    failures: list[str] = []
    expected = fixture.expected
    observed_statuses = [entity.status for entity in evaluation.entities]
    if "message_status" in expected and expected["message_status"] != evaluation.message_status:
        failures.append(f"message_status expected {expected['message_status']}, observed {evaluation.message_status}")
    if "entity_statuses" in expected and list(expected["entity_statuses"]) != observed_statuses:
        failures.append(f"entity_statuses expected {expected['entity_statuses']}, observed {observed_statuses}")
    if "valid_old" in expected:
        exp = expected["valid_old"]
        obs = [entity.valid_old for entity in evaluation.entities]
        if isinstance(exp, list):
            if list(exp) != obs:
                failures.append(f"valid_old expected {exp}, observed {obs}")
        elif any(value != exp for value in obs):
            failures.append(f"valid_old expected {exp}, observed {obs}")
    if "valid_new" in expected:
        exp = expected["valid_new"]
        obs = [entity.valid_new for entity in evaluation.entities]
        if isinstance(exp, list):
            if list(exp) != obs:
                failures.append(f"valid_new expected {exp}, observed {obs}")
        elif any(value != exp for value in obs):
            failures.append(f"valid_new expected {exp}, observed {obs}")
    if "ambiguous_match" in expected:
        exp = expected["ambiguous_match"]
        obs = [entity.ambiguous_match for entity in evaluation.entities]
        if isinstance(exp, list):
            if list(exp) != obs:
                failures.append(f"ambiguous_match expected {exp}, observed {obs}")
        elif any(value != exp for value in obs):
            failures.append(f"ambiguous_match expected {exp}, observed {obs}")
    if "calendar_mismatch" in expected:
        exp = expected["calendar_mismatch"]
        obs = [entity.calendar_mismatch for entity in evaluation.entities]
        if isinstance(exp, list):
            if list(exp) != obs:
                failures.append(f"calendar_mismatch expected {exp}, observed {obs}")
        elif any(value != exp for value in obs):
            failures.append(f"calendar_mismatch expected {exp}, observed {obs}")
    if "feed_version_relation" in expected and expected["feed_version_relation"] != evaluation.feed_version_relation:
        failures.append(
            f"feed_version_relation expected {expected['feed_version_relation']}, observed {evaluation.feed_version_relation}"
        )
    return failures


def evaluate_fixture(fixture: Fixture) -> dict[str, Any]:
    old_zip, old_sha, new_zip, new_sha, rt_bytes = fixture_paths(fixture)
    with Schedule.from_tables(fixture.old, label="old", digest=old_sha) as old_schedule:
        with Schedule.from_tables(fixture.new, label="new", digest=new_sha) as new_schedule:
            evaluation = evaluate_feed(
                rt_bytes,
                old_schedule,
                new_schedule,
                service_date=fixture.service_date,
                source_name=f"fixture:{fixture.id}",
            )
    failures = _check_expected(fixture, evaluation)
    entities = evaluation.entities
    ambiguous = [entity.ambiguous_match for entity in entities]
    calendar_mismatch = [entity.calendar_mismatch for entity in entities]
    valid_old = [entity.valid_old for entity in entities]
    valid_new = [entity.valid_new for entity in entities]
    change_flags = sorted({flag for entity in entities for flag in entity.change_flags})
    record = {
        "id": fixture.id,
        "category": fixture.category,
        "description": fixture.description,
        "service_date": parse_iso_date(fixture.service_date).isoformat() if fixture.service_date else None,
        "expected": fixture.expected,
        "observed": {
            "message_status": evaluation.message_status,
            "entity_statuses": [entity.status for entity in entities],
            "valid_old": valid_old,
            "valid_new": valid_new,
            "ambiguous_match": ambiguous,
            "calendar_mismatch": calendar_mismatch,
            "feed_version_relation": evaluation.feed_version_relation,
            "change_flags": change_flags,
            "summaries": [entity.summary for entity in entities],
        },
        "passed": not failures,
        "failures": failures,
        "old_sha256": old_sha,
        "new_sha256": new_sha,
        "rt_sha256": hashlib.sha256(rt_bytes).hexdigest(),
        "evaluation": evaluation.to_dict(),
    }
    return record


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    status_counts: dict[str, int] = {}
    entity_status_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}
    category_silent: dict[str, int] = {}
    for result in results:
        observed = result["observed"]["message_status"]
        status_counts[observed] = status_counts.get(observed, 0) + 1
        category = result["category"]
        category_counts[category] = category_counts.get(category, 0) + 1
        if observed == "SILENT_RETARGET":
            category_silent[category] = category_silent.get(category, 0) + 1
        for status in result["observed"]["entity_statuses"]:
            entity_status_counts[status] = entity_status_counts.get(status, 0) + 1
    return {
        "total_fixtures": len(results),
        "passed": sum(1 for r in results if r["passed"]),
        "failed": sum(1 for r in results if not r["passed"]),
        "silent_retarget_fixtures": status_counts.get("SILENT_RETARGET", 0),
        "clean_control_fixtures": sum(1 for r in results if run_is_control(r)),
        "message_status_counts": dict(sorted(status_counts.items())),
        "entity_status_counts": dict(sorted(entity_status_counts.items())),
        "category_counts": dict(sorted(category_counts.items())),
        "category_silent_retarget": dict(sorted(category_silent.items())),
        "total_entities": sum(len(r["observed"]["entity_statuses"]) for r in results),
    }


def run_is_control(result: dict[str, Any]) -> bool:
    return result["observed"]["message_status"] != "SILENT_RETARGET"


def write_corpus_reports(results: list[dict[str, Any]], reports_dir: str | Path) -> dict[str, Any]:
    out = Path(reports_dir)
    summary = summarize_results(results)
    payload = {
        "schema_version": 1,
        "package": "tripswap",
        "summary": summary,
        "fixtures": results,
    }
    write_json(out / "fixture-results.json", payload)

    # CSV
    csv_rows: list[dict[str, Any]] = []
    for result in results:
        obs = result["observed"]
        csv_rows.append(
            {
                "id": result["id"],
                "category": result["category"],
                "service_date": result["service_date"] or "",
                "expected_message_status": result["expected"].get("message_status", ""),
                "observed_message_status": obs["message_status"],
                "passed": str(result["passed"]).lower(),
                "valid_old": ";".join(str(v).lower() for v in obs["valid_old"]),
                "valid_new": ";".join(str(v).lower() for v in obs["valid_new"]),
                "ambiguous_match": ";".join(str(v).lower() for v in obs["ambiguous_match"]),
                "calendar_mismatch": ";".join(str(v).lower() for v in obs["calendar_mismatch"]),
                "feed_version_relation": obs["feed_version_relation"],
                "change_flags": ";".join(obs["change_flags"]),
                "summary": " | ".join(obs["summaries"]),
            }
        )
    write_csv(
        out / "fixture-summary.csv",
        [
            "id",
            "category",
            "service_date",
            "expected_message_status",
            "observed_message_status",
            "passed",
            "valid_old",
            "valid_new",
            "ambiguous_match",
            "calendar_mismatch",
            "feed_version_relation",
            "change_flags",
            "summary",
        ],
        csv_rows,
    )

    # JUnit
    junit_cases = [
        {
            "name": result["id"],
            "classname": f"tripswap.fixtures.{result['category']}",
            "passed": result["passed"],
            "message": "; ".join(result["failures"]) if result["failures"] else "passed",
            "detail": json.dumps(result["observed"], indent=2),
        }
        for result in results
    ]
    write_text(out / "fixture-results.junit.xml", render_junit("tripswap.fixtures", junit_cases))

    # Markdown
    md_lines = [
        "# TripSwap fixture corpus report",
        "",
        "Generated by `tripswap corpus` from `fixtures/corpus/*.json` (materialized to real GTFS ZIP bytes and "
        "GTFS-Realtime protobuf bytes).",
        "",
        "## Summary",
        "",
        markdown_table(
            ["Metric", "Value"],
            [
                ["Total fixtures", summary["total_fixtures"]],
                ["Passed", summary["passed"]],
                ["Failed", summary["failed"]],
                ["Silent-retarget fixtures", summary["silent_retarget_fixtures"]],
                ["Clean controls (non-silent)", summary["clean_control_fixtures"]],
                ["Total realtime entities", summary["total_entities"]],
                ["Message status counts", ", ".join(f"{k}: {v}" for k, v in summary["message_status_counts"].items())],
                ["Entity status counts", ", ".join(f"{k}: {v}" for k, v in summary["entity_status_counts"].items())],
            ],
        ),
        "",
        "## Categories",
        "",
        markdown_table(
            ["Category", "Fixtures", "Silent-retarget fixtures"],
            [
                [category, count, summary["category_silent_retarget"].get(category, 0)]
                for category, count in summary["category_counts"].items()
            ],
        ),
        "",
        "## Fixtures",
        "",
        markdown_table(
            ["ID", "Category", "Expected", "Observed", "Pass", "Ambiguous", "Calendar mismatch", "Summary"],
            [
                [
                    r["id"],
                    r["category"],
                    r["expected"].get("message_status", ""),
                    r["observed"]["message_status"],
                    "yes" if r["passed"] else "NO",
                    ",".join(str(v).lower() for v in r["observed"]["ambiguous_match"]),
                    ",".join(str(v).lower() for v in r["observed"]["calendar_mismatch"]),
                    " | ".join(r["observed"]["summaries"]),
                ]
                for r in results
            ],
        ),
        "",
    ]
    write_text(out / "fixture-summary.md", "\n".join(md_lines))

    # HTML
    fixture_rows = []
    for result in results:
        obs = result["observed"]
        fixture_rows.append(
            [
                result["id"],
                result["category"],
                result["expected"].get("message_status", ""),
                status_badge(obs["message_status"]),
                "yes" if result["passed"] else "NO",
                ",".join(str(v).lower() for v in obs["valid_old"]),
                ",".join(str(v).lower() for v in obs["valid_new"]),
                ",".join(str(v).lower() for v in obs["ambiguous_match"]),
                ",".join(str(v).lower() for v in obs["calendar_mismatch"]),
                obs["feed_version_relation"],
                " | ".join(obs["summaries"]),
                result["description"],
            ]
        )
    category_rows = [
        [category, count, summary["category_silent_retarget"].get(category, 0)]
        for category, count in summary["category_counts"].items()
    ]
    html_text = render_html(
        "TripSwap fixture corpus report",
        "<p>Generated by <code>tripswap corpus</code> from <code>fixtures/corpus/*.json</code>. "
        "Each fixture is materialized to deterministic GTFS ZIP archives and a real GTFS-Realtime protobuf "
        "message before evaluation against both schedules.</p>",
        [
            {
                "heading": "Summary",
                "kpis": [
                    ("Fixtures", summary["total_fixtures"]),
                    ("Passed", summary["passed"]),
                    ("Silent-retarget fixtures", summary["silent_retarget_fixtures"]),
                    ("Clean controls", summary["clean_control_fixtures"]),
                    ("Entities", summary["total_entities"]),
                ],
                "paragraphs": [
                    "Observed message statuses: "
                    + ", ".join(f"{k} = {v}" for k, v in summary["message_status_counts"].items())
                    + "."
                ],
            },
            {
                "heading": "Categories",
                "table": {"columns": ["Category", "Fixtures", "Silent-retarget fixtures"], "rows": category_rows},
            },
            {
                "heading": "Fixtures",
                "table": {
                    "columns": [
                        "ID",
                        "Category",
                        "Expected",
                        "Observed",
                        "Pass",
                        "Valid old",
                        "Valid new",
                        "Ambiguous",
                        "Calendar mismatch",
                        "Feed version",
                        "Summary",
                        "Description",
                    ],
                    "rows": fixture_rows,
                },
            },
        ],
    )
    write_text(out / "fixture-results.html", html_text)
    return summary


def run_corpus(corpus_dir: str | Path, reports_dir: str | Path) -> dict[str, Any]:
    fixtures = load_corpus(corpus_dir)
    results = [evaluate_fixture(fixture) for fixture in fixtures]
    summary = write_corpus_reports(results, reports_dir)
    return {"summary": summary, "results": results}
