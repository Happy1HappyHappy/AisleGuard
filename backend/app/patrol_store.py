"""Storage for patrol runs, per-checkpoint results and obstruction events."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .db import Database, now_iso
from .maps_object import NotFound

ACTIVE_STATES = {"pending", "starting", "undocking", "navigating", "observing", "returning", "docking"}
TERMINAL_STATES = {"done", "failed", "cancelled"}
ROBOT_STATES = (ACTIVE_STATES - {"pending"}) | TERMINAL_STATES
RESULT_VALUES = {"clear", "obstructed", "unreachable", "error", "captured"}


# --------------------------------------------------------------------------- models


class Location(BaseModel):
    x: float
    y: float


class GroundTruth(BaseModel):
    obstructed: bool
    x: float | None = None
    y: float | None = None
    person_walking: bool = False
    note: str = Field(default="", max_length=500)


class CheckpointResult(BaseModel):
    id: int
    run_id: int
    checkpoint_id: int | None
    area_id: int | None
    area_name: str | None
    result: str
    detail: dict[str, Any]
    created_at: str
    ground_truth: GroundTruth | None
    # Camera photo taken at this checkpoint during the run, if the robot uploaded one.
    photo_url: str | None = None


class Run(BaseModel):
    id: int
    map_id: int
    mode: str
    state: str
    checkpoint_id: int | None
    index: int | None
    total: int | None
    message: str
    docked: bool | None
    # The robot's check of the dock pose before undocking (docs/interfaces.md §1.2).
    dock_check: dict[str, Any] | None = None
    started_at: str
    ended_at: str | None
    results: list[CheckpointResult] = Field(default_factory=list)


class Event(BaseModel):
    id: int
    run_id: int | None
    map_id: int | None
    checkpoint_id: int | None
    area_id: int | None
    area_name: str | None
    location: Location | None
    detected_by: str | None
    lidar_points: int | None
    depth_voxels: int | None
    duration_s: float | None
    photo_url: str | None
    reference_photo_url: str | None
    acknowledged: bool
    created_at: str


class RunCreate(BaseModel):
    map_id: int
    mode: Literal["patrol", "setup"] = "patrol"


class StatusMessage(BaseModel):
    """A /patrol/status message (docs/interfaces.md §1.2)."""

    model_config = ConfigDict(extra="allow")

    run_id: int
    state: str
    checkpoint_id: int | None = None
    index: int | None = None
    total: int | None = None
    result: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    stamp: float | None = None


class EventMeta(BaseModel):
    """The `meta` field of POST /api/events (docs/interfaces.md §2)."""

    model_config = ConfigDict(extra="allow")

    run_id: int | None = None
    checkpoint_id: int | None = None
    area_id: int | None = None
    location: Location | None = None
    detected_by: Literal["lidar", "depth", "both"] | None = None
    lidar_points: int | None = None
    depth_voxels: int | None = None
    duration_s: float | None = None
    stamp: float | None = None


# ------------------------------------------------------------------------ repository


class PatrolStore:
    def __init__(self, db: Database):
        self.db = db

    # ---- runs

    def _run_from_row(self, row: Any, results: list[CheckpointResult] | None = None) -> Run:
        return Run(
            id=row["id"],
            map_id=row["map_id"],
            mode=row["mode"],
            state=row["state"],
            checkpoint_id=row["checkpoint_id"],
            index=row["idx"],
            total=row["total"],
            message=row["message"],
            docked=None if row["docked"] is None else bool(row["docked"]),
            dock_check=json.loads(row["dock_check"]) if row["dock_check"] else None,
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            results=results or [],
        )

    def create_run(self, map_id: int, mode: str, total: int) -> Run:
        cur = self.db.execute(
            "INSERT INTO runs (map_id, mode, state, idx, total, started_at) VALUES (?, ?, 'pending', NULL, ?, ?)",
            (map_id, mode, total, now_iso()),
        )
        return self.get_run(int(cur.lastrowid))

    def get_run(self, run_id: int) -> Run:
        row = self.db.query_one("SELECT * FROM runs WHERE id = ?", (run_id,))
        if row is None:
            raise NotFound(f"run {run_id} not found")
        return self._run_from_row(row, self.list_results(run_id))

    def list_runs(self, map_id: int | None = None, limit: int = 100) -> list[Run]:
        if map_id is None:
            rows = self.db.query("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self.db.query(
                "SELECT * FROM runs WHERE map_id = ? ORDER BY id DESC LIMIT ?", (map_id, limit)
            )
        return [self._run_from_row(r, self.list_results(r["id"])) for r in rows]

    def active_run(self) -> Run | None:
        placeholders = ",".join("?" * len(ACTIVE_STATES))
        row = self.db.query_one(
            f"SELECT * FROM runs WHERE state IN ({placeholders}) ORDER BY id DESC LIMIT 1",
            tuple(sorted(ACTIVE_STATES)),
        )
        return None if row is None else self.get_run(row["id"])

    def update_run(self, run_id: int, **fields: Any) -> Run:
        columns = {
            "state": "state", "checkpoint_id": "checkpoint_id", "index": "idx",
            "total": "total", "message": "message", "docked": "docked", "ended_at": "ended_at",
            "dock_check": "dock_check",
        }
        sets, values = [], []
        for key, value in fields.items():
            if key not in columns:
                raise KeyError(key)
            sets.append(f"{columns[key]} = ?")
            if key == "dock_check":
                value = None if value is None else json.dumps(value)
            values.append(int(value) if isinstance(value, bool) else value)
        if sets:
            self.db.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id = ?", (*values, run_id))
        return self.get_run(run_id)

    # ---- results

    def _result_from_row(self, row: Any) -> CheckpointResult:
        gt = row["ground_truth"]
        return CheckpointResult(
            id=row["id"],
            run_id=row["run_id"],
            checkpoint_id=row["checkpoint_id"],
            area_id=row["area_id"],
            area_name=row["area_name"],
            result=row["result"],
            detail=json.loads(row["detail"] or "{}"),
            created_at=row["created_at"],
            ground_truth=GroundTruth(**json.loads(gt)) if gt else None,
            photo_url=(
                f"/api/runs/{row['run_id']}/checkpoints/{row['checkpoint_id']}/photo"
                if "photo" in row.keys() and row["photo"] else None
            ),
        )

    _RESULT_SELECT = """SELECT r.*, p.path AS photo FROM results r
        LEFT JOIN observation_photos p
          ON p.run_id = r.run_id AND p.checkpoint_id = r.checkpoint_id"""

    def add_result(
        self,
        run_id: int,
        checkpoint_id: int | None,
        area_id: int | None,
        area_name: str | None,
        result: str,
        detail: dict[str, Any],
    ) -> CheckpointResult:
        cur = self.db.execute(
            """INSERT INTO results (run_id, checkpoint_id, area_id, area_name, result, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (run_id, checkpoint_id, area_id, area_name, result, json.dumps(detail), now_iso()),
        )
        return self.get_result(int(cur.lastrowid))

    def get_result(self, result_id: int) -> CheckpointResult:
        row = self.db.query_one(f"{self._RESULT_SELECT} WHERE r.id = ?", (result_id,))
        if row is None:
            raise NotFound(f"result {result_id} not found")
        return self._result_from_row(row)

    def list_results(self, run_id: int) -> list[CheckpointResult]:
        rows = self.db.query(f"{self._RESULT_SELECT} WHERE r.run_id = ? ORDER BY r.id", (run_id,))
        return [self._result_from_row(r) for r in rows]

    def set_observation_photo(self, run_id: int, checkpoint_id: int, path: str) -> str | None:
        """Store the photo path for (run, checkpoint); returns the path it replaced, if any."""
        with self.db.transaction() as conn:
            old = conn.execute(
                "SELECT path FROM observation_photos WHERE run_id = ? AND checkpoint_id = ?",
                (run_id, checkpoint_id),
            ).fetchone()
            conn.execute(
                """INSERT OR REPLACE INTO observation_photos (run_id, checkpoint_id, path, created_at)
                   VALUES (?, ?, ?, ?)""",
                (run_id, checkpoint_id, path, now_iso()),
            )
        return old["path"] if old else None

    def observation_photo_path(self, run_id: int, checkpoint_id: int) -> str | None:
        row = self.db.query_one(
            "SELECT path FROM observation_photos WHERE run_id = ? AND checkpoint_id = ?",
            (run_id, checkpoint_id),
        )
        return row["path"] if row else None

    def set_ground_truth(self, result_id: int, truth: GroundTruth) -> CheckpointResult:
        self.get_result(result_id)
        self.db.execute(
            "UPDATE results SET ground_truth = ? WHERE id = ?", (truth.model_dump_json(), result_id)
        )
        return self.get_result(result_id)

    # ---- events

    def _event_from_row(self, row: Any) -> Event:
        has_location = row["x"] is not None and row["y"] is not None
        return Event(
            id=row["id"],
            run_id=row["run_id"],
            map_id=row["map_id"],
            checkpoint_id=row["checkpoint_id"],
            area_id=row["area_id"],
            area_name=row["area_name"],
            location=Location(x=row["x"], y=row["y"]) if has_location else None,
            detected_by=row["detected_by"],
            lidar_points=row["lidar_points"],
            depth_voxels=row["depth_voxels"],
            duration_s=row["duration_s"],
            photo_url=f"/api/events/{row['id']}/photo" if row["photo"] else None,
            reference_photo_url=(
                f"/api/checkpoints/{row['checkpoint_id']}/reference_photo"
                if row["reference_photo"] else None
            ),
            acknowledged=bool(row["acknowledged"]),
            created_at=row["created_at"],
        )

    _EVENT_SELECT = """SELECT e.*, c.reference_photo AS reference_photo
                       FROM events e LEFT JOIN checkpoints c ON c.id = e.checkpoint_id"""

    def create_event(
        self,
        meta: EventMeta,
        *,
        map_id: int | None,
        area_id: int | None,
        area_name: str | None,
        photo: str | None,
    ) -> Event:
        cur = self.db.execute(
            """INSERT INTO events (run_id, map_id, checkpoint_id, area_id, area_name, x, y,
                   detected_by, lidar_points, depth_voxels, duration_s, photo, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                meta.run_id, map_id, meta.checkpoint_id, area_id, area_name,
                meta.location.x if meta.location else None,
                meta.location.y if meta.location else None,
                meta.detected_by, meta.lidar_points, meta.depth_voxels, meta.duration_s,
                photo, now_iso(),
            ),
        )
        return self.get_event(int(cur.lastrowid))

    def get_event(self, event_id: int) -> Event:
        row = self.db.query_one(f"{self._EVENT_SELECT} WHERE e.id = ?", (event_id,))
        if row is None:
            raise NotFound(f"event {event_id} not found")
        return self._event_from_row(row)

    def list_events(
        self,
        map_id: int | None = None,
        run_id: int | None = None,
        unacked: bool = False,
        limit: int = 200,
    ) -> list[Event]:
        where, params = [], []
        if map_id is not None:
            where.append("e.map_id = ?")
            params.append(map_id)
        if run_id is not None:
            where.append("e.run_id = ?")
            params.append(run_id)
        if unacked:
            where.append("e.acknowledged = 0")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self.db.query(
            f"{self._EVENT_SELECT} {clause} ORDER BY e.id DESC LIMIT ?", (*params, limit)
        )
        return [self._event_from_row(r) for r in rows]

    def event_photo_path(self, event_id: int) -> str | None:
        row = self.db.query_one("SELECT photo FROM events WHERE id = ?", (event_id,))
        if row is None:
            raise NotFound(f"event {event_id} not found")
        return row["photo"]

    def ack_event(self, event_id: int) -> Event:
        self.get_event(event_id)
        self.db.execute("UPDATE events SET acknowledged = 1 WHERE id = ?", (event_id,))
        return self.get_event(event_id)

    # ---- evaluation queries

    def patrol_results_for_map(self, map_id: int | None) -> list[CheckpointResult]:
        sql = """SELECT r.* FROM results r JOIN runs u ON u.id = r.run_id WHERE u.mode = 'patrol'"""
        params: tuple[Any, ...] = ()
        if map_id is not None:
            sql += " AND u.map_id = ?"
            params = (map_id,)
        return [self._result_from_row(r) for r in self.db.query(sql + " ORDER BY r.id", params)]

    def patrol_runs_for_map(self, map_id: int | None) -> list[Run]:
        sql = "SELECT * FROM runs WHERE mode = 'patrol'"
        params: tuple[Any, ...] = ()
        if map_id is not None:
            sql += " AND map_id = ?"
            params = (map_id,)
        return [self._run_from_row(r) for r in self.db.query(sql + " ORDER BY id", params)]
