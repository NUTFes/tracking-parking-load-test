#!/usr/bin/env python3
"""Prints one consolidated summary — backend code coverage reached during
the run, plus Locust's own request stats — after scripts/run-load-test.sh
finishes. Mirrors services/e2e/scripts/report.mjs's coverage table, but
coverage here is informational rather than a 100%-or-fail gate: a load
test's pass/fail signal is request failures (see below), not how much of
app/ it happened to exercise — that exhaustiveness is what services/e2e is
for. Exits non-zero if the run had any *unexpected* request failures (a
task hitting a deliberately-invalid path calls response.success() itself —
see locustfile.py's catch_response blocks — so a nonzero count here means a
real 5xx/timeout/connection error) or if either report is missing.
"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
COVERAGE_JSON = ROOT / "coverage-backend" / "coverage.json"
STATS_CSV = ROOT / "load-test-report" / "results_stats.csv"


def pct(covered: float, total: float) -> float:
    return 100.0 if total == 0 else (covered / total) * 100


def print_coverage() -> bool:
    print("\n=== Backend coverage (app/, reached by this load-test run) ===")
    if not COVERAGE_JSON.exists():
        print(f"(no coverage data at {COVERAGE_JSON} — did scripts/stack-down.sh run?)")
        return False

    totals = json.loads(COVERAGE_JSON.read_text())["totals"]
    stmt_pct = pct(totals["covered_lines"], totals["num_statements"])
    branch_pct = pct(totals.get("covered_branches", 0), totals.get("num_branches", 0))
    print(f"statements: {stmt_pct:.2f}%  ({totals['covered_lines']}/{totals['num_statements']})")
    print(f"branches:   {branch_pct:.2f}%  ({totals.get('covered_branches', 0)}/{totals.get('num_branches', 0)})")
    print(f"full HTML report: services/load-test/coverage-backend/html/index.html")
    return True


def print_stats() -> int | None:
    print("\n=== Request stats (Locust) ===")
    if not STATS_CSV.exists():
        print(f"(no stats at {STATS_CSV} — did the locust run complete?)")
        return None

    with STATS_CSV.open(newline="") as f:
        rows = list(csv.DictReader(f))

    header = ["name", "requests", "failures", "median ms", "p95 ms", "max ms", "req/s"]
    widths = [len(h) for h in header]
    table_rows = []
    total_failures = 0
    for row in rows:
        name = row["Name"]
        failures = int(row["Failure Count"])
        if name == "Aggregated":
            total_failures = failures
        cells = [
            name,
            row["Request Count"],
            str(failures),
            row["Median Response Time"],
            row.get("95%", "—"),
            row["Max Response Time"],
            f"{float(row['Requests/s']):.2f}",
        ]
        widths = [max(w, len(c)) for w, c in zip(widths, cells)]
        table_rows.append(cells)

    line = lambda cells: "  ".join(c.ljust(w) for c, w in zip(cells, widths))
    print(line(header))
    print("  ".join("-" * w for w in widths))
    for cells in table_rows:
        print(line(cells))
    print(f"\nfull HTML report: services/load-test/load-test-report/report.html")
    return total_failures


def main() -> None:
    coverage_ok = print_coverage()
    total_failures = print_stats()

    print()
    if not coverage_ok or total_failures is None:
        print("!! Missing report data — see above.")
        sys.exit(1)
    if total_failures > 0:
        print(f"!! {total_failures} unexpected request failure(s) — see load-test-report/results_failures.csv")
        sys.exit(1)
    print("No unexpected request failures.")


if __name__ == "__main__":
    main()
