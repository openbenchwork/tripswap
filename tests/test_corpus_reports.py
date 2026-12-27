from __future__ import annotations

import csv
import json
import xml.etree.ElementTree as ET

from tripswap.corpus import (
    evaluate_fixture,
    fixture_paths,
    materialize_fixture,
    run_corpus,
    summarize_results,
)
from tripswap.evaluate import evaluate_feed
from tripswap.gtfs import Schedule
from tripswap.report import markdown_table, render_junit


def test_corpus_size_coverage_and_all_pass(corpus):
    assert len(corpus) >= 45
    results = [evaluate_fixture(fixture) for fixture in corpus]
    summary = summarize_results(results)
    assert summary["failed"] == 0, [r["failures"] for r in results if not r["passed"]]
    assert summary["total_fixtures"] == len(corpus)
    assert summary["silent_retarget_fixtures"] >= 30
    assert summary["clean_control_fixtures"] >= 10
    assert summary["passed"] == len(corpus)
    categories = set(summary["category_counts"])
    expected_categories = {
        "swapped_ids",
        "reused_ids",
        "service_day_exceptions",
        "extended_hours",
        "stop_sequence_changes",
        "ambiguous_matches",
        "frequencies",
        "feed_version",
        "clean_controls",
        "minimization",
        "multi_entity",
    }
    assert expected_categories <= categories

    silent_fixtures = [r for r in results if r["observed"]["message_status"] == "SILENT_RETARGET"]
    assert len(silent_fixtures) >= 30
    ambiguous_silent = [r for r in silent_fixtures if any(r["observed"]["ambiguous_match"])]
    assert len(ambiguous_silent) >= 2
    assert any(any(r["observed"]["calendar_mismatch"]) for r in results)
    assert any(len(r["observed"]["entity_statuses"]) == 2 for r in results)
    relations = {r["observed"]["feed_version_relation"] for r in results}
    assert {"absent", "matches_old_only", "matches_new_only", "matches_both", "matches_neither"} <= relations
    statuses = {r["observed"]["message_status"] for r in results}
    assert {"SILENT_RETARGET", "EQUIVALENT", "VALID_OLD_ONLY", "VALID_NEW_ONLY", "INVALID_BOTH"} <= statuses
    # Fixture IDs are unique and expected status matches observed for every fixture.
    ids = [f.id for f in corpus]
    assert len(ids) == len(set(ids))
    for result in results:
        assert result["expected"]["message_status"] == result["observed"]["message_status"]


def test_corpus_fixture_json_roundtrip_and_materialization(corpus_dir, corpus, tmp_path):
    from tripswap.corpus import load_fixture

    fixture = next(f for f in corpus if f.id == "swap_cancel_t1")
    reloaded = load_fixture(corpus_dir / "swap_cancel_t1.json")
    assert reloaded.id == fixture.id
    assert reloaded.old.row_counts() == fixture.old.row_counts()
    assert reloaded.expected == fixture.expected
    old_zip, old_sha, new_zip, new_sha, rt_bytes = fixture_paths(reloaded)
    paths = materialize_fixture(reloaded, tmp_path / "fx")
    assert (tmp_path / "fx" / "old.zip").read_bytes() == old_zip
    assert paths["old_sha256"] == old_sha and paths["new_sha256"] == new_sha
    with Schedule.from_zip(paths["old_zip"], workdir=tmp_path) as old:
        with Schedule.from_zip(paths["new_zip"], workdir=tmp_path) as new:
            evaluation = evaluate_feed(rt_bytes, old, new, service_date=reloaded.service_date)
    assert evaluation.message_status == "SILENT_RETARGET"


def test_run_corpus_writes_all_reports_deterministically(corpus_dir, tmp_path):
    out1 = tmp_path / "r1"
    out2 = tmp_path / "r2"
    result1 = run_corpus(corpus_dir, out1)
    result2 = run_corpus(corpus_dir, out2)
    assert result1["summary"] == result2["summary"]
    expected_files = [
        "fixture-results.json",
        "fixture-results.html",
        "fixture-results.junit.xml",
        "fixture-summary.csv",
        "fixture-summary.md",
    ]
    for name in expected_files:
        first = (out1 / name).read_bytes()
        second = (out2 / name).read_bytes()
        assert first == second, name
        assert len(first) > 200, name

    payload = json.loads((out1 / "fixture-results.json").read_text())
    assert payload["schema_version"] == 1
    assert payload["summary"] == result1["summary"]
    assert len(payload["fixtures"]) == result1["summary"]["total_fixtures"]
    assert payload["fixtures"][0]["observed"]["message_status"] in {
        "SILENT_RETARGET", "EQUIVALENT", "VALID_OLD_ONLY", "VALID_NEW_ONLY", "INVALID_BOTH",
    }

    root = ET.fromstring((out1 / "fixture-results.junit.xml").read_text())
    assert root.tag == "testsuite"
    assert int(root.attrib["tests"]) == result1["summary"]["total_fixtures"]
    assert int(root.attrib["failures"]) == 0
    assert len(root.findall("testcase")) == result1["summary"]["total_fixtures"]

    with open(out1 / "fixture-summary.csv", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == result1["summary"]["total_fixtures"]
    assert {"id", "category", "observed_message_status", "passed", "ambiguous_match", "calendar_mismatch"} <= set(rows[0])
    assert all(row["passed"] == "true" for row in rows)

    html_text = (out1 / "fixture-results.html").read_text()
    assert "<!doctype html>" in html_text
    assert "TripSwap fixture corpus report" in html_text
    assert "swap_cancel_t1" in html_text
    assert "SILENT_RETARGET" in html_text
    assert "<table>" in html_text

    md_text = (out1 / "fixture-summary.md").read_text()
    assert "# TripSwap fixture corpus report" in md_text
    assert "swap_cancel_t1" in md_text
    assert "SILENT_RETARGET" in md_text


def test_junit_and_markdown_helpers_handle_failures():
    xml = render_junit(
        "suite<&>",
        [
            {"name": "ok", "classname": "c", "passed": True},
            {"name": "bad<case>", "classname": "c", "passed": False, "message": "expected A < B", "detail": "detail"},
        ],
    )
    root = ET.fromstring(xml)
    assert root.attrib["tests"] == "2" and root.attrib["failures"] == "1"
    failure = root.findall("testcase")[1].find("failure")
    assert failure is not None and failure.attrib["message"] == "expected A < B"
    table = markdown_table(["A", "B"], [["x|y", 1], ["z", "line\nbreak"]])
    assert "| x\\|y | 1 |" in table
    assert "| z | line break |" in table
