"""Depth-camera obstruction check and photo helpers. No ROS imports.

Per depth frame:
  decode -> drop flying pixels -> back-project (with stride) -> map frame
  -> fit the floor plane with RANSAC (fallback: map z with a higher h_min)
  -> keep points inside P' with height in [h_min, h_max]
  -> count occupied 5 cm voxels (voxel count tracks object size, not distance).

Photos: decode RGB, draw the safe area and the detected location by projecting map
points into the image, encode JPEG (cv2 if present, otherwise Pillow).
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field
from typing import Optional, Sequence, Tuple

import numpy as np

from aisle_guard.area_mask import AreaMask
from aisle_guard.geometry import apply_transform

try:  # python3-opencv on the robot; optional for local tests
    import cv2  # type: ignore
except ImportError:  # pragma: no cover - depends on environment
    cv2 = None

Intrinsics = Tuple[float, float, float, float]  # fx, fy, cx, cy


# --------------------------------------------------------------------------------------
# Decoding sensor_msgs/Image data without cv_bridge
# --------------------------------------------------------------------------------------
def _as_uint8(data) -> np.ndarray:
    if isinstance(data, np.ndarray):
        return data.astype(np.uint8, copy=False).ravel()
    try:
        return np.frombuffer(data, dtype=np.uint8)
    except (TypeError, ValueError):
        return np.asarray(data, dtype=np.uint8)


def _rows(data, height: int, row_bytes: int, step: Optional[int]) -> np.ndarray:
    buf = _as_uint8(data)
    step = int(step) if step else row_bytes
    if step < row_bytes or buf.size < height * step:
        raise ValueError('image buffer is smaller than height * step')
    return np.ascontiguousarray(buf[:height * step].reshape(height, step)[:, :row_bytes])


def decode_depth(data, width: int, height: int, encoding: str, step: Optional[int] = None,
                 is_bigendian: bool = False) -> np.ndarray:
    """Depth image -> float32 (H, W) meters; invalid pixels are NaN.

    Supports 16UC1 / mono16 (millimeters) and 32FC1 (meters).
    """
    enc = (encoding or '').lower()
    if enc in ('16uc1', 'mono16'):
        dtype = np.dtype('>u2' if is_bigendian else '<u2')
        scale = 0.001
    elif enc == '32fc1':
        dtype = np.dtype('>f4' if is_bigendian else '<f4')
        scale = 1.0
    else:
        raise ValueError(f'unsupported depth encoding: {encoding!r}')
    rows = _rows(data, height, width * dtype.itemsize, step)
    depth = rows.view(dtype).reshape(height, width).astype(np.float32) * np.float32(scale)
    depth[~np.isfinite(depth) | (depth <= 0)] = np.nan
    return depth


def decode_color(data, width: int, height: int, encoding: str,
                 step: Optional[int] = None) -> np.ndarray:
    """Color image -> uint8 (H, W, 3) RGB. Supports rgb8, bgr8, rgba8, bgra8, mono8."""
    enc = (encoding or '').lower()
    channels = {'rgb8': 3, 'bgr8': 3, 'rgba8': 4, 'bgra8': 4, 'mono8': 1, '8uc1': 1,
                '8uc3': 3}.get(enc)
    if channels is None:
        raise ValueError(f'unsupported color encoding: {encoding!r}')
    rows = _rows(data, height, width * channels, step)
    img = rows.reshape(height, width, channels)
    if channels == 1:
        return np.repeat(img, 3, axis=2)
    if enc in ('bgr8', '8uc3', 'bgra8'):
        img = img[:, :, 2::-1] if channels == 3 else img[:, :, [2, 1, 0]]
    else:
        img = img[:, :, :3]
    return np.ascontiguousarray(img)


def intrinsics_from_k(k: Sequence[float], info_width: int = 0, image_width: int = 0,
                      info_height: int = 0, image_height: int = 0) -> Intrinsics:
    """(fx, fy, cx, cy) from a CameraInfo K, rescaled if the image size differs."""
    fx, cx, fy, cy = float(k[0]), float(k[2]), float(k[4]), float(k[5])
    if info_width and image_width and info_width != image_width:
        sx = image_width / float(info_width)
        fx, cx = fx * sx, cx * sx
    if info_height and image_height and info_height != image_height:
        sy = image_height / float(info_height)
        fy, cy = fy * sy, cy * sy
    return fx, fy, cx, cy


# --------------------------------------------------------------------------------------
# Depth processing
# --------------------------------------------------------------------------------------
def remove_flying_pixels(depth: np.ndarray, rel_threshold: float = 0.08) -> np.ndarray:
    """Set flying pixels to NaN.

    A flying pixel sits between foreground and background, so its depth jumps by more
    than `rel_threshold` (relative) from *both* horizontal neighbors or from *both*
    vertical neighbors. Real object edges only jump on one side and are kept; a smooth
    floor gradient stays well below the threshold.
    """
    d = np.array(depth, dtype=np.float32, copy=True)
    if d.ndim != 2 or min(d.shape) < 3 or rel_threshold <= 0:
        return d
    thr = np.float32(rel_threshold)
    with np.errstate(invalid='ignore'):
        c = d[:, 1:-1]
        jl = np.abs(c - d[:, :-2]) > thr * c
        jr = np.abs(c - d[:, 2:]) > thr * c
        flying_h = jl & jr
        c = d[1:-1, :]
        ju = np.abs(c - d[:-2, :]) > thr * c
        jd = np.abs(c - d[2:, :]) > thr * c
        flying_v = ju & jd
    mask = np.zeros(d.shape, dtype=bool)
    mask[:, 1:-1] |= flying_h
    mask[1:-1, :] |= flying_v
    d[mask] = np.nan
    return d


def backproject(depth: np.ndarray, intrinsics: Intrinsics, stride: int = 4,
                z_min: float = 0.3, z_max: float = 3.0) -> np.ndarray:
    """Depth (H, W) meters -> (N, 3) points in the optical frame (x right, y down, z fwd)."""
    fx, fy, cx, cy = intrinsics
    stride = max(1, int(stride))
    sub = depth[::stride, ::stride]
    vs = np.arange(0, depth.shape[0], stride)[:sub.shape[0]]
    us = np.arange(0, depth.shape[1], stride)[:sub.shape[1]]
    uu, vv = np.meshgrid(us, vs)
    with np.errstate(invalid='ignore'):
        valid = np.isfinite(sub) & (sub >= z_min) & (sub <= z_max)
    z = sub[valid].astype(float)
    x = (uu[valid] - cx) * z / fx
    y = (vv[valid] - cy) * z / fy
    return np.column_stack((x, y, z))


@dataclass
class FloorPlane:
    """Plane n·p + d = 0 with a unit normal pointing up."""
    normal: np.ndarray
    offset: float
    inliers: int
    inlier_fraction: float

    def height(self, points: np.ndarray) -> np.ndarray:
        """Signed distance of (N, 3) points above the plane."""
        return np.asarray(points, dtype=float).reshape(-1, 3) @ self.normal + self.offset

    @property
    def tilt_deg(self) -> float:
        return math.degrees(math.acos(max(-1.0, min(1.0, float(self.normal[2])))))


def _plane_height_at(normal: np.ndarray, offset: float, xy: Sequence[float]) -> float:
    return -(normal[0] * xy[0] + normal[1] * xy[1] + offset) / normal[2]


def fit_floor_plane(points_map: np.ndarray, iterations: int = 100, inlier_dist: float = 0.01,
                    max_tilt_deg: float = 10.0, expected_height: float = 0.0,
                    height_tol: float = 0.03, prefilter: float = 0.15,
                    min_inliers: int = 200, reference_xy: Optional[Sequence[float]] = None,
                    rng: Optional[np.random.Generator] = None) -> Optional[FloorPlane]:
    """RANSAC floor plane in the map frame, or None if no acceptable plane.

    Accepts only planes whose normal is within `max_tilt_deg` of vertical (rejects walls)
    and whose height at `reference_xy` (the camera position) is within `height_tol` of
    `expected_height` (rejects box tops). The winner is refined by least squares.
    """
    pts = np.asarray(points_map, dtype=float).reshape(-1, 3)
    if len(pts) == 0:
        return None
    pts = pts[np.abs(pts[:, 2] - expected_height) <= prefilter]
    n_pts = len(pts)
    if n_pts < max(3, int(min_inliers)):
        return None
    rng = rng if rng is not None else np.random.default_rng()
    ref = np.asarray(reference_xy if reference_xy is not None else pts[:, :2].mean(axis=0))
    cos_max = math.cos(math.radians(max_tilt_deg))

    best_count = 0
    best: Optional[Tuple[np.ndarray, float]] = None
    for _ in range(int(iterations)):
        idx = rng.integers(0, n_pts, size=3)
        if idx[0] == idx[1] or idx[0] == idx[2] or idx[1] == idx[2]:
            continue
        p0, p1, p2 = pts[idx]
        normal = np.cross(p1 - p0, p2 - p0)
        norm = float(np.linalg.norm(normal))
        if norm < 1e-9:
            continue
        normal /= norm
        if normal[2] < 0:
            normal = -normal
        if normal[2] < cos_max:
            continue
        offset = -float(normal @ p0)
        if abs(_plane_height_at(normal, offset, ref) - expected_height) > height_tol:
            continue
        count = int(np.count_nonzero(np.abs(pts @ normal + offset) < inlier_dist))
        if count > best_count:
            best_count, best = count, (normal, offset)

    if best is None or best_count < min_inliers:
        return None
    normal, offset = best
    inl = pts[np.abs(pts @ normal + offset) < inlier_dist]
    if len(inl) >= 3:
        centroid = inl.mean(axis=0)
        _, _, vt = np.linalg.svd(inl - centroid, full_matrices=False)
        refined = vt[-1]
        if refined[2] < 0:
            refined = -refined
        refined_offset = -float(refined @ centroid)
        if (refined[2] >= cos_max and abs(_plane_height_at(refined, refined_offset, ref)
                                          - expected_height) <= height_tol):
            normal, offset = refined, refined_offset
    count = int(np.count_nonzero(np.abs(pts @ normal + offset) < inlier_dist))
    return FloorPlane(np.asarray(normal, dtype=float), float(offset), count, count / n_pts)


def voxel_count(points: np.ndarray, voxel: float = 0.05, min_points: int = 2) -> int:
    """Number of `voxel`-sized cubes holding at least `min_points` points."""
    pts = np.asarray(points, dtype=float).reshape(-1, 3)
    if len(pts) == 0:
        return 0
    keys = np.floor(pts / voxel).astype(np.int64)
    _, counts = np.unique(keys, axis=0, return_counts=True)
    return int(np.count_nonzero(counts >= max(1, int(min_points))))


@dataclass
class DepthDetection:
    voxels: int
    points: int
    location: Optional[Tuple[float, float]]
    floor_fit: str  # "ransac" or "map_z"
    points_xy: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))
    plane: Optional[FloorPlane] = None


def detect_in_area(points_map: np.ndarray, area_mask: AreaMask, plane: Optional[FloorPlane],
                   h_min: float = 0.04, h_max: float = 1.0, fallback_h_min: float = 0.10,
                   voxel: float = 0.05, min_points: int = 2,
                   floor_z: float = 0.0) -> DepthDetection:
    """Count voxels of points inside P' and between h_min and h_max above the floor."""
    pts = np.asarray(points_map, dtype=float).reshape(-1, 3)
    if plane is not None:
        heights = plane.height(pts)
        lo, fit = h_min, 'ransac'
    else:
        heights = pts[:, 2] - floor_z
        lo, fit = fallback_h_min, 'map_z'
    sel = (heights >= lo) & (heights <= h_max)
    if np.any(sel):
        sel[sel] = area_mask.contains(pts[sel, :2])
    chosen = pts[sel]
    if len(chosen) == 0:
        return DepthDetection(0, 0, None, fit, np.zeros((0, 2)), plane)
    keyed = np.column_stack((chosen[:, 0], chosen[:, 1], heights[sel]))
    n_vox = voxel_count(keyed, voxel, min_points)
    med = np.median(chosen[:, :2], axis=0)
    return DepthDetection(n_vox, int(len(chosen)), (float(med[0]), float(med[1])), fit,
                          chosen[:, :2].copy(), plane)


