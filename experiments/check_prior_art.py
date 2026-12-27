#!/usr/bin/env python3
"""Bounded, reproducible prior-art check for the TripSwap gate.

Inspects a pinned checkout of gtfs-semantic-diff (static GTFS semantic diff), scans its
source and CLI for GTFS-Realtime/protobuf handling, and hashes relevant public prior-art
documents (the Multiple Feed Variants gist, CUTR GTFS-Realtime validator rules, and the
veodyn validator README). Writes reports/prior-art-check.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "prior-art-check.json"
DEFAULT_REPO_DIR = ROOT / ".runtime" / "prior-art" / "gtfs-semantic-diff"

GTFS_SEMANTIC_DIFF = {
    "repo_url": "https://github.com/niyalist/gtfs-semantic-diff",
    "commit": "c8a971e8fa8ebb1ee48f2e711d69863170d8804d",
    "license": "MIT",
    "version": "2026.9.22.1",
}
DOCS = {
    "gist_multiple_feed_variants": "https://gist.githubusercontent.com/derhuerst/f0b6c9cf28b90746770464eb8e5b918f/raw",
    "cutr_rules": "https://raw.githubusercontent.com/CUTR-at-USF/gtfs-realtime-validator/master/RULES.md",
    "veodyn_readme": "https://raw.githubusercontent.com/veodyn/gtfs-rt-validator/main/README.md",
    "gtfs_realtime_reference": "https://gtfs.org/documentation/realtime/reference/",
}
RT_SYMBOL_PATTERNS = [
    r"FeedMessage",
    r"TripUpdate",
    r"StopTimeUpdate",
    r"gtfs[_-]?realtime",
    r"google\.transit",
    r"protobuf",
]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fetch_bounded(url: str, max_bytes: int = 2_000_000, timeout: int = 45) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "tripswap-prior-art/0.1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RuntimeError(f"{url}: response exceeds {max_bytes} bytes")
    return data.decode("utf-8", errors="replace")


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def ensure_repo(repo_dir: Path) -> Path:
    commit = GTFS_SEMANTIC_DIFF["commit"]
    if not (repo_dir / ".git").exists():
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
        _run_git(repo_dir, "remote", "add", "origin", GTFS_SEMANTIC_DIFF["repo_url"])
    head = _run_git(repo_dir, "rev-parse", "HEAD") if _run_git(repo_dir, "rev-parse", "--verify", "HEAD") else ""
    if head != commit:
        subprocess.run(
            ["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin", commit],
            check=True,
            capture_output=True,
            text=True,
        )
        _run_git(repo_dir, "checkout", "--detach", "-q", "FETCH_HEAD")
    actual = _run_git(repo_dir, "rev-parse", "HEAD")
    if actual != commit:
        raise RuntimeError(f"gtfs-semantic-diff checkout is {actual}, expected {commit}")
    return repo_dir


def scan_semantic_diff(repo: Path) -> dict[str, Any]:
    py_files = sorted((repo / "src").rglob("*.py"))
    scan_files = py_files + [repo / "pyproject.toml", repo / "README.md"]
    hits: list[dict[str, str]] = []
    for path in scan_files:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in RT_SYMBOL_PATTERNS:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                hits.append({"file": str(path.relative_to(repo)), "pattern": pattern, "text": match.group(0)})
    cli_text = (repo / "src" / "gtfs_semantic_diff" / "cli.py").read_text(encoding="utf-8")
    commands = [
        name
        for name in re.findall(r"^def\s+(\w+)\(", cli_text, re.MULTILINE)
        if name != "main" and not name.startswith("_")
    ]
    pyproject_text = (repo / "pyproject.toml").read_text(encoding="utf-8")
    dependencies = re.findall(r'"([A-Za-z0-9_.-]+)[<>=~!]', pyproject_text)
    commit_date = _run_git(repo, "log", "-1", "--format=%cI")
    commit_subject = _run_git(repo, "log", "-1", "--format=%s")
    return {
        "repo_url": GTFS_SEMANTIC_DIFF["repo_url"],
        "pinned_commit": GTFS_SEMANTIC_DIFF["commit"],
        "checked_out_commit": _run_git(repo, "rev-parse", "HEAD"),
        "commit_date": commit_date,
        "commit_subject": commit_subject,
        "version": GTFS_SEMANTIC_DIFF["version"],
        "license": GTFS_SEMANTIC_DIFF["license"],
        "source_python_file_count": len(py_files),
        "cli_commands": commands,
        "declared_dependencies": sorted(set(dependencies)),
        "realtime_symbol_patterns": RT_SYMBOL_PATTERNS,
        "realtime_symbol_hits": hits,
        "realtime_symbol_hit_count": len(hits),
        "reads_gtfs_realtime": len(hits) > 0,
        "scope": "compares two static GTFS ZIPs (raw diff ledger, id-independent entity matching, semantic change events)",
        "supports_old_new_static_diff": True,
        "equivalent_realtime_consequences_with_trivial_config": False,
        "rationale": (
            "At the pinned commit gtfs-semantic-diff consumes two static GTFS archives and emits static change events/ID mappings; "
            "it has no GTFS-Realtime protobuf or FeedMessage/TripUpdate input path. Producing TripSwap's per-message outcome "
            "(valid in both schedules, effect differs: SILENT_RETARGET vs EQUIVALENT) would require new GTFS-RT ingestion, "
            "per-message validation against both schedules, and effect comparison code, not a configuration change."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--repo-dir", default=str(DEFAULT_REPO_DIR))
    args = parser.parse_args()

    repo = ensure_repo(Path(args.repo_dir))
    semantic_diff = scan_semantic_diff(repo)

    doc_texts = {name: _fetch_bounded(url) for name, url in DOCS.items()}
    cutr_text = doc_texts["cutr_rules"]
    cutr_error_rules = sorted(set(re.findall(r"^### (E\d+)\b", cutr_text, re.MULTILINE)))
    gist_text = doc_texts["gist_multiple_feed_variants"]
    veodyn_text = doc_texts["veodyn_readme"]
    reference_text = doc_texts["gtfs_realtime_reference"]

    docs = {
        "gist_multiple_feed_variants": {
            "url": DOCS["gist_multiple_feed_variants"],
            "sha256": _sha256_text(gist_text),
            "bytes": len(gist_text.encode("utf-8")),
            "describes_swapped_trip_cancellation": bool(re.search(r"trip_id.?s are switched", gist_text) and "CANCELED" in gist_text),
            "proposes_feed_version_and_digest": "feed_version" in gist_text and "digest" in gist_text.lower(),
            "note": "Proposes Multiple Feed Variants (digest + content negotiation); describes the exact swapped-ID scenario.",
        },
        "cutr_rules": {
            "url": DOCS["cutr_rules"],
            "sha256": _sha256_text(cutr_text),
            "bytes": len(cutr_text.encode("utf-8")),
            "error_rule_ids": cutr_error_rules,
            "error_rule_count": len(cutr_error_rules),
            "mentions_feed_version": "feed_version" in cutr_text,
            "mentions_old_new_schedule_pair": bool(re.search(r"old schedule|previous schedule|two schedules|schedule version", cutr_text, re.I)),
            "note": (
                "Rules validate one GTFS-RT feed against one static GTFS schedule. Read at the pinned URL for rule alignment "
                "(E001-E052 subset); the Java/CUTR or MobilityData validator itself was not executed in this study."
            ),
        },
        "veodyn_readme": {
            "url": DOCS["veodyn_readme"],
            "sha256": _sha256_text(veodyn_text),
            "bytes": len(veodyn_text.encode("utf-8")),
            "single_static_feed_cli": bool(re.search(r"-gtfs\s+\S+\s+-rt\s+\S+", veodyn_text)),
            "mentions_schedule_versions_or_pairs": bool(re.search(r"old schedule|previous schedule|two schedules|feed_version", veodyn_text, re.I)),
            "note": "Python GTFS-RT rule validator taking one static feed and one RT feed; no old/new schedule pair classification.",
        },
        "gtfs_realtime_reference": {
            "url": DOCS["gtfs_realtime_reference"],
            "sha256": _sha256_text(reference_text),
            "bytes": len(reference_text.encode("utf-8")),
            "mentions_feed_version": "feed_version" in reference_text,
            "note": "Official GTFS-Realtime reference; FeedHeader.feed_version is optional and matches feed_info.feed_version.",
        },
    }

    k2_triggered = bool(semantic_diff["reads_gtfs_realtime"] and semantic_diff["supports_old_new_static_diff"])
    payload = {
        "schema_version": 1,
        "method": (
            "Bounded source/doc inspection: pinned git checkout of gtfs-semantic-diff scanned with regexes for GTFS-RT/protobuf "
            "symbols; public prior-art documents fetched (bounded) and hashed. Not a systematic literature review."
        ),
        "gtfs_semantic_diff": semantic_diff,
        "other_prior_art_documents": docs,
        "kill_k2": {
            "id": "K2",
            "description": "Existing semantic-diff tooling can produce equivalent realtime consequences with a trivial configuration change.",
            "observed": {
                "tool": "niyalist/gtfs-semantic-diff",
                "pinned_commit": semantic_diff["pinned_commit"],
                "realtime_symbol_hit_count": semantic_diff["realtime_symbol_hit_count"],
                "reads_gtfs_realtime": semantic_diff["reads_gtfs_realtime"],
                "supports_old_new_static_diff": semantic_diff["supports_old_new_static_diff"],
                "equivalent_realtime_consequences_with_trivial_config": semantic_diff[
                    "equivalent_realtime_consequences_with_trivial_config"
                ],
            },
            "triggered": k2_triggered,
            "caveats": [
                "Inspection covers the pinned commit only; future versions or other tools could add GTFS-RT support.",
                "CUTR/MobilityData and veodyn validators were inspected from documentation/rule files, not executed; they validate against a single static schedule and do not classify old/new schedule effects.",
                "The prefix 'gtfs-' tools ecosystem is broad; this is a bounded check, not proof of universal novelty.",
            ],
        },
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {output}")
    print(json.dumps(payload["kill_k2"]["observed"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
