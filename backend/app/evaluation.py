"""Evaluation metrics from the proposal, computed from recorded results and ground truth."""

from __future__ import annotations

import math
from typing import Any

from .patrol_store import CheckpointResult, PatrolStore

TARGETS = {
    "detection_rate": 0.9,
    "false_alarm_rate": 0.1,
    "location_error_m": 0.3,
    "checkpoint_reach_rate": 0.9,
    "dock_success_rate": 0.9,
}


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _location(result: CheckpointResult) -> tuple[float, float] | None:
    loc = result.detail.get("location")
    if isinstance(loc, dict):
        try:
            return float(loc["x"]), float(loc["y"])
        except (KeyError, TypeError, ValueError):
            return None
    return None


def compute_metrics(store: PatrolStore, map_id: int | None = None) -> dict[str, Any]:
    results = store.patrol_results_for_map(map_id)
    labeled = [r for r in results if r.ground_truth is not None and r.result in {"clear", "obstructed"}]

    obstructed_trials = [r for r in labeled if r.ground_truth.obstructed]
    hits = [r for r in obstructed_trials if r.result == "obstructed"]
    clear_trials = [r for r in labeled if not r.ground_truth.obstructed]
    false_alarms = [r for r in clear_trials if r.result == "obstructed"]

    errors = []
    for r in hits:
        reported = _location(r)
        if reported is None or r.ground_truth.x is None or r.ground_truth.y is None:
            continue
        errors.append(math.hypot(reported[0] - r.ground_truth.x, reported[1] - r.ground_truth.y))

    reach_total = [r for r in results if r.result in {"clear", "obstructed", "unreachable", "error"}]
    reached = [r for r in reach_total if r.result != "unreachable"]

    finished_runs = [run for run in store.patrol_runs_for_map(map_id) if run.state in {"done", "failed"}]
    docked = [run for run in finished_runs if run.docked]

    return {
        "detection_rate": {
            "value": _ratio(len(hits), len(obstructed_trials)),
            "hits": len(hits),
            "trials": len(obstructed_trials),
            "target": TARGETS["detection_rate"],
        },
        "false_alarm_rate": {
            "value": _ratio(len(false_alarms), len(clear_trials)),
            "false_alarms": len(false_alarms),
            "trials": len(clear_trials),
            "with_person_walking": sum(1 for r in clear_trials if r.ground_truth.person_walking),
            "target": TARGETS["false_alarm_rate"],
        },
        "location_error_m": {
            "mean": round(sum(errors) / len(errors), 4) if errors else None,
            "max": round(max(errors), 4) if errors else None,
            "n": len(errors),
            "target": TARGETS["location_error_m"],
        },
        "checkpoint_reach_rate": {
            "value": _ratio(len(reached), len(reach_total)),
            "reached": len(reached),
            "total": len(reach_total),
            "target": TARGETS["checkpoint_reach_rate"],
        },
        "dock_success_rate": {
            "value": _ratio(len(docked), len(finished_runs)),
            "docked": len(docked),
            "runs": len(finished_runs),
            "target": TARGETS["dock_success_rate"],
        },
    }
