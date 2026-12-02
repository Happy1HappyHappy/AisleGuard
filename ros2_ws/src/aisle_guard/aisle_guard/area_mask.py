"""Effective safe area P' as a raster mask. No ROS imports.

P' = (safe-area polygon eroded by `margin`)
     minus (static-map obstacles dilated by `margin`).

Eroding keeps wall points that drift a few centimeters into the polygon (localization
error) from counting. Subtracting the static map means a user may draw the polygon over
a wall without that wall triggering alarms.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

import numpy as np
from scipy import ndimage

from aisle_guard.geometry import points_in_polygon


class StaticMap:
    """Occupied cells of a nav_msgs/OccupancyGrid, with a cached distance field.

    `data` is (height, width), row 0 at the grid origin (+y grows with the row index),
    exactly as OccupancyGrid stores it. Values: 0..100 occupancy, -1 unknown.
    Unknown cells are not treated as obstacles here.
    """

    def __init__(self, data: np.ndarray, resolution: float, origin_x: float,
                 origin_y: float, origin_yaw: float = 0.0, occupied_threshold: int = 65):
        grid = np.asarray(data, dtype=np.int16)
        if grid.ndim != 2:
            raise ValueError('static map data must be 2-D (height, width)')
        self.occupied = grid >= occupied_threshold
        self.height, self.width = grid.shape
        self.resolution = float(resolution)
        self.origin_x = float(origin_x)
        self.origin_y = float(origin_y)
        self.origin_yaw = float(origin_yaw)
        self._dist: Optional[np.ndarray] = None

    @classmethod
    def from_msg_fields(cls, width: int, height: int, resolution: float,
                        origin_x: float, origin_y: float, origin_yaw: float,
                        data: Sequence[int], occupied_threshold: int = 65) -> 'StaticMap':
        """Build from the fields of an OccupancyGrid message (data is row-major)."""
        if isinstance(data, (bytes, bytearray, memoryview)):
            arr = np.frombuffer(data, dtype=np.int8)
        else:
            try:
                arr = np.frombuffer(data, dtype=np.int8)  # array.array('b') from rclpy
            except (TypeError, ValueError):
                arr = np.asarray(data, dtype=np.int16)
        arr = arr.astype(np.int16).reshape(int(height), int(width))
        return cls(arr, resolution, origin_x, origin_y, origin_yaw, occupied_threshold)

    def world_to_cell(self, xy: np.ndarray):
        """Integer (col, row) of map-frame points (may be out of bounds)."""
        pts = np.asarray(xy, dtype=float).reshape(-1, 2)
        dx = pts[:, 0] - self.origin_x
        dy = pts[:, 1] - self.origin_y
        c, s = math.cos(self.origin_yaw), math.sin(self.origin_yaw)
        gx = c * dx + s * dy
        gy = -s * dx + c * dy
        col = np.floor(gx / self.resolution).astype(np.int64)
        row = np.floor(gy / self.resolution).astype(np.int64)
        return col, row

    def distance_to_obstacle(self, xy: np.ndarray) -> np.ndarray:
        """Distance (m) from each point's cell center to the nearest occupied cell center.

        Points outside the map, or maps with no obstacle, give +inf.
        """
        if self._dist is None:
            if not self.occupied.any():
                self._dist = np.full(self.occupied.shape, np.inf)
            else:
                self._dist = ndimage.distance_transform_edt(~self.occupied) * self.resolution
        col, row = self.world_to_cell(xy)
        out = np.full(len(col), np.inf)
        ok = (col >= 0) & (col < self.width) & (row >= 0) & (row < self.height)
        out[ok] = self._dist[row[ok], col[ok]]
        return out


class AreaMask:
    """Raster of the effective safe area P' with `cell`-sized cells (default 2 cm)."""

    def __init__(self, polygon: Sequence[Sequence[float]], margin: float = 0.12,
                 cell: float = 0.02, static_map: Optional[StaticMap] = None):
        poly = np.asarray(polygon, dtype=float).reshape(-1, 2)
        if len(poly) < 3:
            raise ValueError('a safe area needs at least 3 vertices')
        if cell <= 0:
            raise ValueError('cell must be positive')
        self.polygon = poly
        self.margin = float(margin)
        self.cell = float(cell)
        pad = 2.0 * self.cell
        self.x0, self.y0 = poly.min(axis=0) - pad
        x1, y1 = poly.max(axis=0) + pad
        self.nx = max(1, int(math.ceil((x1 - self.x0) / self.cell)))
        self.ny = max(1, int(math.ceil((y1 - self.y0) / self.cell)))

        xs = self.x0 + (np.arange(self.nx) + 0.5) * self.cell
        ys = self.y0 + (np.arange(self.ny) + 0.5) * self.cell
        gx, gy = np.meshgrid(xs, ys)
        centers = np.column_stack((gx.ravel(), gy.ravel()))

        inside = points_in_polygon(centers, poly).reshape(self.ny, self.nx)
        self.polygon_mask = inside.copy()
        mask = inside
        if self.margin > 0 and mask.any():
            # EDT gives the distance between cell centers; the true boundary sits half a
            # cell outside the last inside cell.
            depth = ndimage.distance_transform_edt(mask) * self.cell - 0.5 * self.cell
            mask = mask & (depth >= self.margin)
        if static_map is not None and mask.any():
            near = static_map.distance_to_obstacle(centers).reshape(self.ny, self.nx)
            mask = mask & ~(near <= self.margin + 0.5 * static_map.resolution)
        self.mask = mask

    @property
    def is_empty(self) -> bool:
        return not bool(self.mask.any())

    @property
    def area_m2(self) -> float:
        return float(self.mask.sum()) * self.cell * self.cell

    def contains(self, xy: np.ndarray) -> np.ndarray:
        """Bool array: which map-frame points (N, 2) fall inside P'."""
        pts = np.asarray(xy, dtype=float).reshape(-1, 2)
        out = np.zeros(len(pts), dtype=bool)
        if len(pts) == 0:
            return out
        col = np.floor((pts[:, 0] - self.x0) / self.cell).astype(np.int64)
        row = np.floor((pts[:, 1] - self.y0) / self.cell).astype(np.int64)
        ok = (col >= 0) & (col < self.nx) & (row >= 0) & (row < self.ny)
        out[ok] = self.mask[row[ok], col[ok]]
        return out
