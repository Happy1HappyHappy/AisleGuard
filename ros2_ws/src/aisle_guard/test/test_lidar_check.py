"""LiDAR check on synthetic scans.

Scene (map frame): a safe area in front of an exit, x in [-0.75, 0.75], y in [1.0, 2.0];
the exit wall is at y = 2.0; side walls at x = +-1.5. The robot stands at (0, 0.2)
facing +y (the viewing pose). Scans are ray-cast against segments at 10 Hz.
"""
import math

import numpy as np
import pytest

from aisle_guard.area_mask import AreaMask, StaticMap
from aisle_guard.geometry import pose2d_matrix
from aisle_guard.lidar_check import (CLEAR, OBSTRUCTED, PENDING, SlidingWindowFilter,
                                     count_in_area, largest_cluster, scan_to_points,
                                     transform_points_2d)

AREA = [[-0.75, 1.0], [0.75, 1.0], [0.75, 2.0], [-0.75, 2.0]]
WALLS = [((-3.0, 2.0), (3.0, 2.0)), ((-1.5, -1.0), (-1.5, 2.0)), ((1.5, -1.0), (1.5, 2.0))]
ROBOT = (0.0, 0.2, math.pi / 2)
N_BEAMS = 720
RATE = 10.0


def box(cx, cy, size=0.3):
    h = size / 2
    c = [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]
    return [(c[i], c[(i + 1) % 4]) for i in range(4)]


def simulate_scan(pose, segments, n=N_BEAMS, max_range=12.0):
    """Ranges of a 360° scan from `pose` = (x, y, yaw), angle_min = -pi."""
    x, y, yaw = pose
    angle_min, inc = -math.pi, 2 * math.pi / n
    ang = yaw + angle_min + np.arange(n) * inc
    d = np.column_stack((np.cos(ang), np.sin(ang)))
    o = np.array([x, y])
    ranges = np.full(n, np.inf)
    for a, b in segments:
        a, b = np.asarray(a, float), np.asarray(b, float)
        e = b - a
        w = a - o
        denom = d[:, 0] * e[1] - d[:, 1] * e[0]
        with np.errstate(divide='ignore', invalid='ignore'):
            t = (w[0] * e[1] - w[1] * e[0]) / denom
            s = (w[0] * d[:, 1] - w[1] * d[:, 0]) / denom
        hit = (np.abs(denom) > 1e-12) & (t > 0) & (s >= 0) & (s <= 1)
        ranges = np.where(hit & (t < ranges), t, ranges)
    ranges[ranges > max_range] = np.inf
    return ranges, angle_min, inc


def frame_count(mask, segments, jitter=0.0, rng=None, use_cluster=True):
    """Count points in P' for one frame, with the localization pose jittered."""
    ranges, amin, inc = simulate_scan(ROBOT, segments)
    pts = scan_to_points(ranges, amin, inc, 0.15, 12.0)
    x, y, yaw = ROBOT
    if jitter and rng is not None:
        x += rng.uniform(-jitter, jitter)
        y += rng.uniform(-jitter, jitter)
    T = pose2d_matrix(x, y, yaw)
    return count_in_area(transform_points_2d(pts, T), mask, use_cluster)


def run(mask, scene_at, seconds=8.0, jitter=0.0, seed=0, drop=()):
    """Feed frames to a filter; return (filter, {t: decision})."""
    rng = np.random.default_rng(seed)
    filt = SlidingWindowFilter(window_s=3.0, ratio=0.8, min_count=5, max_observe_s=8.0)
    filt.start(0.0)
    decisions = {}
    n = int(round(seconds * RATE))
    for k in range(n + 1):
        t = k / RATE
        if k in drop:
            filt.update(t, 0)
        else:
            count, pts = frame_count(mask, scene_at(t), jitter, rng)
            filt.update(t, count, pts)
        decisions[k] = filt.decision(t)
        if decisions[k] != PENDING:
            break
    return filt, decisions