class DepthProcessor:
    """Holds the depth-check parameters and runs the per-frame pipeline."""

    def __init__(self, stride: int = 4, z_min: float = 0.3, z_max: float = 3.0,
                 flying_threshold: float = 0.08, h_min: float = 0.04, h_max: float = 1.0,
                 fallback_h_min: float = 0.10, voxel_size: float = 0.05,
                 voxel_min_points: int = 2, use_ransac: bool = True,
                 ransac_iterations: int = 100, ransac_inlier_dist: float = 0.01,
                 ransac_max_tilt_deg: float = 10.0, floor_height_tolerance: float = 0.03,
                 floor_prefilter: float = 0.15, ransac_min_inliers: int = 200,
                 rng: Optional[np.random.Generator] = None):
        self.stride = int(stride)
        self.z_min = float(z_min)
        self.z_max = float(z_max)
        self.flying_threshold = float(flying_threshold)
        self.h_min = float(h_min)
        self.h_max = float(h_max)
        self.fallback_h_min = float(fallback_h_min)
        self.voxel_size = float(voxel_size)
        self.voxel_min_points = int(voxel_min_points)
        self.use_ransac = bool(use_ransac)
        self.ransac_iterations = int(ransac_iterations)
        self.ransac_inlier_dist = float(ransac_inlier_dist)
        self.ransac_max_tilt_deg = float(ransac_max_tilt_deg)
        self.floor_height_tolerance = float(floor_height_tolerance)
        self.floor_prefilter = float(floor_prefilter)
        self.ransac_min_inliers = int(ransac_min_inliers)
        self.rng = rng if rng is not None else np.random.default_rng()

    def points_in_map(self, depth: np.ndarray, intrinsics: Intrinsics,
                      T_map_cam: np.ndarray) -> np.ndarray:
        d = remove_flying_pixels(depth, self.flying_threshold) if self.flying_threshold > 0 \
            else depth
        pts_cam = backproject(d, intrinsics, self.stride, self.z_min, self.z_max)
        return apply_transform(T_map_cam, pts_cam) if len(pts_cam) else np.zeros((0, 3))

    def fit_floor(self, points_map: np.ndarray, camera_xy: Optional[Sequence[float]] = None,
                  floor_z: float = 0.0) -> Optional[FloorPlane]:
        if not self.use_ransac:
            return None
        return fit_floor_plane(points_map, self.ransac_iterations, self.ransac_inlier_dist,
                               self.ransac_max_tilt_deg, floor_z, self.floor_height_tolerance,
                               self.floor_prefilter, self.ransac_min_inliers, camera_xy,
                               self.rng)

    def process(self, depth: np.ndarray, intrinsics: Intrinsics, T_map_cam: np.ndarray,
                area_mask: AreaMask, camera_xy: Optional[Sequence[float]] = None,
                floor_z: float = 0.0) -> DepthDetection:
        pts = self.points_in_map(depth, intrinsics, T_map_cam)
        if camera_xy is None:
            camera_xy = T_map_cam[:2, 3]
        plane = self.fit_floor(pts, camera_xy, floor_z)
        return detect_in_area(pts, area_mask, plane, self.h_min, self.h_max,
                              self.fallback_h_min, self.voxel_size, self.voxel_min_points,
                              floor_z)


