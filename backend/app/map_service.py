"""Map import, cached occupancy grids, and checkpoint computation on top of the Maps object."""

from __future__ import annotations

import io
import shutil
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from .config import Settings
from .coordinate_transfer import MapGeometry, OccupancyGrid
from .errors import BadRequest
from .map_io import MapYaml, classify_cells, load_map_image, parse_map_yaml
from .maps_object import (
    AreaCreate,
    AreaUpdate,
    Checkpoint,
    MapRecord,
    MapsObject,
    PatrolRoute,
    RouteLeg,
    Pose2D,
    PoseDiagnostics,
    SafeArea,
)
from .viewing_pose import (
    ViewingParams,
    calculate_checkpoint,
    evaluate_pose,
    order_checkpoints,
    predock_pose,
    route_legs,
)

ALLOWED_IMAGE_SUFFIXES = {".pgm", ".png"}


class MapService:
    def __init__(self, settings: Settings, maps: MapsObject, params: ViewingParams = ViewingParams()):
        self.settings = settings
        self.maps = maps
        self.params = params
        self._grids: dict[int, OccupancyGrid] = {}
        self._routes: dict[tuple, PatrolRoute] = {}
        self._lock = threading.Lock()

    # ---- import

    def import_map(self, name: str, yaml_bytes: bytes, image_bytes: bytes, image_name: str) -> MapRecord:
        suffix = Path(image_name or "").suffix.lower() or ".pgm"
        if suffix not in ALLOWED_IMAGE_SUFFIXES:
            raise BadRequest("map image must be a .pgm or .png file")
        try:
            meta = parse_map_yaml(yaml_bytes)
            image = load_map_image(image_bytes)
        except ValueError as exc:
            raise BadRequest(str(exc)) from exc

        map_id = self.maps.create_map(
            name=name.strip() or "map",
            resolution=meta.resolution,
            origin=meta.origin,
            width=image.width,
            height=image.height,
            negate=meta.negate,
            occupied_thresh=meta.occupied_thresh,
            free_thresh=meta.free_thresh,
            mode=meta.mode,
        )
        folder = self.settings.maps_dir / str(map_id)
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / f"source{suffix}"
        source.write_bytes(image_bytes)
        (folder / "map.yaml").write_bytes(yaml_bytes)
        png = folder / "map.png"
        image.save(png, format="PNG")
        self.maps.set_map_files(map_id, str(source), str(png))
        return self.maps.get_map(map_id)

    def delete_map(self, map_id: int) -> None:
        self.maps.delete_map(map_id)
        with self._lock:
            self._grids.pop(map_id, None)
        shutil.rmtree(self.settings.maps_dir / str(map_id), ignore_errors=True)

    # ---- grid

    def grid(self, map_id: int) -> OccupancyGrid:
        with self._lock:
            cached = self._grids.get(map_id)
        if cached is not None:
            return cached
        record = self.maps.get_map(map_id)
        image = load_map_image(Path(record.png_path).read_bytes())
        pixels = np.asarray(image)
        meta = MapYaml(
            image="",
            resolution=record.resolution,
            origin=(record.origin[0], record.origin[1], record.origin[2]),
            negate=record.negate,
            occupied_thresh=record.occupied_thresh,
            free_thresh=record.free_thresh,
            mode=record.mode,
        )
        occupied, free = classify_cells(pixels, meta)
        geometry = MapGeometry(
            resolution=record.resolution,
            origin_x=record.origin[0],
            origin_y=record.origin[1],
            origin_yaw=record.origin[2],
            width=record.width,
            height=record.height,
        )
        grid = OccupancyGrid(geometry, occupied, free)
        with self._lock:
            self._grids[map_id] = grid
        return grid

    def map_png(self, map_id: int) -> Path:
        return Path(self.maps.get_map(map_id).png_path)

    # ---- areas and checkpoints

    def create_area(self, map_id: int, body: AreaCreate) -> SafeArea:
        area = self.maps.create_area(map_id, body)
        self.recompute_checkpoint(area.id)
        return self.maps.get_area(area.id)

    def update_area(self, area_id: int, body: AreaUpdate) -> SafeArea:
        before = self.maps.get_area(area_id)
        area = self.maps.update_area(area_id, body)
        if area.polygon != before.polygon or area.margin != before.margin:
            self.recompute_checkpoint(area_id)
        return self.maps.get_area(area_id)

    def recompute_checkpoint(self, area_id: int) -> Checkpoint:
        area = self.maps.get_area(area_id)
        record = self.maps.get_map(area.map_id)
        pose, diagnostics = calculate_checkpoint(
            self.grid(area.map_id), area.polygon, area.margin, record.dock_pose, self.params
        )
        assert area.checkpoint is not None
        return self.maps.set_checkpoint_pose(
            area.checkpoint.id, pose, manual=False, diagnostics=diagnostics
        )

    def evaluate(self, map_id: int, area_id: int, pose: Pose2D) -> PoseDiagnostics:
        area = self.maps.get_area(area_id)
        if area.map_id != map_id:
            raise BadRequest(f"area {area_id} is not on map {map_id}")
        record = self.maps.get_map(map_id)
        return evaluate_pose(
            self.grid(map_id), area.polygon, area.margin, pose, record.dock_pose, self.params
        )

    def set_manual_pose(self, checkpoint_id: int, pose: Pose2D) -> Checkpoint:
        checkpoint = self.maps.get_checkpoint(checkpoint_id)
        diagnostics = self.evaluate(checkpoint.map_id, checkpoint.area_id, pose)
        return self.maps.set_checkpoint_pose(checkpoint_id, pose, manual=True, diagnostics=diagnostics)

    def set_dock_pose(self, map_id: int, pose: Pose2D) -> MapRecord:
        """Reachability depends on the dock, so re-check every checkpoint after it moves."""
        record = self.maps.set_dock_pose(map_id, pose)
        for checkpoint in self.maps.list_checkpoints(map_id):
            if checkpoint.manual and checkpoint.pose is not None:
                self.set_manual_pose(checkpoint.id, checkpoint.pose)
            else:
                self.recompute_checkpoint(checkpoint.area_id)
        return record

    def patrol_route(self, map_id: int) -> PatrolRoute:
        """Obstacle-aware route through the checkpoints in patrol order (estimate for display)."""
        record = self.maps.get_map(map_id)
        stops: list[tuple[int | None, tuple[float, float]]] = [
            (c.id, (c.pose.x, c.pose.y)) for c in self.maps.list_checkpoints(map_id) if c.pose is not None
        ]
        dock = record.dock_pose
        if dock is not None and stops:
            pre = predock_pose(dock, self.params)
            stops = [(None, (pre.x, pre.y))] + stops + [(None, (pre.x, pre.y))]
        key = (map_id, None if dock is None else (round(dock.x, 3), round(dock.y, 3), round(dock.yaw, 3)),
               tuple((sid, round(x, 3), round(y, 3)) for sid, (x, y) in stops))
        with self._lock:
            cached = self._routes.get(key)
        if cached is not None:
            return cached
        found = route_legs(self.grid(map_id), np.array([xy for _, xy in stops]), self.params.robot_radius)
        legs = [
            RouteLeg(from_checkpoint=stops[i][0], to_checkpoint=stops[i + 1][0], points=points,
                     length_m=length, reachable=length is not None)
            for i, (points, length) in enumerate(found)
        ]
        if dock is not None and legs:  # draw the robot backing off the dock and onto it
            legs[0].points.insert(0, [round(dock.x, 3), round(dock.y, 3)])
            legs[-1].points.append([round(dock.x, 3), round(dock.y, 3)])
        total = sum(l.length_m for l in legs) if legs and all(l.reachable for l in legs) else None
        route = PatrolRoute(map_id=map_id, legs=legs, total_m=None if total is None else round(total, 2))
        with self._lock:
            if len(self._routes) > 64:
                self._routes.clear()
            self._routes[key] = route
        return route

    def auto_order(self, map_id: int) -> list[Checkpoint]:
        record = self.maps.get_map(map_id)
        checkpoints = self.maps.list_checkpoints(map_id)
        ids = order_checkpoints(
            self.grid(map_id), record.dock_pose, [(c.id, c.pose) for c in checkpoints], self.params
        )
        return self.maps.set_order(map_id, ids)

    # ---- reference photos

    def save_reference_photo(self, checkpoint_id: int, data: bytes) -> Checkpoint:
        self.maps.get_checkpoint(checkpoint_id)
        path = save_photo(self.settings.photos_dir, f"reference_{checkpoint_id}", data)
        old = self.maps.reference_photo_path(checkpoint_id)
        checkpoint = self.maps.set_reference_photo(checkpoint_id, str(path))
        if old and old != str(path):
            Path(old).unlink(missing_ok=True)
        return checkpoint


MAX_PHOTO_BYTES = 10 * 1024 * 1024


def save_photo(folder: Path, stem: str, data: bytes) -> Path:
    """Check that the bytes are an image and store them as JPEG."""
    if not data:
        raise BadRequest("photo is empty")
    if len(data) > MAX_PHOTO_BYTES:
        raise BadRequest("photo is larger than 10 MB")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise BadRequest(f"photo is not a readable image: {exc}") from exc
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}_{int(time.time() * 1000)}.jpg"
    if image.format == "JPEG":
        path.write_bytes(data)
    else:
        image.convert("RGB").save(path, format="JPEG", quality=90)
    return path
