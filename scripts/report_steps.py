#!/usr/bin/env python3
"""Breaks down a step-load run's --csv-full-history output stage-by-stage
(matching locustfile.py's StepViewerLoadShape boundaries), instead of only
the single whole-run summary scripts/report.py prints — the point of a
step-load run is seeing exactly which stage started degrading, not a
run-wide average. Reads load-test-report/results_stats_history.csv.

Always exits 0: unlike report.py, request failures partway through a
deliberate ramp are the expected, useful finding here, not a bug.
"""
import csv
import os
from pathlib import Path

ROOT = Path(__file__).parent.parent
HISTORY_CSV = ROOT / "load-test-report" / "results_stats_history.csv"

VIEWER_COUNTS = [int(x) for x in os.environ.get("LOCUST_STEP_VIEWER_COUNTS", "10,25,50,100,200,400,800").split(",")]
STAGE_SECONDS = int(os.environ.get("LOCUST_STEP_STAGE_SECONDS", "60"))


def main() -> None:
    print("\n=== Step-load breakdown (target viewer count per stage) ===")
    if not HISTORY_CSV.exists():
        print(f"(no history at {HISTORY_CSV} — did the locust run complete?)")
        return

    with HISTORY_CSV.open(newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["Name"] == "Aggregated"]
    if not rows:
        print("(no aggregated rows in history — nothing to report)")
        return

    start_ts = int(rows[0]["Timestamp"])
    stage_rows: dict[int, list[dict]] = {}
    for row in rows:
        elapsed = int(row["Timestamp"]) - start_ts
        stage_index = min(elapsed // STAGE_SECONDS, len(VIEWER_COUNTS) - 1)
        stage_rows.setdefault(stage_index, []).append(row)

    header = ["target viewers", "actual users", "req/s", "median ms", "p95 ms", "max ms", "reqs", "failures", "fail %"]
    widths = [len(h) for h in header]
    table = []
    for i, target in enumerate(VIEWER_COUNTS):
        rs = stage_rows.get(i)
        if not rs:
            continue
        first, last = rs[0], rs[-1]
        reqs = int(last["Total Request Count"]) - int(first["Total Request Count"])
        fails = int(last["Total Failure Count"]) - int(first["Total Failure Count"])
        fail_pct = (fails / reqs * 100) if reqs else 0.0
        avg_rps = sum(float(r["Requests/s"]) for r in rs) / len(rs)
        cells = [
            str(target),
            last["User Count"],
            f"{avg_rps:.2f}",
            last["50%"],
            last["95%"],
            last["Total Max Response Time"],
            str(reqs),
            str(fails),
            f"{fail_pct:.1f}",
        ]
        widths = [max(w, len(c)) for w, c in zip(widths, cells)]
        table.append(cells)

    def line(cells: list[str]) -> str:
        return "  ".join(c.rjust(w) for c, w in zip(cells, widths))

    print(line(header))
    print("  ".join("-" * w for w in widths))
    for cells in table:
        print(line(cells))

    print("\nfull HTML report (RPS/latency over time): services/load-test/load-test-report/report.html")
    print("raw history: services/load-test/load-test-report/results_stats_history.csv")


if __name__ == "__main__":
    main()
