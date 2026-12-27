from __future__ import annotations

import csv
import json
import xml.etree.ElementTree as ET

import pytest

from tripswap import __version__
from tripswap.cli import main


def _run(capsys, argv):
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _materialize(capsys, tmp_path, fixture_id):
    code, out, err = _run(
        capsys,
        ["materialize-fixture", fixture_id, "--corpus", "fixtures/corpus", "--out-dir", str(tmp_path / fixture_id)],
    )
    assert code == 0, err
    payload = json.loads(out.strip().splitlines()[-1])
    return payload


def test_digest_and_diff_cli(capsys, tmp_path):
    payload = _materialize(capsys, tmp_path, "swap_cancel_t1")
    code, out, _ = _run(capsys, ["digest", "--feed", payload["old_zip"]])
    assert code == 0
    digest = json.loads(out)
    assert digest["sha256"] == payload["old_sha256"]
    assert digest["variant_digest"] == payload["old_sha256"][:8]
    assert digest["feed_version"] == "old-2026-10-20"
    assert digest["size_bytes"] > 0

    code, out, _ = _run(capsys, ["diff", "--old", payload["old_zip"], "--new", payload["new_zip"]])
    assert code == 0
    diff = json.loads(out)
    assert diff["counts"]["swapped_id_pairs"] == 1
    assert diff["swapped_pairs"] == [["t1", "t2"]]
    assert diff["same_date_collision_details"][0]["trip_id"] == "t1"
    assert diff["same_date_collision_details"][0]["first_departure_delta"] == 3600

    json_path = tmp_path / "diff.json"
    code, out, _ = _run(capsys, ["diff", "--old", payload["old_zip"], "--new", payload["new_zip"], "--json", str(json_path), "--limit", "1"])
    assert code == 0
    assert "swapped_pairs=1" in out
    assert json.loads(json_path.read_text())["counts"]["common_ids"] == 2


