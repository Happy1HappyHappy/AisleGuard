"""Dock pose check against a simulated LiDAR scan."""
import math

import numpy as np
import pytest

from aisle_guard.area_mask import StaticMap
from aisle_guard.dock_check import CORRECTED, FAILED, OK, check_dock, pose_from_matrix

RES = 0.05
LASER_IN_BASE = (-0.04, 0.0, math.pi / 2)  # TurtleBot 4's RPLIDAR is mounted turned 90°


def room() -> StaticMap:
    """10 x 7 m room with walls, a pillar, a shelf and an alcove, so it isn't symmetric."""
    w, h = int(10 / RES), int(7 / RES)
    xs = (np.arange(w) + 0.5) * RES
    ys = (np.arange(h) + 0.5) * RES
    gx, gy = np.meshgrid(xs, ys)  # row index = y (OccupancyGrid layout)
    occ = np.zeros((h, w), dtype=bool)

    def box(x0, y0, x1, y1):
        occ[(gx >= x0) & (gx <= x1) & (gy >= y0) & (gy <= y1)] = True

    box(0, 0, 10, 0.1)
    box(0, 6.9, 10, 7)
    box(0, 0, 0.1, 7)
    box(9.9, 0, 10, 7)
    box(4.0, 0, 4.1, 3.0)          # partition
    box(6.5, 4.0, 7.0, 4.5)        # pillar
    box(0.1, 4.5, 0.8, 6.0)        # shelf against the left wall
    box(2.0, 6.4, 3.4, 6.9)        # alcove frame
    return StaticMap(np.where(occ, 100, 0), RES, 0.0, 0.0)


def simulate_scan(m: StaticMap, base, n=720, max_range=8.0, noise=0.0, seed=0):
    """Ray-march from the laser; return (N, 2) hit points in the laser frame."""
    rng = np.random.default_rng(seed)
    bx, by, byaw = base
    lx, ly, lyaw = LASER_IN_BASE
    ox = bx + math.cos(byaw) * lx - math.sin(byaw) * ly
    oy = by + math.sin(byaw) * lx + math.cos(byaw) * ly
    pts = []
    for a in np.linspace(-math.pi, math.pi, n, endpoint=False):
        world_a = byaw + lyaw + a
        for r in np.arange(0.15, max_range, RES / 2):
            x, y = ox + r * math.cos(world_a), oy + r * math.sin(world_a)
            col, row = int(x / RES), int(y / RES)
            if not (0 <= col < m.width and 0 <= row < m.height):
                break
            if m.occupied[row, col]:
                rr = r + rng.normal(0, noise)
                pts.append((rr * math.cos(a), rr * math.sin(a)))
                break
    return np.array(pts)


TRUE_DOCK = (0.45, 1.0, math.pi)  # docked against the left wall, facing it
MAP = room()
SCAN = simulate_scan(MAP, TRUE_DOCK, noise=0.01)


def marked(dx=0.0, dy=0.0, dyaw_deg=0.0):
    return {'x': TRUE_DOCK[0] + dx, 'y': TRUE_DOCK[1] + dy, 'yaw': TRUE_DOCK[2] + math.radians(dyaw_deg)}


def test_correct_dock_is_confirmed():
    r = check_dock(MAP, SCAN, LASER_IN_BASE, marked(0.03, -0.02, 1.5))
    assert r.status == OK, r.message
    assert r.match > 0.9
    assert math.hypot(r.measured['x'] - TRUE_DOCK[0], r.measured['y'] - TRUE_DOCK[1]) < 0.03


@pytest.mark.parametrize('dx,dy,dyaw', [(0.25, 0.1, 8.0), (-0.3, 0.35, -12.0), (0.0, 0.0, 15.0)])
def test_small_error_is_corrected(dx, dy, dyaw):
    r = check_dock(MAP, SCAN, LASER_IN_BASE, marked(dx, dy, dyaw))
    assert r.status == CORRECTED, r.message
    assert math.hypot(r.measured['x'] - TRUE_DOCK[0], r.measured['y'] - TRUE_DOCK[1]) < 0.04
    assert abs(math.degrees(r.measured['yaw'] - TRUE_DOCK[2] + math.pi) % 360 - 180) < 1.5
    assert r.match_at_marked < r.match
    d = r.as_detail()
    assert d['status'] == 'corrected' and d['offset_m'] == pytest.approx(math.hypot(dx, dy), abs=0.05)


@pytest.mark.parametrize('dx,dy,dyaw', [(1.5, 0.0, 0.0), (0.0, 2.5, 0.0), (0.2, 0.0, 60.0), (4.0, 3.0, 90.0)])
def test_large_error_fails(dx, dy, dyaw):
    r = check_dock(MAP, SCAN, LASER_IN_BASE, marked(dx, dy, dyaw))
    assert r.status == FAILED, r.message
    assert r.measured is None
    assert 'dock' in r.message


def test_too_few_points_fails():
    r = check_dock(MAP, SCAN[:10], LASER_IN_BASE, marked())
    assert r.status == FAILED and 'LiDAR points' in r.message


def test_symmetric_corridor_is_ambiguous():
    w, h = int(10 / RES), int(2 / RES)
    occ = np.zeros((h, w), dtype=bool)
    occ[:2, :] = occ[-2:, :] = True  # two long parallel walls, no ends in range
    corridor = StaticMap(np.where(occ, 100, 0), RES, 0.0, 0.0)
    pose = (5.0, 1.0, 0.0)
    scan = simulate_scan(corridor, pose, max_range=3.0)
    r = check_dock(corridor, scan, LASER_IN_BASE, {'x': 5.2, 'y': 1.0, 'yaw': 0.0})
    assert r.status == FAILED


def test_pose_from_matrix():
    c, s = math.cos(0.3), math.sin(0.3)
    T = np.array([[c, -s, 0, 1.0], [s, c, 0, 2.0], [0, 0, 1, 0], [0, 0, 0, 1]])
    assert pose_from_matrix(T) == pytest.approx((1.0, 2.0, 0.3))