# --------------------------------------------------------------------------------------
# Photos
# --------------------------------------------------------------------------------------
def project_to_image(points_map: np.ndarray, T_cam_map: np.ndarray, intrinsics: Intrinsics,
                     min_z: float = 0.05) -> Tuple[np.ndarray, np.ndarray]:
    """Map-frame (N, 3) points -> pixel (N, 2) and a validity mask (in front of camera)."""
    fx, fy, cx, cy = intrinsics
    pc = apply_transform(T_cam_map, points_map)
    valid = pc[:, 2] > min_z
    uv = np.full((len(pc), 2), np.nan)
    z = pc[valid, 2]
    uv[valid, 0] = fx * pc[valid, 0] / z + cx
    uv[valid, 1] = fy * pc[valid, 1] / z + cy
    return uv, valid


def _polygon_edge_samples(polygon: np.ndarray, z: float, samples_per_edge: int = 40):
    poly = np.asarray(polygon, dtype=float).reshape(-1, 2)
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        s = np.linspace(0.0, 1.0, samples_per_edge)[:, None]
        xy = a + s * (b - a)
        yield np.column_stack((xy, np.full(len(xy), z)))


def draw_overlay(rgb: np.ndarray, polygon: Sequence[Sequence[float]], T_cam_map: np.ndarray,
                 intrinsics: Intrinsics, location: Optional[Sequence[float]] = None,
                 floor_z: float = 0.0, color: Tuple[int, int, int] = (255, 64, 32),
                 marker_color: Tuple[int, int, int] = (255, 230, 0),
                 thickness: int = 3) -> np.ndarray:
    """Return a copy of `rgb` with the safe-area outline and the detected location."""
    out = np.ascontiguousarray(np.array(rgb, dtype=np.uint8, copy=True))
    h, w = out.shape[:2]
    lim = 4.0 * max(h, w)  # keep coordinates sane for points near the image plane
    segments = []
    for edge in _polygon_edge_samples(np.asarray(polygon, dtype=float), floor_z):
        uv, valid = project_to_image(edge, T_cam_map, intrinsics)
        for i in range(len(uv) - 1):
            if valid[i] and valid[i + 1]:
                p, q = uv[i], uv[i + 1]
                if np.all(np.abs(p) < lim) and np.all(np.abs(q) < lim):
                    segments.append(((int(round(p[0])), int(round(p[1]))),
                                     (int(round(q[0])), int(round(q[1])))))
    marker = None
    if location is not None:
        uv, valid = project_to_image(np.array([[location[0], location[1], floor_z]]),
                                     T_cam_map, intrinsics)
        if valid[0] and np.all(np.abs(uv[0]) < lim):
            marker = (int(round(uv[0, 0])), int(round(uv[0, 1])))
    radius = max(6, int(0.02 * max(h, w)))

    if cv2 is not None:
        bgr = np.ascontiguousarray(out[:, :, ::-1])
        bgr_color = tuple(int(c) for c in color[::-1])
        for p, q in segments:
            cv2.line(bgr, p, q, bgr_color, thickness, cv2.LINE_AA)
        if marker is not None:
            mc = tuple(int(c) for c in marker_color[::-1])
            cv2.circle(bgr, marker, radius, mc, thickness, cv2.LINE_AA)
            cv2.drawMarker(bgr, marker, mc, cv2.MARKER_CROSS, radius, max(1, thickness - 1))
        return np.ascontiguousarray(bgr[:, :, ::-1])

    from PIL import Image as PILImage, ImageDraw  # fallback
    img = PILImage.fromarray(out)
    draw = ImageDraw.Draw(img)
    for p, q in segments:
        draw.line([p, q], fill=tuple(color), width=thickness)
    if marker is not None:
        x, y = marker
        draw.ellipse([x - radius, y - radius, x + radius, y + radius],
                     outline=tuple(marker_color), width=thickness)
        draw.line([(x - radius, y), (x + radius, y)], fill=tuple(marker_color), width=1)
        draw.line([(x, y - radius), (x, y + radius)], fill=tuple(marker_color), width=1)
    return np.asarray(img, dtype=np.uint8).copy()


def decode_compressed(data) -> np.ndarray:
    """sensor_msgs/CompressedImage data (JPEG or PNG) -> RGB uint8 (H, W, 3)."""
    buf = np.frombuffer(bytes(data), dtype=np.uint8)
    if cv2 is not None:
        bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if bgr is not None:
            return np.ascontiguousarray(bgr[:, :, ::-1])
    from PIL import Image as PILImage
    try:
        img = PILImage.open(io.BytesIO(buf.tobytes())).convert('RGB')
    except Exception as exc:
        raise ValueError(f'cannot decode compressed image: {exc}') from exc
    return np.asarray(img, dtype=np.uint8).copy()


def encode_jpeg(rgb: np.ndarray, quality: int = 85) -> bytes:
    """RGB uint8 (H, W, 3) -> JPEG bytes."""
    arr = np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))
    if cv2 is not None:
        ok, buf = cv2.imencode('.jpg', arr[:, :, ::-1], [int(cv2.IMWRITE_JPEG_QUALITY),
                                                         int(quality)])
        if ok:
            return buf.tobytes()
    from PIL import Image as PILImage
    bio = io.BytesIO()
    PILImage.fromarray(arr).save(bio, format='JPEG', quality=int(quality))
    return bio.getvalue()
