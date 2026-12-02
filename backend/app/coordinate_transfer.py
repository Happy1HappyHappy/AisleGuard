"""Coordinate transfer: image pixels <-> map-frame meters, and grid queries on the map.

Pixel convention (same as the frontend, see docs/interfaces.md §3.2): (u, v) is a
continuous image coordinate, (0, 0) is the top-left corner of the image, u grows right,
v grows down. Row 0 of the image is the top, but the map frame's y axis points up, so
the y axis is flipped.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

ArrayLike = float | np.ndarray


@dataclass(frozen=True)
class MapGeometry:
    resolution: float
    origin_x: float
    origin_y: float
    origin_yaw: float
    width: int
    height: int

    def image_to_world(self, u: ArrayLike, v: ArrayLike) -> tuple[ArrayLike, ArrayLike]:
        mx = np.asarray(u, dtype=np.float64) * self.resolution
        my = (self.height - np.asarray(v, dtype=np.float64)) * self.resolution
        c, s = math.cos(self.origin_yaw), math.sin(self.origin_yaw)
        x = self.origin_x + c * mx - s * my
        y = self.origin_y + s * mx + c * my
        return _maybe_scalar(x), _maybe_scalar(y)

    def world_to_image(self, x: ArrayLike, y: ArrayLike) -> tuple[ArrayLike, ArrayLike]:
        dx = np.asarray(x, dtype=np.float64) - self.origin_x
        dy = np.asarray(y, dtype=np.float64) - self.origin_y
        c, s = math.cos(self.origin_yaw), math.sin(self.origin_yaw)
        mx = c * dx + s * dy
        my = -s * dx + c * dy
        u = mx / self.resolution
        v = self.height - my / self.resolution
        return _maybe_scalar(u), _maybe_scalar(v)

    def world_to_cell(self, x: ArrayLike, y: ArrayLike) -> tuple[np.ndarray, np.ndarray]:
        """Integer (col, row) of the cell containing each point (may be out of bounds)."""
        u, v = self.world_to_image(x, y)
        return np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)

    def cell_to_world(self, col: ArrayLike, row: ArrayLike) -> tuple[ArrayLike, ArrayLike]:
        """Map-frame position of a cell center."""
        return self.image_to_world(np.asarray(col) + 0.5, np.asarray(row) + 0.5)

    def yaw_to_screen_angle(self, yaw: float) -> float:
        """Angle to draw a map-frame yaw on the image (v axis points down)."""
        return self.origin_yaw - yaw


def image_to_world(geometry: MapGeometry, u: ArrayLike, v: ArrayLike) -> tuple[ArrayLike, ArrayLike]:
    return geometry.image_to_world(u, v)


def world_to_image(geometry: MapGeometry, x: ArrayLike, y: ArrayLike) -> tuple[ArrayLike, ArrayLike]:
    return geometry.world_to_image(x, y)


def _maybe_scalar(value: np.ndarray) -> ArrayLike:
    return float(value) if np.ndim(value) == 0 else value


class OccupancyGrid:
    """Static map with the queries the viewing-pose search needs.

    `blocked` is True for occupied and unknown cells. Everything outside the image also
    counts as blocked.
    """

    def __init__(self, geometry: MapGeometry, occupied: np.ndarray, free: np.ndarray):
        if occupied.shape != (geometry.height, geometry.width) or free.shape != occupied.shape:
            raise ValueError("grid arrays must have shape (height, width)")
        self.geometry = geometry
        self.blocked = ~free.astype(bool)
        # Distance from each cell center to the nearest blocked cell, in meters.
        # The image border is padded with blocked cells so the edge of the map acts as a wall.
        padded = np.pad(~self.blocked, 1, mode="constant", constant_values=False)
        edt = ndimage.distance_transform_edt(padded)[1:-1, 1:-1]
        self.clearance = np.maximum(edt - 0.5, 0.0) * geometry.resolution
        self._traversable_cache: dict[float, np.ndarray] = {}

    @property
    def resolution(self) -> float:
        return self.geometry.resolution

    def _lookup(self, grid: np.ndarray, xy: np.ndarray, outside) -> np.ndarray:
        xy = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
        col, row = self.geometry.world_to_cell(xy[:, 0], xy[:, 1])
        inside = (col >= 0) & (col < self.geometry.width) & (row >= 0) & (row < self.geometry.height)
        out = np.full(len(xy), outside, dtype=grid.dtype)
        out[inside] = grid[row[inside], col[inside]]
        return out

    def blocked_at(self, xy: np.ndarray) -> np.ndarray:
        return self._lookup(self.blocked, xy, True)

    def clearance_at(self, xy: np.ndarray) -> np.ndarray:
        return self._lookup(self.clearance, xy, 0.0)

    def mask_at(self, mask: np.ndarray, xy: np.ndarray) -> np.ndarray:
        return self._lookup(mask, xy, False)

    def traversable(self, radius: float) -> np.ndarray:
        key = round(radius, 4)
        if key not in self._traversable_cache:
            self._traversable_cache[key] = self.clearance >= radius
        return self._traversable_cache[key]

    def snap_to_traversable(self, xy: tuple[float, float], radius: float, max_dist: float = 1.0):
        """Nearest traversable cell center to `xy` within `max_dist`, or None."""
        trav = self.traversable(radius)
        if not trav.any():
            return None
        col, row = self.geometry.world_to_cell(xy[0], xy[1])
        col = int(np.clip(col, 0, self.geometry.width - 1))
        row = int(np.clip(row, 0, self.geometry.height - 1))
        if trav[row, col]:
            return row, col
        r = int(math.ceil(max_dist / self.resolution))
        r0, r1 = max(row - r, 0), min(row + r + 1, self.geometry.height)
        c0, c1 = max(col - r, 0), min(col + r + 1, self.geometry.width)
        window = trav[r0:r1, c0:c1]
        if not window.any():
            return None
        rows, cols = np.nonzero(window)
        d2 = (rows + r0 - row) ** 2 + (cols + c0 - col) ** 2
        k = int(np.argmin(d2))
        if math.sqrt(d2[k]) * self.resolution > max_dist:
            return None
        return int(rows[k] + r0), int(cols[k] + c0)

    def reachable_mask(self, start_xy: tuple[float, float], radius: float) -> np.ndarray | None:
        """Cells the robot center can reach from `start_xy`, or None if the start is stuck."""
        start = self.snap_to_traversable(start_xy, radius)
        if start is None:
            return None
        labels, _ = ndimage.label(self.traversable(radius), structure=np.ones((3, 3), dtype=bool))
        return labels == labels[start]

    def visible_from(self, origin_xy: tuple[float, float], targets: np.ndarray) -> np.ndarray:
        """For each target point, True if the straight line from the origin is not blocked."""
        targets = np.asarray(targets, dtype=np.float64).reshape(-1, 2)
        if len(targets) == 0:
            return np.zeros(0, dtype=bool)
        origin = np.asarray(origin_xy, dtype=np.float64)
        longest = float(np.max(np.linalg.norm(targets - origin, axis=1)))
        steps = max(2, int(math.ceil(longest / (self.resolution * 0.5))) + 1)
        t = np.linspace(0.0, 1.0, steps)
        samples = origin + (targets[:, None, :] - origin) * t[None, :, None]
        blocked = self.blocked_at(samples.reshape(-1, 2)).reshape(len(targets), steps)
        return ~blocked.any(axis=1)
