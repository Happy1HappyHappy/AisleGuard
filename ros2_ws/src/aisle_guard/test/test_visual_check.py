"""Depth check on synthetic depth images.

A pinhole camera (640x400, fx = fy = 450) sits 0.25 m above the floor at the map origin,
looking along +x and pitched 20° down. Depth images are ray-cast against the floor
(z = 0) and axis-aligned boxes.
"""
import math

import numpy as np
import pytest

from aisle_guard.area_mask import AreaMask
from aisle_guard.geometry import apply_transform, invert_transform
from aisle_guard.visual_check import (DepthProcessor, backproject, decode_color,
                                      decode_depth, detect_in_area, draw_overlay,
                                      encode_jpeg, fit_floor_plane, intrinsics_from_k,
                                      project_to_image, remove_flying_pixels, voxel_count)

W, H = 640, 400
K = (450.0, 450.0, 320.0, 200.0)
CAM_HEIGHT = 0.25


def camera_T(pitch_deg, height=CAM_HEIGHT):
    """T_map_cam for the optical frame (x right, y down, z forward)."""
    p = math.radians(pitch_deg)
    z_opt = np.array([math.cos(p), 0.0, -math.sin(p)])
    x_opt = np.array([0.0, -1.0, 0.0])
    y_opt = np.cross(z_opt, x_opt)
    T = np.eye(4)
    T[:3, :3] = np.column_stack((x_opt, y_opt, z_opt))
    T[:3, 3] = (0.0, 0.0, height)
    return T


def render(T, boxes=(), max_range=10.0):
    fx, fy, cx, cy = K
    u, v = np.meshgrid(np.arange(W, dtype=float), np.arange(H, dtype=float))
    dirs = np.stack(((u - cx) / fx, (v - cy) / fy, np.ones_like(u)), axis=-1)
    d = dirs @ T[:3, :3].T
    d = np.where(np.abs(d) < 1e-12, 1e-12, d)
    o = T[:3, 3]
    t = np.where(d[..., 2] < 0, -o[2] / d[..., 2], np.inf)
    for lo, hi in boxes:
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        t1 = (lo - o) / d
        t2 = (hi - o) / d
        tmin = np.max(np.minimum(t1, t2), axis=-1)
        tmax = np.min(np.maximum(t1, t2), axis=-1)
        hit = (tmax >= tmin) & (tmax > 0)
        tb = np.where(hit, np.where(tmin > 0, tmin, tmax), np.inf)
        t = np.minimum(t, tb)
    return np.where(np.isfinite(t) & (t < max_range), t, np.nan).astype(np.float32)


def processor(**kw):
    return DepthProcessor(rng=np.random.default_rng(1), **kw)


AREA_FAR = AreaMask([[1.5, -0.6], [3.0, -0.6], [3.0, 0.6], [1.5, 0.6]], margin=0.12)
AREA_ALL = AreaMask([[0.5, -0.6], [3.0, -0.6], [3.0, 0.6], [0.5, 0.6]], margin=0.12)


def test_decode_depth_16uc1_and_32fc1():
    mm = np.array([[0, 1000], [2500, 65535]], dtype='<u2')
    d = decode_depth(mm.tobytes(), 2, 2, '16UC1')
    assert np.isnan(d[0, 0])
    assert d[0, 1] == pytest.approx(1.0)
    assert d[1, 0] == pytest.approx(2.5)
    meters = np.array([[1.5, np.inf], [0.0, 2.0]], dtype='<f4')
    # a padded row (step > width * 4) must be handled
    padded = np.zeros((2, 3), dtype='<f4')
    padded[:, :2] = meters
    d = decode_depth(padded.tobytes(), 2, 2, '32FC1', step=12)
    assert d[0, 0] == pytest.approx(1.5)
    assert np.isnan(d[0, 1]) and np.isnan(d[1, 0])
    with pytest.raises(ValueError):
        decode_depth(b'\x00' * 8, 2, 2, 'rgb8')


def test_decode_color_bgr_to_rgb():
    bgr = np.array([[[10, 20, 30], [40, 50, 60]]], dtype=np.uint8)
    rgb = decode_color(bgr.tobytes(), 2, 1, 'bgr8')
    assert rgb[0, 0].tolist() == [30, 20, 10]
    mono = decode_color(bytes([7, 9]), 2, 1, 'mono8')
    assert mono.shape == (1, 2, 3) and mono[0, 1].tolist() == [9, 9, 9]


def test_intrinsics_rescale():
    k = [400.0, 0, 320.0, 0, 400.0, 240.0, 0, 0, 1]
    assert intrinsics_from_k(k, 640, 320, 480, 240) == pytest.approx((200, 200, 160, 120))


def test_flying_pixels_are_removed_but_edges_kept():
    d = np.full((20, 21), 1.0, dtype=np.float32)
    d[:, 11:] = 3.0
    d[:, 10] = 2.0  # flying pixels between foreground and background
    d[5, 5] = 1.5   # isolated spike
    out = remove_flying_pixels(d, 0.08)
    assert np.isnan(out[:, 10]).all()
    assert np.isnan(out[5, 5])
    assert np.isfinite(out[:, 9]).all() and np.isfinite(out[:, 11]).all()


