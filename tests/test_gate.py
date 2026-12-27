from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE_SCRIPT = ROOT / "experiments" / "check_gate.py"
REPORTS = ROOT / "reports"
REQUIRED_REPORTS = [
    "fixture-results.json",
    "fixture-results.html",
    "fixture-results.junit.xml",
    "fixture-summary.csv",
    "fixture-summary.md",
    "historical-transitions.json",
    "historical-transitions.csv",
    "historical-summary.md",
    "historical-eval.junit.xml",
    "historical-results.html",
    "historical-examples.json",
    "high-confidence-review.json",
    "prior-art-check.json",
    "example-verification.json",
    "gate.json",
]


def test_checked_in_reports_and_gate_exist():
    for name in REQUIRED_REPORTS:
        path = REPORTS / name
        assert path.is_file(), name
        assert path.stat().st_size > 0, name


def test_gate_check_passes_and_is_deterministic():
    gate_path = REPORTS / "gate.json"
    before = gate_path.read_bytes()
    result = subprocess.run([sys.executable, str(GATE_SCRIPT)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "gate_passed=True" in result.stdout
    after = gate_path.read_bytes()
    assert after == before, "reports/gate.json is stale; rerun experiments/check_gate.py"
    payload = json.loads(after)
    assert payload["gate_passed"] is True
    assert payload["all_success_passed"] is True
    assert payload["kill_triggered"] is False
    assert [c["id"] for c in payload["criteria"]] == ["S1", "S2", "S3", "S4"]
    assert [k["id"] for k in payload["kill_criteria"]] == ["K1", "K2", "K3"]
    for criterion in payload["criteria"]:
        assert {"id", "description", "threshold", "observed", "passed"} <= set(criterion)
        assert criterion["passed"] is True
    for kill in payload["kill_criteria"]:
        assert {"id", "description", "observed", "triggered"} <= set(kill)
        assert kill["triggered"] is False
    by_id = {c["id"]: c for c in payload["criteria"]}
    assert by_id["S1"]["observed"]["silent_expected"] >= 30
    assert by_id["S1"]["observed"]["silent_detected"] == by_id["S1"]["observed"]["silent_expected"]
    assert by_id["S2"]["observed"]["transitions_evaluated"] >= 30
    assert by_id["S2"]["observed"]["pinned_hash_mismatches"] == 0
    assert by_id["S3"]["observed"]["verified_high_confidence_examples"] >= 3
    assert by_id["S4"]["observed"]["precision"] >= 0.95
    kill_by_id = {k["id"]: k for k in payload["kill_criteria"]}
    assert kill_by_id["K1"]["observed"]["substantive_collisions"] >= 2
    assert kill_by_id["K2"]["observed"]["realtime_symbol_hit_count"] == 0


def test_gate_fails_when_evidence_or_review_missing(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    for name in REPORTS.iterdir():
        if name.name in {"historical-transitions.json", "prior-art-check.json"}:
            shutil.copy(name, reports / name.name)
    gate_out = tmp_path / "gate.json"
    result = subprocess.run(
        [sys.executable, str(GATE_SCRIPT), "--reports-dir", str(reports), "--out", str(gate_out)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    payload = json.loads(gate_out.read_text())
    assert payload["gate_passed"] is False
    criteria = {c["id"]: c for c in payload["criteria"]}
    assert criteria["S3"]["passed"] is False  # no historical-examples.json
    assert criteria["S4"]["passed"] is False  # no review file
    kill = {k["id"]: k for k in payload["kill_criteria"]}
    assert kill["K3"]["triggered"] is True  # precision cannot be established without a review file
