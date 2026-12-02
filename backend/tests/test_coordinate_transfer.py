import math

import numpy as np
import pytest

from app.coordinate_transfer import MapGeometry
from app.map_io import MapYaml, classify_cells, load_map_image, parse_map_yaml


GEO = MapGeometry(resolution=0.05, origin_x=-1.0, origin_y=-2.0, origin_yaw=0.0, width=100, height=80)


def test_bottom_left_corner_is_origin():
    assert GEO.image_to_world(0, 80) == pytest.approx((-1.0, -2.0))


def test_image_top_is_high_y():
    # Row 0 is the top of the image, which is the largest y in the map frame.
    assert GEO.image_to_world(0, 0) == pytest.approx((-1.0, 2.0))


def test_cell_center():
    assert GEO.cell_to_world(0, 79) == pytest.approx((-0.975, -1.975))


def test_round_trip_arrays():
    rng = np.random.default_rng(0)
    u = rng.uniform(0, 100, 50)
    v = rng.uniform(0, 80, 50)
    x, y = GEO.image_to_world(u, v)
    u2, v2 = GEO.world_to_image(x, y)
    assert np.allclose(u, u2) and np.allclose(v, v2)


def test_origin_yaw_rotates_map():
    geo = MapGeometry(0.05, 1.0, 2.0, math.pi / 2, 100, 80)
    # 10 pixels right on the bottom row is 0.5 m along the map's rotated x axis = +y.
    assert geo.image_to_world(10, 80) == pytest.approx((1.0, 2.5))
    assert geo.world_to_image(*geo.image_to_world(33.3, 12.7)) == pytest.approx((33.3, 12.7))


@pytest.mark.parametrize("origin_yaw", [0.0, 0.7, -2.0])
@pytest.mark.parametrize("yaw", [0.0, 1.0, math.pi, -2.5])
def test_screen_angle_matches_point_conversion(origin_yaw, yaw):
    geo = MapGeometry(0.05, 1.0, 2.0, origin_yaw, 100, 80)
    x0, y0 = 1.5, 2.5
    u0, v0 = geo.world_to_image(x0, y0)
    u1, v1 = geo.world_to_image(x0 + 0.1 * math.cos(yaw), y0 + 0.1 * math.sin(yaw))
    expected = math.atan2(v1 - v0, u1 - u0)
    diff = (geo.yaw_to_screen_angle(yaw) - expected + math.pi) % (2 * math.pi) - math.pi
    assert abs(diff) < 1e-9


def test_world_to_cell_floor():
    col, row = GEO.world_to_cell(-0.999, -1.999)
    assert (int(col), int(row)) == (0, 79)


def test_parse_yaml_defaults_and_errors():
    meta = parse_map_yaml("image: map.pgm\nresolution: 0.05\norigin: [-1.0, -2.0, 0.0]\n")
    assert meta == MapYaml(image="map.pgm", resolution=0.05, origin=(-1.0, -2.0, 0.0))
    with pytest.raises(ValueError):
        parse_map_yaml("image: map.pgm\norigin: [0, 0, 0]\n")
    with pytest.raises(ValueError):
        parse_map_yaml("resolution: -1\norigin: [0, 0, 0]\n")


def test_unknown_gray_is_unknown_even_with_nav2_thresholds():
    # nav2 map_saver: free 254, occupied 0, unknown 205, free_thresh 0.25.
    header = b"P5\n3 2\n255\n"
    image = load_map_image(header + bytes([254, 0, 205] * 2))
    pixels = np.asarray(image)
    occupied, free = classify_cells(pixels, MapYaml(image="", resolution=0.05, origin=(0, 0, 0)))
    assert free.tolist() == [[True, False, False]] * 2
    assert occupied.tolist() == [[False, True, False]] * 2
