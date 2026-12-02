"""Maps object: the shared data model for maps, safe areas and checkpoints (①).

Every other part of Aisle Guard reads and writes map data through this module, so the
JSON shapes here must match `docs/interfaces.md`.
"""

from __future__ import annotations

import json
import math
from typing import Any

from pydantic import BaseModel, Field, field_validator
from shapely.geometry import Polygon

from .db import Database, now_iso

# --------------------------------------------------------------------------- models


class Pose2D(BaseModel):
    x: float
    y: float
    yaw: float

    @field_validator("x", "y", "yaw")
    @classmethod
    def _finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return value


class PoseDiagnostics(BaseModel):
    ok: bool
    score: float | None = None
    visible_fraction: float | None = None
    near_dist: float | None = None
    far_dist: float | None = None
    clearance: float | None = None
    fov_used_deg: float | None = None
    reachable: bool | None = None
    reasons: list[str] = Field(default_factory=list)


class Checkpoint(BaseModel):
    id: int
    map_id: int
    area_id: int
    pose: Pose2D | None
    order: int
    manual: bool
    diagnostics: PoseDiagnostics | None
    reference_photo_url: str | None


class SafeArea(BaseModel):
    id: int
    map_id: int
    name: str
    polygon: list[list[float]]
    margin: float
    checkpoint: Checkpoint | None = None


class MapMeta(BaseModel):
    id: int
    name: str
    resolution: float
    origin: list[float]
    width: int
    height: int
    image_url: str
    dock_pose: Pose2D | None
    created_at: str


class RouteLeg(BaseModel):
    from_checkpoint: int | None  # null: the dock
    to_checkpoint: int | None
    points: list[list[float]]
    length_m: float | None  # null: no path found; points is then the straight line
    reachable: bool


class PatrolRoute(BaseModel):
    """Estimated route of a patrol (dock -> checkpoints in order -> dock), for display."""

    map_id: int
    legs: list[RouteLeg]
    total_m: float | None


# Internal record with fields the API does not expose.
class MapRecord(MapMeta):
    negate: bool
    occupied_thresh: float
    free_thresh: float
    mode: str
    source_image: str
    png_path: str

    def public(self) -> MapMeta:
        return MapMeta(**self.model_dump(include=set(MapMeta.model_fields)))


# ------------------------------------------------------------------- request bodies


def validate_polygon(points: list[list[float]]) -> list[list[float]]:
    if len(points) < 3:
        raise ValueError("a polygon needs at least 3 vertices")
    cleaned: list[list[float]] = []
    for point in points:
        if len(point) != 2 or not all(math.isfinite(v) for v in point):
            raise ValueError("each vertex must be [x, y] with finite numbers")
        cleaned.append([float(point[0]), float(point[1])])
    if cleaned[0] == cleaned[-1]:
        cleaned = cleaned[:-1]
    poly = Polygon(cleaned)
    if not poly.is_valid:
        raise ValueError("the polygon crosses itself")
    if poly.area < 0.01:
        raise ValueError("the polygon is too small (area < 0.01 m²)")
    return cleaned


class AreaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    polygon: list[list[float]]
    margin: float = Field(default=0.12, ge=0.0, le=0.5)

    @field_validator("polygon")
    @classmethod
    def _polygon(cls, value: list[list[float]]) -> list[list[float]]:
        return validate_polygon(value)


class AreaUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    polygon: list[list[float]] | None = None
    margin: float | None = Field(default=None, ge=0.0, le=0.5)

    @field_validator("polygon")
    @classmethod
    def _polygon(cls, value: list[list[float]] | None) -> list[list[float]] | None:
        return None if value is None else validate_polygon(value)


class CheckpointPoseUpdate(BaseModel):
    pose: Pose2D


class EvaluatePoseRequest(BaseModel):
    area_id: int
    pose: Pose2D


class OrderRequest(BaseModel):
    ids: list[int]


# ------------------------------------------------------------------------ repository


def _pose_or_none(x: Any, y: Any, yaw: Any) -> Pose2D | None:
    if x is None or y is None or yaw is None:
        return None
    return Pose2D(x=x, y=y, yaw=yaw)


class NotFound(Exception):
    """Raised when a map, area or checkpoint id does not exist."""


