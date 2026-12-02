#!/usr/bin/env python3
"""Print the evaluation metrics and optionally export every labeled result to CSV.

    .venv/bin/python tools/eval_metrics.py --map 1 --csv results.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import sys

import requests


def fmt(value, pct: bool) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%" if pct else f"{value:.3f} m"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", default="http://localhost:8000")
    parser.add_argument("--map", type=int, default=None, help="map id (default: all maps)")
    parser.add_argument("--csv", default=None, help="write per-result rows to this file")
    args = parser.parse_args()
    base = args.backend.rstrip("/")
    params = {"map_id": args.map} if args.map is not None else {}

    try:
        m = requests.get(f"{base}/api/metrics", params=params, timeout=5).json()
    except requests.RequestException as exc:
        print(f"cannot reach the backend at {base}: {exc}", file=sys.stderr)
        return 1

    rows = [
        ("Detection rate", m["detection_rate"]["value"], f"{m['detection_rate']['hits']}/{m['detection_rate']['trials']}", "≥ 90%", True,
         lambda v: v >= 0.9),
        ("False alarm rate", m["false_alarm_rate"]["value"], f"{m['false_alarm_rate']['false_alarms']}/{m['false_alarm_rate']['trials']}", "≤ 10%", True,
         lambda v: v <= 0.1),
        ("Location error (mean)", m["location_error_m"]["mean"], f"n={m['location_error_m']['n']}, max={fmt(m['location_error_m']['max'], False)}", "< 0.3 m", False,
         lambda v: v < 0.3),
        ("Checkpoint reach rate", m["checkpoint_reach_rate"]["value"], f"{m['checkpoint_reach_rate']['reached']}/{m['checkpoint_reach_rate']['total']}", "≥ 90%", True,
         lambda v: v >= 0.9),
        ("Dock success rate", m["dock_success_rate"]["value"], f"{m['dock_success_rate']['docked']}/{m['dock_success_rate']['runs']}", "≥ 90%", True,
         lambda v: v >= 0.9),
    ]
    print(f"{'Metric':<24}{'Value':>10}  {'Count':<22}{'Target':<9}Pass")
    for name, value, count, target, pct, ok in rows:
        verdict = "-" if value is None else ("yes" if ok(value) else "NO")
        print(f"{name:<24}{fmt(value, pct):>10}  {count:<22}{target:<9}{verdict}")

    if args.csv:
        runs = requests.get(f"{base}/api/runs", params=params, timeout=5).json()
        with open(args.csv, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["run_id", "mode", "area", "result", "detected_by", "reported_x", "reported_y",
                             "truth_obstructed", "truth_x", "truth_y", "person_walking", "error_m", "note"])
            for run in runs:
                for r in run["results"]:
                    gt = r.get("ground_truth") or {}
                    loc = (r.get("detail") or {}).get("location") or {}
                    err = ""
                    if loc and gt.get("x") is not None and gt.get("y") is not None:
                        err = f"{math.hypot(loc['x'] - gt['x'], loc['y'] - gt['y']):.3f}"
                    writer.writerow([run["id"], run["mode"], r.get("area_name"), r["result"],
                                     (r.get("detail") or {}).get("detected_by"), loc.get("x"), loc.get("y"),
                                     gt.get("obstructed"), gt.get("x"), gt.get("y"),
                                     gt.get("person_walking"), err, gt.get("note")])
        print(f"wrote {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