def wall_static_map():
    res, x0, y0, h, w = 0.05, -3.0, -1.0, 100, 120
    data = np.zeros((h, w), dtype=np.int16)
    ys = y0 + (np.arange(h) + 0.5) * res
    xs = x0 + (np.arange(w) + 0.5) * res
    data[(ys >= 2.0) & (ys <= 2.1), :] = 100
    data[:, (np.abs(np.abs(xs) - 1.5) < 0.05)] = 100
    return StaticMap(data, res, x0, y0)


def test_scan_to_points_drops_invalid_readings():
    ranges = [1.0, float('inf'), float('nan'), 0.05, 20.0, 2.0]
    pts = scan_to_points(ranges, 0.0, math.pi / 2, 0.1, 12.0)
    assert len(pts) == 2
    assert pts[0] == pytest.approx([1.0, 0.0])


@pytest.mark.parametrize('jitter', [0.05, 0.08])
@pytest.mark.parametrize('use_map', [False, True])
def test_walls_only_is_clear_with_localization_jitter(jitter, use_map):
    mask = AreaMask(AREA, margin=0.12, static_map=wall_static_map() if use_map else None)
    filt, decisions = run(mask, lambda t: WALLS, jitter=jitter)
    last = max(decisions)
    assert decisions[last] == CLEAR
    assert last / RATE == pytest.approx(3.0)  # early clear after one full window
    assert filt.positive_count == 0


def test_box_is_obstructed_after_window_and_located():
    mask = AreaMask(AREA, margin=0.12)
    scene = WALLS + box(0.0, 1.5)
    filt, decisions = run(mask, lambda t: scene, jitter=0.05)
    last = max(decisions)
    assert decisions[last] == OBSTRUCTED
    assert last / RATE == pytest.approx(3.0)
    assert all(d == PENDING for k, d in decisions.items() if k < last)
    loc = filt.location(last / RATE)
    assert math.hypot(loc[0] - 0.0, loc[1] - 1.5) < 0.3
    assert filt.peak_count() >= 15


def test_person_walking_through_is_clear():
    mask = AreaMask(AREA, margin=0.12)

    def scene(t):
        if 1.0 <= t <= 3.5:
            return WALLS + box(-1.5 + 1.2 * (t - 1.0), 1.5)
        return WALLS

    filt, decisions = run(mask, scene)
    last = max(decisions)
    assert decisions[last] == CLEAR
    assert last / RATE == pytest.approx(8.0)  # had positives, so no early clear
    assert 8 <= filt.positive_count <= 18  # about 1.3 s of 10 Hz frames
    assert max(filt.ratio_at(k / RATE) for k in range(30, 81)) < 0.8


def test_one_dropped_frame_does_not_reset():
    mask = AreaMask(AREA, margin=0.12)
    scene = WALLS + box(0.0, 1.5)
    _, decisions = run(mask, lambda t: scene, drop=(15,))
    last = max(decisions)
    assert decisions[last] == OBSTRUCTED
    assert last / RATE == pytest.approx(3.0)


def test_largest_cluster_ignores_scattered_noise():
    cluster = np.column_stack((np.linspace(0, 0.3, 12), np.zeros(12)))
    noise = np.array([[2.0, 2.0], [-1.0, 3.0], [4.0, -2.0]])
    pts = np.vstack((noise, cluster))
    idx = largest_cluster(pts, 0.10)
    assert len(idx) == 12
    assert set(idx.tolist()) == set(range(3, 15))


def test_filter_edge_cases():
    filt = SlidingWindowFilter(window_s=3.0, ratio=0.8, min_count=5, max_observe_s=8.0)
    assert filt.decision(10.0) == PENDING  # never started
    filt.start(0.0)
    assert filt.decision(9.0) == CLEAR  # no frames at all: clear only at max_observe
    assert filt.frame_count == 0
    assert filt.location() is None


def test_points_for_report():
    from aisle_guard.lidar_check import points_for_report
    assert points_for_report(None, 10) == []
    pts = np.column_stack((np.linspace(0, 1, 1000), np.full(1000, 2.0)))
    pts[5] = [np.nan, 1.0]
    out = points_for_report(pts, 50)
    assert len(out) == 50 and out[0] == [0.0, 2.0] and out[-1] == [1.0, 2.0]
    assert points_for_report(np.array([[1.23456, -0.0049]]), 10) == [[1.23, -0.0]]
