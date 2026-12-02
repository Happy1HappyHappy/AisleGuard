"""Geometry helpers shared by the checks. No ROS imports.

Conventions: 4x4 homogeneous matrices, quaternions as (x, y, z, w), angles in radians.
`T_a_b` maps points expressed in frame b into frame a.
"""
from __future__ import annotations

import math
from typing import Sequence, Tuple

import numpy as np


def normalize_angle(angle: float) -> float:
    """Wrap an angle to (-pi, pi]."""
    return math.atan2(math.sin(angle), math.cos(angle))


def yaw_to_quaternion(yaw: float) -> Tuple[float, float, float, float]:
    """Quaternion (x, y, z, w) for a rotation of `yaw` about +z."""
    half = 0.5 * yaw
    return (0.0, 0.0, math.sin(half), math.cos(half))


def quaternion_to_yaw(x: float, y: float, z: float, w: float) -> float:
    """Yaw (rotation about +z) of a quaternion."""
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def quaternion_to_matrix(x: float, y: float, z: float, w: float) -> np.ndarray:
    """3x3 rotation matrix of a (not necessarily normalized) quaternion."""
    n = x * x + y * y + z * z + w * w
    if n < 1e-12:
        return np.eye(3)
    s = 2.0 / n
    xx, yy, zz = x * x * s, y * y * s, z * z * s
    xy, xz, yz = x * y * s, x * z * s, y * z * s
    wx, wy, wz = w * x * s, w * y * s, w * z * s
    return np.array([
        [1.0 - (yy + zz), xy - wz, xz + wy],
        [xy + wz, 1.0 - (xx + zz), yz - wx],
        [xz - wy, yz + wx, 1.0 - (xx + yy)],
    ])


def transform_matrix(translation: Sequence[float], quaternion: Sequence[float]) -> np.ndarray:
    """4x4 transform from a translation (x, y, z) and a quaternion (x, y, z, w)."""
    T = np.eye(4)
    T[:3, :3] = quaternion_to_matrix(*quaternion)
    T[:3, 3] = np.asarray(translation, dtype=float)
    return T


def pose2d_matrix(x: float, y: float, yaw: float) -> np.ndarray:
    """4x4 transform of a planar pose (z = 0)."""
    c, s = math.cos(yaw), math.sin(yaw)
    T = np.eye(4)
    T[0, 0], T[0, 1], T[1, 0], T[1, 1] = c, -s, s, c
    T[0, 3], T[1, 3] = x, y
    return T


def matrix_to_pose2d(T: np.ndarray) -> Tuple[float, float, float]:
    """(x, y, yaw) of a 4x4 transform, ignoring roll and pitch."""
    return float(T[0, 3]), float(T[1, 3]), math.atan2(T[1, 0], T[0, 0])


def invert_transform(T: np.ndarray) -> np.ndarray:
    """Inverse of a rigid 4x4 transform."""
    R = T[:3, :3]
    t = T[:3, 3]
    inv = np.eye(4)
    inv[:3, :3] = R.T
    inv[:3, 3] = -R.T @ t
    return inv


def apply_transform(T: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Apply a 4x4 transform to (N, 3) points."""
    pts = np.asarray(points, dtype=float).reshape(-1, 3)
    return pts @ T[:3, :3].T + T[:3, 3]


def apply_transform_2d(T: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Apply a 4x4 transform to (N, 2) points lying in z = 0; returns (N, 2)."""
    pts = np.asarray(points, dtype=float).reshape(-1, 2)
    return pts @ T[:2, :2].T + T[:2, 3]


def points_in_polygon(points: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    """Vectorized even-odd point-in-polygon test.

    points: (N, 2); polygon: (M, 2) vertices, not closed. Returns a bool array (N,).
    Points exactly on an edge may fall on either side.
    """
    pts = np.asarray(points, dtype=float).reshape(-1, 2)
    poly = np.asarray(polygon, dtype=float).reshape(-1, 2)
    inside = np.zeros(len(pts), dtype=bool)
    if len(poly) < 3 or len(pts) == 0:
        return inside
    px, py = pts[:, 0], pts[:, 1]
    xj, yj = poly[-1]
    for xi, yi in poly:
        crosses = (yi > py) != (yj > py)
        if np.any(crosses):
            idx = np.nonzero(crosses)[0]
            # yi != yj wherever `crosses` is true, so the division is safe.
            x_cross = xi + (py[idx] - yi) * (xj - xi) / (yj - yi)
            flip = idx[px[idx] < x_cross]
            inside[flip] = ~inside[flip]
        xj, yj = xi, yi
    return inside


def polygon_area(polygon: np.ndarray) -> float:
    """Unsigned area of a simple polygon (shoelace formula)."""
    poly = np.asarray(polygon, dtype=float).reshape(-1, 2)
    if len(poly) < 3:
        return 0.0
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def polygon_centroid(polygon: np.ndarray) -> Tuple[float, float]:
    """Area centroid of a simple polygon (vertex mean for degenerate polygons)."""
    poly = np.asarray(polygon, dtype=float).reshape(-1, 2)
    x, y = poly[:, 0], poly[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    cross = x * y1 - x1 * y
    a = 0.5 * float(cross.sum())
    if abs(a) < 1e-12:
        return float(x.mean()), float(y.mean())
    cx = float(((x + x1) * cross).sum()) / (6.0 * a)
    cy = float(((y + y1) * cross).sum()) / (6.0 * a)
    return cx, cy


def offset_pose(x: float, y: float, yaw: float, forward: float) -> Tuple[float, float, float]:
    """Move a planar pose `forward` meters along its heading (negative = backwards)."""
    return x + forward * math.cos(yaw), y + forward * math.sin(yaw), yaw
