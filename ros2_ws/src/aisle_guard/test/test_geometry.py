import math

import numpy as np
import pytest

from aisle_guard.geometry import (apply_transform, apply_transform_2d, invert_transform,
                                  matrix_to_pose2d, normalize_angle, offset_pose,
                                  points_in_polygon, polygon_area, polygon_centroid,
                                  pose2d_matrix, quaternion_to_matrix, quaternion_to_yaw,
                                  transform_matrix, yaw_to_quaternion)


@pytest.mark.parametrize('yaw', [0.0, 0.3, -1.2, math.pi / 2, 3.0, -3.0])
def test_yaw_quaternion_round_trip(yaw):
    q = yaw_to_quaternion(yaw)
    assert quaternion_to_yaw(*q) == pytest.approx(normalize_angle(yaw), abs=1e-12)
    R = quaternion_to_matrix(*q)
    assert R @ np.array([1.0, 0, 0]) == pytest.approx([math.cos(yaw), math.sin(yaw), 0])


def test_transform_and_inverse():
    q = yaw_to_quaternion(0.7)
    T = transform_matrix((1.0, -2.0, 0.5), q)
    pts = np.array([[0.0, 0.0, 0.0], [1.0, 2.0, 3.0]])
    back = apply_transform(invert_transform(T), apply_transform(T, pts))
    assert back == pytest.approx(pts)
    assert (T @ invert_transform(T)) == pytest.approx(np.eye(4))


def test_pose2d_matrix_and_2d_points():
    T = pose2d_matrix(1.0, 2.0, math.pi / 2)
    out = apply_transform_2d(T, np.array([[1.0, 0.0]]))
    assert out[0] == pytest.approx([1.0, 3.0])
    assert matrix_to_pose2d(T) == pytest.approx((1.0, 2.0, math.pi / 2))


def test_points_in_square_and_concave_polygon():
    square = [[0, 0], [1, 0], [1, 1], [0, 1]]
    pts = np.array([[0.5, 0.5], [1.5, 0.5], [-0.1, 0.2], [0.99, 0.01]])
    assert points_in_polygon(pts, square).tolist() == [True, False, False, True]

    ell = [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]]  # L shape
    pts = np.array([[0.5, 1.5], [1.5, 1.5], [1.5, 0.5]])
    assert points_in_polygon(pts, ell).tolist() == [True, False, True]


def test_polygon_area_centroid_and_offset():
    square = [[0, 0], [2, 0], [2, 2], [0, 2]]
    assert polygon_area(square) == pytest.approx(4.0)
    assert polygon_centroid(square) == pytest.approx((1.0, 1.0))
    assert offset_pose(0, 0, math.pi, 0.5) == pytest.approx((-0.5, 0.0, math.pi))
