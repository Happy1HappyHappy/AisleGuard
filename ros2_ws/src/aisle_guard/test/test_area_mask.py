import numpy as np
import pytest

from aisle_guard.area_mask import AreaMask, StaticMap

SQUARE = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]


def wall_map(y_lo=1.0, y_hi=1.1, res=0.05, x0=-1.0, y0=-1.0, size=(80, 80)):
    """Occupancy grid (row-major, row 0 at origin y) with a horizontal wall band."""
    h, w = size
    data = np.zeros((h, w), dtype=np.int16)
    ys = y0 + (np.arange(h) + 0.5) * res
    data[(ys >= y_lo) & (ys <= y_hi), :] = 100
    return StaticMap(data, res, x0, y0)


def test_margin_erodes_the_polygon():
    mask = AreaMask(SQUARE, margin=0.12, cell=0.02)
    inside = mask.contains(np.array([[0.5, 0.5], [0.2, 0.5], [0.5, 0.8]]))
    assert inside.all()
    near_edge = mask.contains(np.array([[0.05, 0.5], [0.5, 0.95], [0.10, 0.10]]))
    assert not near_edge.any()
    assert not mask.contains(np.array([[1.5, 0.5], [-0.5, -0.5]])).any()
    assert mask.area_m2 == pytest.approx((1 - 2 * 0.12) ** 2, rel=0.1)


def test_zero_margin_keeps_the_polygon():
    mask = AreaMask(SQUARE, margin=0.0, cell=0.02)
    assert mask.contains(np.array([[0.03, 0.5]]))[0]


def test_too_large_margin_gives_empty_area():
    assert AreaMask(SQUARE, margin=0.6, cell=0.02).is_empty


def test_static_obstacles_are_subtracted():
    # Polygon drawn 0.3 m into a wall that starts at y = 1.0.
    poly = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.3], [0.0, 1.3]]
    without_map = AreaMask(poly, margin=0.12, cell=0.02)
    with_map = AreaMask(poly, margin=0.12, cell=0.02, static_map=wall_map())
    wall_points = np.array([[0.5, 0.95], [0.5, 1.05], [0.5, 1.12]])
    assert without_map.contains(wall_points).all()
    assert not with_map.contains(wall_points).any()
    assert with_map.contains(np.array([[0.5, 0.5]]))[0]


def test_static_map_from_message_fields():
    data = np.zeros((10, 20), dtype=np.int8)
    data[5, 7] = 100
    sm = StaticMap.from_msg_fields(20, 10, 0.1, 0.0, 0.0, 0.0, data.tobytes())
    assert sm.occupied[5, 7]
    d = sm.distance_to_obstacle(np.array([[0.75, 0.55], [0.75, 0.85], [5.0, 5.0]]))
    assert d[0] == pytest.approx(0.0)
    assert d[1] == pytest.approx(0.3)
    assert np.isinf(d[2])


def test_bad_polygon_raises():
    with pytest.raises(ValueError):
        AreaMask([[0, 0], [1, 1]])
