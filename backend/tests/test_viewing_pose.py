import math

import numpy as np

from app.maps_object import Pose2D
from app.viewing_pose import (
    ViewingParams,
    calculate_checkpoint,
    evaluate_pose,
    order_checkpoints,
)
from conftest import make_grid

PARAMS = ViewingParams()
DOCK = Pose2D(x=-0.6, y=0.0, yaw=math.pi)  # docked against the left wall, facing it

# Safe area in front of the top wall (an exit door), 1.0 x 0.65 m.
EXIT_AREA = [[2.5, 4.2], [3.5, 4.2], [3.5, 4.85], [2.5, 4.85]]


def _angle_diff(a, b):
    return abs((a - b + math.pi) % (2 * math.pi) - math.pi)


def test_pose_in_front_of_exit(room):
    pose, diag = calculate_checkpoint(room, EXIT_AREA, 0.12, DOCK, PARAMS)
    assert pose is not None, diag.reasons
    assert diag.ok
    assert pose.y < 4.2 - PARAMS.robot_radius            # robot stands outside the area
    assert _angle_diff(pose.yaw, math.pi / 2) < 0.7       # roughly facing the wall
    assert diag.clearance >= PARAMS.required_clearance
    assert diag.fov_used_deg <= PARAMS.hfov_deg - 2 * PARAMS.fov_margin_deg
    assert diag.near_dist >= PARAMS.near_min
    assert diag.far_dist <= PARAMS.far_max
    assert diag.visible_fraction >= PARAMS.min_visible


def test_pillar_does_not_block_chosen_view():
    pillar = (2.8, 3.0, 3.2, 3.4)  # right in front of the area
    grid = make_grid([pillar])
    pose, diag = calculate_checkpoint(grid, EXIT_AREA, 0.12, DOCK, PARAMS)
    assert pose is not None, diag.reasons
    assert diag.visible_fraction >= PARAMS.min_visible
    # A pose straight below the pillar would look through it.
    straight_below = evaluate_pose(grid, EXIT_AREA, 0.12, Pose2D(x=3.0, y=2.4, yaw=math.pi / 2), DOCK)
    assert not straight_below.ok
    assert any("blocked" in r for r in straight_below.reasons)


def test_area_too_wide_has_no_pose(room):
    wide = [[-0.5, 4.2], [6.5, 4.2], [6.5, 4.85], [-0.5, 4.85]]
    pose, diag = calculate_checkpoint(room, wide, 0.12, DOCK, PARAMS)
    assert pose is None
    assert not diag.ok
    assert any("camera view" in r or "too far" in r for r in diag.reasons)


def test_manual_pose_in_wall_is_rejected(room):
    diag = evaluate_pose(room, EXIT_AREA, 0.12, Pose2D(x=3.0, y=4.95, yaw=-math.pi / 2), DOCK)
    assert not diag.ok
    assert any("too close to an obstacle" in r for r in diag.reasons)


def test_area_in_closed_room_is_unreachable():
    closed_room = [
        (4.0, 0.0, 6.9, 0.1),   # bottom wall
        (4.0, 3.0, 6.9, 3.1),   # top wall
        (4.0, 0.0, 4.1, 3.1),   # left wall, no door
    ]
    grid = make_grid(closed_room)
    area = [[5.8, 0.15], [6.8, 0.15], [6.8, 0.7], [5.8, 0.7]]
    pose, diag = calculate_checkpoint(grid, area, 0.12, DOCK, PARAMS)
    assert pose is None
    assert any("cannot be reached" in r for r in diag.reasons)


def test_dock_not_set_still_finds_pose_with_note(room):
    pose, diag = calculate_checkpoint(room, EXIT_AREA, 0.12, None, PARAMS)
    assert pose is not None and diag.ok
    assert any("dock pose not set" in r for r in diag.reasons)


def test_order_uses_path_length_not_straight_line():
    # A wall between the start and checkpoint A forces a long detour around its top end.
    wall = (1.0, -0.9, 1.2, 3.5)
    grid = make_grid([wall])
    dock = Pose2D(x=0.6, y=0.0, yaw=0.0)  # pre-dock pose is (0, 0)
    a = Pose2D(x=1.7, y=0.0, yaw=0.0)     # 1.7 m away in a straight line, ~8 m by path
    b = Pose2D(x=0.0, y=3.0, yaw=0.0)     # 3 m away either way
    assert order_checkpoints(grid, dock, [(1, a), (2, b)]) == [2, 1]


def test_order_keeps_checkpoints_without_pose_last(room):
    p = Pose2D(x=1.0, y=1.0, yaw=0.0)
    q = Pose2D(x=4.0, y=1.0, yaw=0.0)
    order = order_checkpoints(room, DOCK, [(5, None), (7, q), (9, p)])
    assert order == [9, 7, 5]


def test_visible_from_blocked_by_wall():
    grid = make_grid([(2.0, -0.9, 2.2, 4.9)])  # full-height wall
    vis = grid.visible_from((1.0, 1.0), np.array([[1.5, 1.0], [3.0, 1.0]]))
    assert vis.tolist() == [True, False]