def test_replay_cli_exit_codes_and_reports(capsys, tmp_path):
    payload = _materialize(capsys, tmp_path, "swap_cancel_t1")
    code, out, _ = _run(
        capsys,
        [
            "replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", payload["rt_pb"],
            "--service-date", "2026-11-02",
        ],
    )
    assert code == 2  # silent retarget detected
    assert "SILENT_RETARGET" in out
    assert "07:00:00 -> 08:00:00" in out

    code, out, _ = _run(
        capsys,
        [
            "replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", payload["rt_pb"],
            "--service-date", "2026-11-02", "--no-fail",
        ],
    )
    assert code == 0

    reports = {
        "json": tmp_path / "replay.json",
        "html": tmp_path / "replay.html",
        "junit": tmp_path / "replay.junit.xml",
        "csv": tmp_path / "replay.csv",
        "md": tmp_path / "replay.md",
    }
    code, _, _ = _run(
        capsys,
        [
            "replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", payload["rt_pb"],
            "--service-date", "2026-11-02",
            "--json", str(reports["json"]), "--html", str(reports["html"]), "--junit", str(reports["junit"]),
            "--csv", str(reports["csv"]), "--md", str(reports["md"]),
        ],
    )
    assert code == 2
    data = json.loads(reports["json"].read_text())
    assert data["summary"]["messages"] == 1
    assert data["summary"]["silent_retarget_messages"] == 1
    assert data["messages"][0]["source"] == "rt.pb"
    assert data["messages"][0]["entities"][0]["status"] == "SILENT_RETARGET"
    assert "TripSwap replay report" in reports["html"].read_text()
    assert "SILENT_RETARGET" in reports["md"].read_text()
    root = ET.fromstring(reports["junit"].read_text())
    assert root.attrib["tests"] == "1" and root.attrib["failures"] == "1"
    with open(reports["csv"], newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1 and rows[0]["status"] == "SILENT_RETARGET" and rows[0]["valid_old"] == "true"

    # Decode error fails the replay gate and is recorded in JSON.
    bad = tmp_path / "bad.pb"
    bad.write_bytes(b"\xff\xff\xff\xff\xff\xff")
    code, out, _ = _run(
        capsys,
        ["replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", str(bad), "--json", str(tmp_path / "bad.json")],
    )
    assert code == 2
    assert "DECODE_ERROR" in out
    assert json.loads((tmp_path / "bad.json").read_text())["messages"][0]["message_status"] == "DECODE_ERROR"


def test_generate_rt_cli_then_replay(capsys, tmp_path):
    payload = _materialize(capsys, tmp_path, "swap_cancel_t1")
    minimal = tmp_path / "minimal.pb"
    code, out, err = _run(
        capsys,
        [
            "generate-rt", "--feed", payload["old_zip"], "--trip-id", "t1", "--kind", "cancel",
            "--start-date", "2026-11-02", "--timestamp", "1793599200", "--out", str(minimal),
        ],
    )
    assert code == 0, err
    meta = json.loads(out)
    assert meta["feed_version"] == "old-2026-10-20"
    assert len(meta["sha256"]) == 64 and meta["sha256"] == __import__("hashlib").sha256(minimal.read_bytes()).hexdigest()
    code, out, _ = _run(
        capsys,
        ["replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", str(minimal)],
    )
    assert code == 2 and "SILENT_RETARGET" in out

    full = tmp_path / "full.pb"
    code, out, err = _run(
        capsys,
        [
            "generate-rt", "--feed", payload["old_zip"], "--trip-id", "t1", "--kind", "cancel",
            "--full-descriptor", "--start-date", "2026-11-02", "--timestamp", "1793599200", "--out", str(full),
        ],
    )
    assert code == 0, err
    meta = json.loads(out)
    assert meta["route_id"] == "R1" and meta["direction_id"] == 0 and meta["start_time"] == "07:00:00"
    code, out, _ = _run(
        capsys,
        ["replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", str(full), "--json", str(tmp_path / "full.json")],
    )
    assert code == 0  # invalid in new, but not silent
    assert "VALID_OLD_ONLY" in out

    delay = tmp_path / "delay.pb"
    code, _, err = _run(
        capsys,
        [
            "generate-rt", "--feed", payload["old_zip"], "--trip-id", "t1", "--kind", "delay",
            "--stop-sequence", "2", "--delay", "120", "--start-date", "2026-11-02",
            "--timestamp", "1793599200", "--feed-version", "none", "--out", str(delay),
        ],
    )
    assert code == 0, err
    code, out, _ = _run(capsys, ["replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", str(delay), "--no-fail"])
    assert code == 0 and "SILENT_RETARGET" in out

    # Replay a directory of multiple protobuf messages.
    rt_dir = tmp_path / "rtdir"
    rt_dir.mkdir()
    (rt_dir / "a.pb").write_bytes(minimal.read_bytes())
    (rt_dir / "b.pb").write_bytes(full.read_bytes())
    code, out, _ = _run(
        capsys,
        ["replay", "--old", payload["old_zip"], "--new", payload["new_zip"], "--rt", str(rt_dir), "--json", str(tmp_path / "multi.json")],
    )
    assert code == 2
    multi = json.loads((tmp_path / "multi.json").read_text())
    assert multi["summary"]["messages"] == 2
    assert multi["summary"]["message_status_counts"] == {"SILENT_RETARGET": 1, "VALID_OLD_ONLY": 1}

    missing_trip = main(
        ["generate-rt", "--feed", payload["old_zip"], "--trip-id", "nope", "--kind", "cancel", "--out", str(tmp_path / "x.pb")]
    )
    assert missing_trip == 2


def test_minimize_cli_and_replay_minimized(capsys, tmp_path, corpus_dir):
    bloated = _materialize(capsys, tmp_path, "swap_cancel_t1_bloated")
    out_dir = tmp_path / "min"
    code, out, err = _run(
        capsys,
        [
            "minimize", "--old", bloated["old_zip"], "--new", bloated["new_zip"], "--rt", bloated["rt_pb"],
            "--service-date", "2026-11-02", "--out-dir", str(out_dir), "--json", str(tmp_path / "min.json"),
        ],
    )
    assert code == 0, err
    summary = json.loads(out)
    assert summary["target_status"] == "SILENT_RETARGET"
    assert summary["old_after"]["trips"] == 1
    assert summary["old_after"]["stop_times"] == 1
    assert summary["old_before"]["trips"] == 27
    assert (out_dir / "old.zip").is_file() and (out_dir / "new.zip").is_file() and (out_dir / "rt.pb").is_file()
    assert (out_dir / "repro.json").is_file()
    code, out, _ = _run(
        capsys,
        ["replay", "--old", str(out_dir / "old.zip"), "--new", str(out_dir / "new.zip"), "--rt", str(out_dir / "rt.pb"), "--service-date", "2026-11-02"],
    )
    assert code == 2 and "SILENT_RETARGET" in out


def test_corpus_cli_and_errors(capsys, tmp_path):
    code, out, err = _run(capsys, ["corpus", "--corpus", "fixtures/corpus", "--out-dir", str(tmp_path / "reports")])
    assert code == 0, err
    summary = json.loads(out)
    assert summary["failed"] == 0
    assert summary["silent_retarget_fixtures"] >= 30
    assert (tmp_path / "reports" / "fixture-results.json").is_file()
    assert (tmp_path / "reports" / "fixture-results.html").is_file()
    assert (tmp_path / "reports" / "fixture-results.junit.xml").is_file()

    assert main(["materialize-fixture", "does_not_exist", "--corpus", "fixtures/corpus", "--out-dir", str(tmp_path)]) == 2
    assert main(["replay", "--old", str(tmp_path / "missing.zip"), "--new", str(tmp_path / "missing.zip"), "--rt", str(tmp_path / "missing.pb")]) == 2
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert __version__ in capsys.readouterr().out

    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"not a zip")
    code, _, err = _run(capsys, ["digest", "--feed", str(bad_zip)])
    assert code == 2
    assert "error:" in err


def test_minimize_cli_error_handling(capsys, tmp_path):
    fixture = _materialize(capsys, tmp_path, "swap_cancel_t1")
    code, _, err = _run(
        capsys,
        [
            "minimize", "--old", fixture["old_zip"], "--new", fixture["new_zip"], "--rt", fixture["rt_pb"],
            "--service-date", "2026-11-02", "--target-status", "VALID_OLD_ONLY", "--out-dir", str(tmp_path / "bad"),
        ],
    )
    assert code == 2
    assert "not requested target" in err
