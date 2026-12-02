"""Check the marked dock pose against the LiDAR before leaving the dock. No ROS imports.

The dock pose comes from a person clicking on the map, so it can be off. While the robot
sits on the dock, its scan should line up with the map's walls when placed at that pose.
We search the poses around it for the one where the scan fits the walls best:

    best fit is close to the marked pose          -> "ok"
    best fit is elsewhere in the search window    -> "corrected": localize there, and
                                                     report it so the dashboard can offer it
    nothing in the window fits (or two places fit) -> "failed": don't undock, report why

Scoring a pose: transform the scan into the map frame and look up each point's distance to
the nearest occupied map cell (StaticMap's distance field). A point within `hit_dist` of a
wall is a hit; the score is the mean of exp(-d² / 2σ²), and the hit fraction decides.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import numpy as np

from aisle_guard.area_mask import StaticMap

OK = 'ok'
CORRECTED = 'corrected'
FAILED = 'failed'


@dataclass
class DockCheckParams:
    search_xy: float = 0.5          # m: half-width of the search window
    search_yaw_deg: float = 20.0    # ±degrees
    coarse_xy: float = 0.05
    coarse_yaw_deg: float = 2.0
    fine_xy: float = 0.01
    fine_yaw_deg: float = 0.5
    hit_dist: float = 0.10          # m: a scan point this close to a wall is a hit
    sigma: float = 0.05
    min_points: int = 30            # usable scan points needed to judge at all
    max_points: int = 360           # scan points used (evenly subsampled)
    min_match: float = 0.55         # hit fraction the best pose needs
    ok_xy: float = 0.10             # within this of the marked pose: nothing to fix
    ok_yaw_deg: float = 5.0
    ambiguity_dist: float = 0.25    # another pose this far away ...
    ambiguity_margin: float = 0.03  # ... scoring this close to the best: can't tell


@dataclass
class DockCheckResult:
    status: str
    marked: Dict[str, float]
    measured: Optional[Dict[str, float]]
    offset_m: Optional[float]
    offset_deg: Optional[float]
    match: float
    match_at_marked: float
    points: int
    message: str

    def as_detail(self) -> Dict[str, Any]:
        """The `dock_check` object reported in /patrol/status (docs/interfaces.md §1.2)."""
        r = lambda v, n=3: None if v is None else round(float(v), n)  # noqa: E731
        return {
            'status': self.status,
            'marked': {k: r(v, 4) for k, v in self.marked.items()},
            'measured': None if self.measured is None else {k: r(v, 4) for k, v in self.measured.items()},
            'offset_m': r(self.offset_m),
            'offset_deg': r(self.offset_deg, 1),
            'match': r(self.match),
            'match_at_marked': r(self.match_at_marked),
            'points': int(self.points),
            'message': self.message,
        }


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def scan_in_base(points_laser: np.ndarray, laser_in_base: Tuple[float, float, float]) -> np.ndarray:
    """(N, 2) laser-frame points -> robot base frame."""
    lx, ly, lyaw = laser_in_base
    c, s = math.cos(lyaw), math.sin(lyaw)
    p = np.asarray(points_laser, dtype=float).reshape(-1, 2)
    return np.column_stack((c * p[:, 0] - s * p[:, 1] + lx, s * p[:, 0] + c * p[:, 1] + ly))


def _scores(static_map: StaticMap, pts_base: np.ndarray, xs: np.ndarray, ys: np.ndarray,
            yaws: np.ndarray, p: DockCheckParams) -> np.ndarray:
    """(len(yaws), len(xs), len(ys), 2) array of [soft score, hit fraction] per pose."""
    out = np.zeros((len(yaws), len(xs), len(ys), 2))
    gx, gy = np.meshgrid(xs, ys, indexing='ij')
    offsets = np.column_stack((gx.ravel(), gy.ravel()))  # (P, 2)
    n = len(pts_base)
    for k, yaw in enumerate(yaws):
        c, s = math.cos(yaw), math.sin(yaw)
        rot = np.column_stack((c * pts_base[:, 0] - s * pts_base[:, 1], s * pts_base[:, 0] + c * pts_base[:, 1]))
        world = (rot[None, :, :] + offsets[:, None, :]).reshape(-1, 2)
        d = np.minimum(static_map.distance_to_obstacle(world), 10.0).reshape(len(offsets), n)
        soft = np.exp(-(d * d) / (2 * p.sigma * p.sigma)).mean(axis=1)
        hits = (d <= p.hit_dist).mean(axis=1)
        out[k, :, :, 0] = soft.reshape(len(xs), len(ys))
        out[k, :, :, 1] = hits.reshape(len(xs), len(ys))
    return out


def score_pose(static_map: StaticMap, pts_base: np.ndarray, pose: Dict[str, float],
               params: DockCheckParams = DockCheckParams()) -> Tuple[float, float]:
    """(soft score, hit fraction) of the scan placed at one pose."""
    s = _scores(static_map, pts_base, np.array([pose['x']]), np.array([pose['y']]),
                np.array([pose['yaw']]), params)
    return float(s[0, 0, 0, 0]), float(s[0, 0, 0, 1])


def check_dock(static_map: StaticMap, points_laser: np.ndarray,
               laser_in_base: Tuple[float, float, float], marked: Dict[str, float],
               params: DockCheckParams = DockCheckParams()) -> DockCheckResult:
    p = params
    marked = {'x': float(marked['x']), 'y': float(marked['y']), 'yaw': float(marked['yaw'])}
    pts = scan_in_base(points_laser, laser_in_base)
    if len(pts) > p.max_points:
        pts = pts[np.linspace(0, len(pts) - 1, p.max_points).astype(int)]
    if len(pts) < p.min_points:
        return DockCheckResult(FAILED, marked, None, None, None, 0.0, 0.0, len(pts),
                               f'only {len(pts)} usable LiDAR points: cannot check the dock pose')

    _, at_marked = score_pose(static_map, pts, marked, p)

    # Coarse search over the whole window.
    span = np.arange(-p.search_xy, p.search_xy + 1e-9, p.coarse_xy)
    dyaws = np.radians(np.arange(-p.search_yaw_deg, p.search_yaw_deg + 1e-9, p.coarse_yaw_deg))
    coarse = _scores(static_map, pts, marked['x'] + span, marked['y'] + span, marked['yaw'] + dyaws, p)
    k, i, j = np.unravel_index(np.argmax(coarse[..., 0]), coarse.shape[:3])
    best_soft = coarse[k, i, j, 0]

    # Another, distinct place that fits almost as well means the surroundings look alike.
    gx, gy = np.meshgrid(span, span, indexing='ij')
    far = np.hypot(gx - span[i], gy - span[j]) > p.ambiguity_dist
    rival = coarse[..., 0][:, far].max() if far.any() else 0.0
    on_edge = (i in (0, len(span) - 1) or j in (0, len(span) - 1) or k in (0, len(dyaws) - 1))

    # Fine search around the best coarse pose.
    fx = marked['x'] + span[i] + np.arange(-p.coarse_xy, p.coarse_xy + 1e-9, p.fine_xy)
    fy = marked['y'] + span[j] + np.arange(-p.coarse_xy, p.coarse_xy + 1e-9, p.fine_xy)
    fyaw = marked['yaw'] + dyaws[k] + np.radians(np.arange(-p.coarse_yaw_deg, p.coarse_yaw_deg + 1e-9, p.fine_yaw_deg))
    fine = _scores(static_map, pts, fx, fy, fyaw, p)
    fk, fi, fj = np.unravel_index(np.argmax(fine[..., 0]), fine.shape[:3])
    measured = {'x': float(fx[fi]), 'y': float(fy[fj]), 'yaw': float(_wrap(fyaw[fk]))}
    match = float(fine[fk, fi, fj, 1])
    offset = math.hypot(measured['x'] - marked['x'], measured['y'] - marked['y'])
    dyaw = math.degrees(abs(_wrap(measured['yaw'] - marked['yaw'])))

    window = f'{p.search_xy:.1f} m / {p.search_yaw_deg:.0f}°'
    if match < p.min_match or on_edge:
        return DockCheckResult(
            FAILED, marked, None, None, None, match, at_marked, len(pts),
            f'the LiDAR scan does not match the map near the marked dock (best fit {match:.0%} '
            f'within {window}); the dock is probably marked further off than that, or the map '
            'is out of date. Fix the dock pose on the map and start again.')
    if rival >= best_soft - p.ambiguity_margin:
        return DockCheckResult(
            FAILED, marked, None, None, None, match, at_marked, len(pts),
            'the surroundings of the dock fit the map in more than one place, so the dock pose '
            'cannot be confirmed; mark it more carefully and start again')
    if offset <= p.ok_xy and dyaw <= p.ok_yaw_deg:
        return DockCheckResult(OK, marked, measured, offset, dyaw, match, at_marked, len(pts),
                               f'dock pose confirmed (off by {offset:.2f} m, {dyaw:.1f}°)')
    return DockCheckResult(
        CORRECTED, marked, measured, offset, dyaw, match, at_marked, len(pts),
        f'the marked dock is {offset:.2f} m and {dyaw:.1f}° from where the robot really is; '
        'using the measured pose for this run')


def pose_from_matrix(T: np.ndarray) -> Tuple[float, float, float]:
    """(x, y, yaw) of a 4x4 (or 3x3) homogeneous transform."""
    M = np.asarray(T, dtype=float)
    if M.shape == (4, 4):
        return float(M[0, 3]), float(M[1, 3]), math.atan2(M[1, 0], M[0, 0])
    return float(M[0, 2]), float(M[1, 2]), math.atan2(M[1, 0], M[0, 0])