def test_floor_gradient_is_not_flying():
    depth = render(camera_T(20.0))
    out = remove_flying_pixels(depth, 0.08)
    valid = np.isfinite(depth)
    removed = valid & ~np.isfinite(out)
    assert removed.sum() / valid.sum() < 0.01


def test_ransac_recovers_tilted_floor_and_rejects_walls():
    rng = np.random.default_rng(0)
    xy = rng.uniform(0, 3, size=(3000, 2))
    z = 0.017 * xy[:, 0] + rng.normal(0, 0.002, len(xy))  # ~1° tilt
    floor = np.column_stack((xy, z))
    clutter = np.column_stack((rng.uniform(0, 3, (1000, 2)), rng.uniform(0.02, 0.14, 1000)))
    plane = fit_floor_plane(np.vstack((floor, clutter)), reference_xy=(0, 0),
                            rng=np.random.default_rng(1))
    assert plane is not None
    assert plane.tilt_deg == pytest.approx(math.degrees(math.atan(0.017)), abs=0.3)
    assert np.abs(plane.height(floor)).mean() < 0.005

    wall = np.column_stack((np.full(2000, 2.0), rng.uniform(-1, 1, 2000),
                            rng.uniform(0, 0.15, 2000)))
    assert fit_floor_plane(wall, rng=np.random.default_rng(1)) is None


def test_tilt_error_false_alarm_is_removed_by_ransac():
    depth = render(camera_T(20.0))        # true pitch
    believed = camera_T(19.0)             # TF thinks the camera is 1° less tilted
    proc = processor()
    pts = proc.points_in_map(depth, K, believed)
    # Without a floor fit, the far floor rises ~5 cm at 3 m and looks like an obstacle.
    naive = detect_in_area(pts, AREA_FAR, None, fallback_h_min=0.04)
    assert naive.voxels > 6
    det = proc.process(depth, K, believed, AREA_FAR)
    assert det.floor_fit == 'ransac'
    assert det.voxels == 0


def test_10cm_tall_box_is_detected():
    T = camera_T(20.0)
    lo, hi = (1.40, -0.10, 0.0), (1.60, 0.10, 0.10)
    det = processor().process(render(T, [(lo, hi)]), K, T, AREA_ALL)
    assert det.floor_fit == 'ransac'
    assert det.voxels >= 6
    assert math.hypot(det.location[0] - 1.5, det.location[1]) < 0.15
    empty = processor().process(render(T), K, T, AREA_ALL)
    assert empty.voxels == 0


def test_voxel_count_tracks_size_not_distance():
    T = camera_T(20.0)

    def panel(x):  # 30 cm wide, 30 cm tall, 2 cm thick board facing the camera
        return ((x, -0.15, 0.0), (x + 0.02, 0.15, 0.30))

    near = processor().process(render(T, [panel(1.012)]), K, T, AREA_ALL)
    far = processor().process(render(T, [panel(2.512)]), K, T, AREA_ALL)
    assert near.points > 3 * far.points          # pixels fall off with distance squared
    assert far.voxels >= 0.7 * near.voxels        # but the voxel count barely changes
    assert near.voxels <= 1.3 * far.voxels


def test_voxel_count_min_points():
    pts = np.array([[0.01, 0.01, 0.01], [0.02, 0.02, 0.02], [0.30, 0.30, 0.30]])
    assert voxel_count(pts, 0.05, 1) == 2
    assert voxel_count(pts, 0.05, 2) == 1
    assert voxel_count(np.zeros((0, 3))) == 0


def test_backproject_round_trip_and_projection():
    T = camera_T(20.0)
    depth = render(T)
    pts = apply_transform(T, backproject(depth, K, stride=8, z_min=0.1, z_max=5.0))
    assert np.abs(pts[:, 2]).max() < 1e-4  # every pixel hits the floor
    target = np.array([[1.5, 0.0, 0.0]])
    uv, valid = project_to_image(target, invert_transform(T), K)
    assert valid[0]
    assert uv[0, 0] == pytest.approx(K[2], abs=1e-6)
    u, v = int(round(uv[0, 0])), int(round(uv[0, 1]))
    back = apply_transform(T, backproject(depth[v:v + 1, u:u + 1], (K[0], K[1], K[2] - u,
                                                                    K[3] - v), 1, 0.1, 5.0))
    assert np.linalg.norm(back[0] - target[0]) < 0.02


def test_overlay_and_jpeg():
    T = camera_T(20.0)
    rgb = np.zeros((H, W, 3), dtype=np.uint8)
    poly = [[1.2, -0.4], [2.0, -0.4], [2.0, 0.4], [1.2, 0.4]]
    out = draw_overlay(rgb, poly, invert_transform(T), K, location=(1.5, 0.0))
    assert out.shape == rgb.shape
    assert out.any() and not rgb.any()
    jpg = encode_jpeg(out)
    assert jpg[:2] == b'\xff\xd8'


def test_decode_compressed_roundtrip():
    from aisle_guard.visual_check import decode_compressed, encode_jpeg
    rgb = np.zeros((20, 30, 3), dtype=np.uint8)
    rgb[:, :15] = (255, 0, 0)
    out = decode_compressed(encode_jpeg(rgb, 95))
    assert out.shape == (20, 30, 3)
    assert out[10, 5, 0] > 200 and out[10, 5, 2] < 60      # left half stays red
    assert out[10, 25].max() < 60                           # right half stays black
