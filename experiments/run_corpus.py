#!/usr/bin/env python3
"""Regenerate fixtures/corpus and the fixture reports deterministically.

Usage:
    uv run python experiments/run_corpus.py            # regenerate fixtures and reports
    uv run python experiments/run_corpus.py --check    # compare fresh output with checked-in files
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tripswap.corpus import run_corpus  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default=str(ROOT / "fixtures" / "corpus"))
    parser.add_argument("--reports", default=str(ROOT / "reports"))
    parser.add_argument("--check", action="store_true", help="fail if checked-in fixture/report files differ from fresh output")
    args = parser.parse_args()

    if args.check:
        before_corpus = {
            p.relative_to(ROOT): p.read_bytes()
            for p in [*sorted((ROOT / "fixtures" / "corpus").glob("*.json")), ROOT / "fixtures" / "manifest.json"]
            if p.exists()
        }
        before_reports = {
            name: (Path(args.reports) / name).read_bytes()
            for name in (
                "fixture-results.json",
                "fixture-results.html",
                "fixture-results.junit.xml",
                "fixture-summary.csv",
                "fixture-summary.md",
            )
            if (Path(args.reports) / name).exists()
        }
        result = run_corpus(args.corpus, args.reports)
        after_corpus = {
            p.relative_to(ROOT): p.read_bytes()
            for p in [*sorted((ROOT / "fixtures" / "corpus").glob("*.json")), ROOT / "fixtures" / "manifest.json"]
            if p.exists()
        }
        after_reports = {name: (Path(args.reports) / name).read_bytes() for name in before_reports}
        changed = [str(k) for k in sorted(set(before_corpus) | set(after_corpus)) if before_corpus.get(k) != after_corpus.get(k)]
        changed += [f"reports/{k}" for k in sorted(before_reports) if before_reports.get(k) != after_reports.get(k)]
        if changed:
            print("checked-in fixture/report files changed:\n  " + "\n  ".join(changed), file=sys.stderr)
            return 1
        print(f"fixture corpus and reports are up to date ({result['summary']['total_fixtures']} fixtures)")
        return 0

    subprocess.run([sys.executable, str(ROOT / "experiments" / "generate_fixtures.py"), "--out", args.corpus], check=True)
    result = run_corpus(args.corpus, args.reports)
    print(
        f"wrote {result['summary']['total_fixtures']} fixtures: "
        f"silent={result['summary']['silent_retarget_fixtures']} controls={result['summary']['clean_control_fixtures']} "
        f"failed={result['summary']['failed']}"
    )
    return 0 if result["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
