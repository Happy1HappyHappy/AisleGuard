"""Floor plans: a human-readable CAD drawing or image shown as a layer over a map.

The robot never uses it. It helps people place the dock, zones and viewing poses against
a drawing they trust. One floor plan per map; the dashboard draws it and the user aligns
it by hand, so the backend only stores the file and the alignment (docs/interfaces.md §3.8).

Plan coordinates: DXF drawing units (y up), or image pixels with y flipped to point up
(a pixel at column u, row v is the plan point (u, -v)). `transform` maps them to the map
frame: map = scale · R(rotation) · plan + (tx, ty).
"""

from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import BaseModel, Field, field_validator

from .config import Settings
from .db import Database, now_iso
from .errors import BadRequest
from .maps_object import MapsObject, NotFound

MAX_PLAN_BYTES = 25 * 1024 * 1024
SUFFIX_KIND: dict[str, tuple[str, str]] = {
    ".dxf": ("dxf", "image/vnd.dxf"),
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".svg": ("image", "image/svg+xml"),
}


class PlanTransform(BaseModel):
    scale: float = Field(gt=0, description="map meters per plan unit")
    rotation: float = Field(description="radians, counter-clockwise")
    tx: float
    ty: float

    @field_validator("scale", "rotation", "tx", "ty")
    @classmethod
    def _finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return value


class FloorPlan(BaseModel):
    map_id: int
    filename: str
    kind: Literal["dxf", "image"]
    file_url: str
    transform: PlanTransform | None
    opacity: float
    created_at: str
    updated_at: str


class FloorPlanUpdate(BaseModel):
    transform: PlanTransform | None = None
    opacity: float | None = Field(default=None, ge=0.0, le=1.0)


def check_plan_file(filename: str, data: bytes) -> tuple[str, str, str]:
    """Validate an upload. Returns (suffix, kind, media type)."""
    suffix = Path(filename or "").suffix.lower()
    if suffix not in SUFFIX_KIND:
        raise BadRequest("floor plan must be a .dxf, .png, .jpg or .svg file")
    if not data:
        raise BadRequest("floor plan file is empty")
    if len(data) > MAX_PLAN_BYTES:
        raise BadRequest("floor plan is larger than 25 MB")
    kind, media_type = SUFFIX_KIND[suffix]
    head = data[:4096]
    if suffix == ".dxf":
        if head.startswith(b"AutoCAD Binary DXF"):
            raise BadRequest("binary DXF is not supported: save the drawing as ASCII DXF")
        text = head.decode("utf-8", errors="ignore").upper()
        if "SECTION" not in text:
            raise BadRequest("this does not look like a DXF file")
    elif suffix == ".svg":
        if b"<svg" not in head.lower():
            raise BadRequest("this does not look like an SVG file")
    else:
        try:
            Image.open(io.BytesIO(data)).verify()
        except Exception as exc:
            raise BadRequest(f"floor plan is not a readable image: {exc}") from exc
    return suffix, kind, media_type


class FloorPlanStore:
    def __init__(self, settings: Settings, db: Database, maps: MapsObject):
        self.settings = settings
        self.db = db
        self.maps = maps

    def _row(self, map_id: int):
        return self.db.query_one("SELECT * FROM floorplans WHERE map_id = ?", (map_id,))

    def _public(self, row) -> FloorPlan:
        transform = PlanTransform.model_validate_json(row["transform"]) if row["transform"] else None
        return FloorPlan(
            map_id=row["map_id"],
            filename=row["filename"],
            kind=row["kind"],
            file_url=f"/api/maps/{row['map_id']}/floorplan/file",
            transform=transform,
            opacity=row["opacity"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get(self, map_id: int) -> FloorPlan:
        self.maps.get_map(map_id)
        row = self._row(map_id)
        if row is None:
            raise NotFound(f"map {map_id} has no floor plan")
        return self._public(row)

    def file(self, map_id: int) -> tuple[Path, str, str]:
        self.maps.get_map(map_id)
        row = self._row(map_id)
        if row is None or not Path(row["path"]).is_file():
            raise NotFound(f"map {map_id} has no floor plan")
        return Path(row["path"]), row["media_type"], row["filename"]

    def save(self, map_id: int, filename: str, data: bytes) -> FloorPlan:
        """Store a new floor plan, replacing the old one. The alignment starts empty."""
        self.maps.get_map(map_id)
        suffix, kind, media_type = check_plan_file(filename, data)
        folder = self.settings.maps_dir / str(map_id)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"floorplan{suffix}"
        old = self._row(map_id)
        path.write_bytes(data)
        if old is not None and old["path"] != str(path):
            Path(old["path"]).unlink(missing_ok=True)
        now = now_iso()
        self.db.execute(
            """INSERT INTO floorplans (map_id, filename, kind, media_type, path, transform, opacity,
                   created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, NULL, 0.7, ?, ?)
               ON CONFLICT(map_id) DO UPDATE SET filename = excluded.filename, kind = excluded.kind,
                   media_type = excluded.media_type, path = excluded.path, transform = NULL,
                   created_at = excluded.created_at, updated_at = excluded.updated_at""",
            (map_id, Path(filename).name[:200] or f"floorplan{suffix}", kind, media_type, str(path), now, now),
        )
        return self.get(map_id)

    def update(self, map_id: int, body: FloorPlanUpdate) -> FloorPlan:
        current = self.get(map_id)
        transform = body.transform if body.transform is not None else current.transform
        opacity = body.opacity if body.opacity is not None else current.opacity
        self.db.execute(
            "UPDATE floorplans SET transform = ?, opacity = ?, updated_at = ? WHERE map_id = ?",
            (transform.model_dump_json() if transform else None, opacity, now_iso(), map_id),
        )
        return self.get(map_id)

    def delete(self, map_id: int) -> None:
        self.maps.get_map(map_id)
        row = self._row(map_id)
        if row is None:
            raise NotFound(f"map {map_id} has no floor plan")
        self.db.execute("DELETE FROM floorplans WHERE map_id = ?", (map_id,))
        Path(row["path"]).unlink(missing_ok=True)
