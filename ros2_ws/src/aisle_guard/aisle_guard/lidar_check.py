"""LiDAR obstruction check. No ROS imports.

Per frame:  scan -> points -> map frame -> points inside P' -> count (largest cluster).
Over time:  SlidingWindowFilter decides "obstructed" when, in the last `window_s`
            seconds, at least `ratio` of the frames had `count >= min_count`.
            A person walking through for ~1.3 s never fills a 3 s window to 80%.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from aisle_guard.area_mask import AreaMask
from aisle_guard.geometry import apply_transform_2d

PENDING = 'pending'
OBSTRUCTED = 'obstructed'
CLEAR = 'clear'


def scan_to_points(ranges, angle_min: float, angle_increment: float,
                   range_min: float = 0.0, range_max: float = math.inf) -> np.ndarray:
    """LaserScan ranges -> (N, 2) points in the laser frame.

    Drops inf/NaN and readings outside [range_min, range_max].
    """
    r = np.asarray(ranges, dtype=float).ravel()
    if r.size == 0:
        return np.zeros((0, 2))
    angles = angle_min + np.arange(r.size) * angle_increment
    lo = max(float(range_min), 1e-6)
    hi = float(range_max) if range_max and range_max > 0 else math.inf
    valid = np.isfinite(r) & (r >= lo) & (r <= hi)
    rv = r[valid]
    av = angles[valid]
    return np.column_stack((rv * np.cos(av), rv * np.sin(av)))


def transform_points_2d(points: np.ndarray, T_map_laser: np.ndarray) -> np.ndarray:
    """Laser-frame (N, 2) points -> map frame using a 4x4 transform."""
    if len(points) == 0:
        return np.zeros((0, 2))
    return apply_transform_2d(T_map_laser, points)


def largest_cluster(points: np.ndarray, link: float = 0.10) -> np.ndarray:
    """Indices of the largest single-linkage cluster (neighbors closer than `link`)."""
    pts = np.asarray(points, dtype=float).reshape(-1, 2)
    n = len(pts)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    if n == 1:
        return np.zeros(1, dtype=np.int64)
    pairs = cKDTree(pts).query_pairs(link, output_type='ndarray')
    if len(pairs) == 0:
        return np.zeros(1, dtype=np.int64)
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(n, n))
    _, labels = connected_components(graph, directed=False)
    best = int(np.argmax(np.bincount(labels)))
    return np.nonzero(labels == best)[0]


def count_in_area(points_map: np.ndarray, area_mask: AreaMask,
                  use_largest_cluster: bool = True,
                  link: float = 0.10) -> Tuple[int, np.ndarray]:
    """Count map-frame points inside P'. Returns (count, inside_points)."""
    pts = np.asarray(points_map, dtype=float).reshape(-1, 2)
    inside = pts[area_mask.contains(pts)]
    if use_largest_cluster and len(inside) > 1:
        inside = inside[largest_cluster(inside, link)]
    return int(len(inside)), inside


def points_for_report(points: Optional[np.ndarray], max_points: int,
                      decimals: int = 2) -> List[List[float]]:
    """(N, 2) map-frame points -> at most `max_points` of them (evenly spaced), rounded, as
    JSON-ready [[x, y], ...] for the run result (the dashboard draws them)."""
    if points is None:
        return []
    pts = np.asarray(points, dtype=float).reshape(-1, 2)
    pts = pts[np.all(np.isfinite(pts), axis=1)]
    if len(pts) > max_points > 0:
        pts = pts[np.linspace(0, len(pts) - 1, max_points).astype(int)]
    return np.round(pts, decimals).tolist()


@dataclass
class _Frame:
    t: float
    count: int
    positive: bool
    points: Optional[np.ndarray]


class SlidingWindowFilter:
    """Temporal filter over per-frame counts (LiDAR points or depth voxels).

    decision(t):
      - "obstructed" once at least `window_s` has passed since start and, among the
        frames in [t - window_s, t] (at least `min_frames` of them), the fraction with
        count >= min_count is >= ratio. One dropped frame does not reset anything.
      - "clear" if `early_clear` and a full window has passed with no positive frame
        at all, or once `max_observe_s` has passed.
      - otherwise "pending".
    """

    def __init__(self, window_s: float = 3.0, ratio: float = 0.8, min_count: int = 5,
                 max_observe_s: float = 8.0, min_frames: int = 3, early_clear: bool = True):
        self.window_s = float(window_s)
        self.ratio = float(ratio)
        self.min_count = int(min_count)
        self.max_observe_s = max(float(max_observe_s), self.window_s)
        self.min_frames = max(1, int(min_frames))
        self.early_clear = bool(early_clear)
        self.t0: Optional[float] = None
        self.frames: List[_Frame] = []

    def start(self, t0: float) -> None:
        self.t0 = float(t0)
        self.frames = []

    def update(self, t: float, count: int, points: Optional[np.ndarray] = None) -> None:
        if self.t0 is None:
            self.t0 = float(t)
        positive = int(count) >= self.min_count
        pts = None
        if positive and points is not None and len(points):
            pts = np.array(points, dtype=float).reshape(len(points), -1)[:, :2]
        self.frames.append(_Frame(float(t), int(count), positive, pts))

    # ---- queries -------------------------------------------------------------------
    def window(self, t: float) -> List[_Frame]:
        lo = t - self.window_s
        return [f for f in self.frames if lo <= f.t <= t]

    def ratio_at(self, t: float) -> float:
        w = self.window(t)
        if not w:
            return 0.0
        return sum(1 for f in w if f.positive) / len(w)

    def peak_count(self, t: Optional[float] = None) -> int:
        frames = self.frames if t is None else self.window(t)
        return max((f.count for f in frames), default=0)

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def positive_count(self) -> int:
        return sum(1 for f in self.frames if f.positive)

    def decision(self, t: float) -> str:
        if self.t0 is None:
            return PENDING
        elapsed = t - self.t0
        if elapsed >= self.window_s:
            w = self.window(t)
            if len(w) >= self.min_frames:
                positives = sum(1 for f in w if f.positive)
                if positives / len(w) >= self.ratio:
                    return OBSTRUCTED
                if self.early_clear and self.positive_count == 0:
                    return CLEAR
        if elapsed >= self.max_observe_s:
            return CLEAR
        return PENDING

    def location(self, t: Optional[float] = None) -> Optional[Tuple[float, float]]:
        """Median of the in-area points of positive frames (in the window if `t` given)."""
        frames = self.frames if t is None else self.window(t)
        chunks = [f.points for f in frames if f.positive and f.points is not None]
        if not chunks:
            return None
        pts = np.vstack(chunks)
        med = np.median(pts, axis=0)
        return float(med[0]), float(med[1])