class MapsObject:
    """get/set access to maps, safe areas and checkpoints."""

    def __init__(self, db: Database):
        self.db = db

    # ---- maps

    def _map_from_row(self, row: Any) -> MapRecord:
        return MapRecord(
            id=row["id"],
            name=row["name"],
            resolution=row["resolution"],
            origin=[row["origin_x"], row["origin_y"], row["origin_yaw"]],
            width=row["width"],
            height=row["height"],
            image_url=f"/api/maps/{row['id']}/image",
            dock_pose=_pose_or_none(row["dock_x"], row["dock_y"], row["dock_yaw"]),
            created_at=row["created_at"],
            negate=bool(row["negate"]),
            occupied_thresh=row["occupied_thresh"],
            free_thresh=row["free_thresh"],
            mode=row["mode"],
            source_image=row["source_image"],
            png_path=row["png_path"],
        )

    def create_map(
        self,
        *,
        name: str,
        resolution: float,
        origin: tuple[float, float, float],
        width: int,
        height: int,
        negate: bool,
        occupied_thresh: float,
        free_thresh: float,
        mode: str,
    ) -> int:
        cur = self.db.execute(
            """INSERT INTO maps (name, resolution, origin_x, origin_y, origin_yaw, width, height,
                   negate, occupied_thresh, free_thresh, mode, source_image, png_path, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?)""",
            (
                name, resolution, origin[0], origin[1], origin[2], width, height,
                int(negate), occupied_thresh, free_thresh, mode, now_iso(),
            ),
        )
        return int(cur.lastrowid)

    def set_map_files(self, map_id: int, source_image: str, png_path: str) -> None:
        self.db.execute(
            "UPDATE maps SET source_image = ?, png_path = ? WHERE id = ?",
            (source_image, png_path, map_id),
        )

    def get_map(self, map_id: int) -> MapRecord:
        row = self.db.query_one("SELECT * FROM maps WHERE id = ?", (map_id,))
        if row is None:
            raise NotFound(f"map {map_id} not found")
        return self._map_from_row(row)

    def list_maps(self) -> list[MapRecord]:
        return [self._map_from_row(r) for r in self.db.query("SELECT * FROM maps ORDER BY id")]

    def set_dock_pose(self, map_id: int, pose: Pose2D) -> MapRecord:
        self.get_map(map_id)
        self.db.execute(
            "UPDATE maps SET dock_x = ?, dock_y = ?, dock_yaw = ? WHERE id = ?",
            (pose.x, pose.y, pose.yaw, map_id),
        )
        return self.get_map(map_id)

    def delete_map(self, map_id: int) -> None:
        self.get_map(map_id)
        self.db.execute("DELETE FROM maps WHERE id = ?", (map_id,))

    # ---- safe areas

    def _area_from_row(self, row: Any, checkpoint: Checkpoint | None) -> SafeArea:
        return SafeArea(
            id=row["id"],
            map_id=row["map_id"],
            name=row["name"],
            polygon=json.loads(row["polygon"]),
            margin=row["margin"],
            checkpoint=checkpoint,
        )

    def get_area(self, area_id: int) -> SafeArea:
        row = self.db.query_one("SELECT * FROM safe_areas WHERE id = ?", (area_id,))
        if row is None:
            raise NotFound(f"safe area {area_id} not found")
        return self._area_from_row(row, self.get_checkpoint_for_area(area_id))

    def list_areas(self, map_id: int) -> list[SafeArea]:
        self.get_map(map_id)
        rows = self.db.query("SELECT * FROM safe_areas WHERE map_id = ? ORDER BY id", (map_id,))
        checkpoints = {c.area_id: c for c in self.list_checkpoints(map_id)}
        return [self._area_from_row(r, checkpoints.get(r["id"])) for r in rows]

    def create_area(self, map_id: int, body: AreaCreate) -> SafeArea:
        """Create the area and its (still empty) checkpoint, appended to the patrol order."""
        self.get_map(map_id)
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO safe_areas (map_id, name, polygon, margin, created_at) VALUES (?, ?, ?, ?, ?)",
                (map_id, body.name, json.dumps(body.polygon), body.margin, now_iso()),
            )
            area_id = int(cur.lastrowid)
            next_order = conn.execute(
                "SELECT COALESCE(MAX(ord) + 1, 0) FROM checkpoints WHERE map_id = ?", (map_id,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO checkpoints (map_id, area_id, ord) VALUES (?, ?, ?)",
                (map_id, area_id, next_order),
            )
        return self.get_area(area_id)

    def update_area(self, area_id: int, body: AreaUpdate) -> SafeArea:
        area = self.get_area(area_id)
        self.db.execute(
            "UPDATE safe_areas SET name = ?, polygon = ?, margin = ? WHERE id = ?",
            (
                body.name if body.name is not None else area.name,
                json.dumps(body.polygon if body.polygon is not None else area.polygon),
                body.margin if body.margin is not None else area.margin,
                area_id,
            ),
        )
        return self.get_area(area_id)

    def delete_area(self, area_id: int) -> None:
        area = self.get_area(area_id)
        self.db.execute("DELETE FROM safe_areas WHERE id = ?", (area_id,))
        self._compact_order(area.map_id)

    # ---- checkpoints

    def _checkpoint_from_row(self, row: Any) -> Checkpoint:
        diagnostics = row["diagnostics"]
        return Checkpoint(
            id=row["id"],
            map_id=row["map_id"],
            area_id=row["area_id"],
            pose=_pose_or_none(row["x"], row["y"], row["yaw"]),
            order=row["ord"],
            manual=bool(row["manual"]),
            diagnostics=PoseDiagnostics(**json.loads(diagnostics)) if diagnostics else None,
            reference_photo_url=(
                f"/api/checkpoints/{row['id']}/reference_photo" if row["reference_photo"] else None
            ),
        )

    def get_checkpoint(self, checkpoint_id: int) -> Checkpoint:
        row = self.db.query_one("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,))
        if row is None:
            raise NotFound(f"checkpoint {checkpoint_id} not found")
        return self._checkpoint_from_row(row)

    def get_checkpoint_for_area(self, area_id: int) -> Checkpoint | None:
        row = self.db.query_one("SELECT * FROM checkpoints WHERE area_id = ?", (area_id,))
        return None if row is None else self._checkpoint_from_row(row)

    def list_checkpoints(self, map_id: int) -> list[Checkpoint]:
        rows = self.db.query(
            "SELECT * FROM checkpoints WHERE map_id = ? ORDER BY ord, id", (map_id,)
        )
        return [self._checkpoint_from_row(r) for r in rows]

    def set_checkpoint_pose(
        self,
        checkpoint_id: int,
        pose: Pose2D | None,
        *,
        manual: bool,
        diagnostics: PoseDiagnostics | None,
    ) -> Checkpoint:
        self.get_checkpoint(checkpoint_id)
        self.db.execute(
            "UPDATE checkpoints SET x = ?, y = ?, yaw = ?, manual = ?, diagnostics = ? WHERE id = ?",
            (
                pose.x if pose else None,
                pose.y if pose else None,
                pose.yaw if pose else None,
                int(manual),
                diagnostics.model_dump_json() if diagnostics else None,
                checkpoint_id,
            ),
        )
        return self.get_checkpoint(checkpoint_id)

    def set_order(self, map_id: int, ids: list[int]) -> list[Checkpoint]:
        current = {c.id for c in self.list_checkpoints(map_id)}
        if set(ids) != current or len(ids) != len(current):
            raise ValueError("ids must list every checkpoint of this map exactly once")
        with self.db.transaction() as conn:
            for order, checkpoint_id in enumerate(ids):
                conn.execute("UPDATE checkpoints SET ord = ? WHERE id = ?", (order, checkpoint_id))
        return self.list_checkpoints(map_id)

    def _compact_order(self, map_id: int) -> None:
        ids = [c.id for c in self.list_checkpoints(map_id)]
        if ids:
            self.set_order(map_id, ids)

    def set_reference_photo(self, checkpoint_id: int, path: str) -> Checkpoint:
        self.get_checkpoint(checkpoint_id)
        self.db.execute(
            "UPDATE checkpoints SET reference_photo = ? WHERE id = ?", (path, checkpoint_id)
        )
        return self.get_checkpoint(checkpoint_id)

    def reference_photo_path(self, checkpoint_id: int) -> str | None:
        row = self.db.query_one(
            "SELECT reference_photo FROM checkpoints WHERE id = ?", (checkpoint_id,)
        )
        if row is None:
            raise NotFound(f"checkpoint {checkpoint_id} not found")
        return row["reference_photo"]
