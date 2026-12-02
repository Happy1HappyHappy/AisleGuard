"""calculate_checkpoints: pick the viewing pose for a safe area, and check a given pose.

Every constraint comes from a sensor limit:
- the robot must fit and be reachable (Nav2),
- the whole area must fit in the camera's horizontal field of view,
- the area must be far enough that the camera sees the floor, and near enough that depth
  is still accurate,
- walls and pillars must not block the view.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from shapely.geometry import LineString, Point, Polygon
from shapely.prepared import prep

from .coordinate_transfer import OccupancyGrid
from .maps_object import Pose2D, PoseDiagnostics


@dataclass(frozen=True)
class ViewingParams:
    robot_radius: float = 0.18          # TurtleBot 4 footprint radius (m)
    clearance_margin: float = 0.10      # extra space beyond the radius so Nav2 can get there
    standoffs: tuple[float, ...] = (0.8, 1.0, 1.2, 1.5, 1.8, 2.2)  # candidate rings (m)
    candidate_step: float = 0.10        # spacing of candidates along each ring (m)
    hfov_deg: float = 66.0              # camera horizontal FOV; set from camera_info
    fov_margin_deg: float = 5.0         # keep the area this far inside each FOV edge
    near_min: float = 0.7               # camera cannot see the floor closer than this (m)
    far_max: float = 3.0                # depth gets too noisy beyond this (m)
    min_visible: float = 0.9            # fraction of the area that must be in line of sight
    camera_offset: float = 0.10         # camera is this far in front of base_link (m)
    sample_step: float = 0.10           # spacing of visibility samples inside the area (m)
    predock_distance: float = 0.6       # pre-dock pose is this far back from the dock pose (m)

    @property
    def required_clearance(self) -> float:
        return self.robot_radius + self.clearance_margin


# Reason codes, used to summarize why no candidate worked.
TOO_CLOSE_OBSTACLE = "obstacle"
UNREACHABLE = "unreachable"
INSIDE_AREA = "inside"
FOV = "fov"
TOO_NEAR = "near"
TOO_FAR = "far"
BLOCKED = "blocked"

_SUMMARY = {
    TOO_CLOSE_OBSTACLE: "{n} candidates are too close to walls or obstacles",
    UNREACHABLE: "{n} candidates cannot be reached from the dock",
    INSIDE_AREA: "{n} candidates would put the robot inside the safe area",
    FOV: "{n} candidates cannot fit the whole area in the camera view (try splitting the area)",
    TOO_NEAR: "{n} candidates are too close to the area for the camera to see its floor",
    TOO_FAR: "{n} candidates are too far from the area (depth too noisy)",
    BLOCKED: "{n} candidates have their view blocked by walls or obstacles",
}


def predock_pose(dock_pose: Pose2D, params: ViewingParams) -> Pose2D:
    """Pose in front of the dock, facing it. The robot docks forward, so step back."""
    return Pose2D(
        x=dock_pose.x - params.predock_distance * math.cos(dock_pose.yaw),
        y=dock_pose.y - params.predock_distance * math.sin(dock_pose.yaw),
        yaw=dock_pose.yaw,
    )


def area_samples(grid: OccupancyGrid, area: Polygon, margin: float, step: float) -> np.ndarray:
    """Points inside the shrunk area, on free map cells, used for the visibility check."""
    shrunk = area.buffer(-margin) if margin > 0 else area
    if shrunk.is_empty or shrunk.area < step * step:
        shrunk = area
    minx, miny, maxx, maxy = shrunk.bounds
    xs = np.arange(minx + step / 2, maxx, step)
    ys = np.arange(miny + step / 2, maxy, step)
    if len(xs) == 0 or len(ys) == 0:
        pts = np.array([[shrunk.centroid.x, shrunk.centroid.y]])
    else:
        gx, gy = np.meshgrid(xs, ys)
        pts = np.column_stack([gx.ravel(), gy.ravel()])
        prepared = prep(shrunk)
        pts = pts[[prepared.contains(Point(p)) for p in pts]]
        if len(pts) == 0:
            pts = np.array([[shrunk.centroid.x, shrunk.centroid.y]])
    free = ~grid.blocked_at(pts)
    return pts[free] if free.any() else pts


def _wrap(angle: np.ndarray | float) -> np.ndarray | float:
    return (np.asarray(angle) + math.pi) % (2 * math.pi) - math.pi


def _evaluate(
    grid: OccupancyGrid,
    area: Polygon,
    pose: Pose2D,
    params: ViewingParams,
    reach: np.ndarray | None,
    samples: np.ndarray,
) -> tuple[PoseDiagnostics, list[str]]:
    reasons: list[str] = []
    codes: list[str] = []
    base = np.array([[pose.x, pose.y]])

    clearance = float(grid.clearance_at(base)[0])
    need = params.required_clearance
    if clearance < need:
        codes.append(TOO_CLOSE_OBSTACLE)
        reasons.append(f"too close to an obstacle (clearance {clearance:.2f} m < {need:.2f} m)")

    reachable = None if reach is None else bool(grid.mask_at(reach, base)[0])
    if reachable is False:
        codes.append(UNREACHABLE)
        reasons.append("not reachable from the dock")

    if area.distance(Point(pose.x, pose.y)) < params.robot_radius:
        codes.append(INSIDE_AREA)
        reasons.append("the robot would stand inside the safe area")

    cam_x = pose.x + params.camera_offset * math.cos(pose.yaw)
    cam_y = pose.y + params.camera_offset * math.sin(pose.yaw)
    verts = np.asarray(area.exterior.coords)[:-1]
    rel = _wrap(np.arctan2(verts[:, 1] - cam_y, verts[:, 0] - cam_x) - pose.yaw)
    max_off = float(np.degrees(np.max(np.abs(rel))))
    fov_used = 2.0 * max_off
    usable = params.hfov_deg - 2.0 * params.fov_margin_deg
    if fov_used > usable:
        codes.append(FOV)
        reasons.append(
            f"the area does not fit in the camera view (needs {fov_used:.0f}°, usable {usable:.0f}°)"
        )

    near = float(area.distance(Point(cam_x, cam_y)))
    far = float(np.max(np.hypot(verts[:, 0] - cam_x, verts[:, 1] - cam_y)))
    if near < params.near_min:
        codes.append(TOO_NEAR)
        reasons.append(
            f"too close to the area: the camera cannot see the floor nearer than "
            f"{params.near_min:.1f} m (nearest edge {near:.2f} m)"
        )
    if far > params.far_max:
        codes.append(TOO_FAR)
        reasons.append(f"too far: the far edge is {far:.2f} m away (limit {params.far_max:.1f} m)")

    visible = float(np.mean(grid.visible_from((cam_x, cam_y), samples))) if len(samples) else 0.0
    if visible < params.min_visible:
        codes.append(BLOCKED)
        reasons.append(f"view is blocked: only {visible * 100:.0f}% of the area is in line of sight")

    # Depth error grows with distance squared, so the farthest point of the area is the
    # one that limits detection: prefer poses that keep the whole area close.
    score = (
        3.0 * visible
        - 1.5 * (far / params.far_max)
        - 0.5 * (fov_used / params.hfov_deg)
        + 0.5 * min(clearance, 1.0)
    )
    diagnostics = PoseDiagnostics(
        ok=not reasons,
        score=round(score, 3),
        visible_fraction=round(visible, 3),
        near_dist=round(near, 3),
        far_dist=round(far, 3),
        clearance=round(clearance, 3),
        fov_used_deg=round(fov_used, 1),
        reachable=reachable,
        reasons=reasons,
    )
    return diagnostics, codes


def _reach_mask(grid: OccupancyGrid, dock_pose: Pose2D | None, params: ViewingParams):
    if dock_pose is None:
        return None, "dock pose not set: reachability was not checked"
    start = predock_pose(dock_pose, params)
    mask = grid.reachable_mask((start.x, start.y), params.robot_radius)
    if mask is None:
        return None, "the pre-dock pose is not in free space: reachability was not checked"
    return mask, None


def evaluate_pose(
    grid: OccupancyGrid,
    polygon: list[list[float]],
    margin: float,
    pose: Pose2D,
    dock_pose: Pose2D | None = None,
    params: ViewingParams = ViewingParams(),
) -> PoseDiagnostics:
    """Check a pose the user placed by hand, with the same rules as the automatic search."""
    area = Polygon(polygon)
    reach, note = _reach_mask(grid, dock_pose, params)
    samples = area_samples(grid, area, margin, params.sample_step)
    diagnostics, _ = _evaluate(grid, area, pose, params, reach, samples)
    if note:
        diagnostics.reasons.append(note)  # informational; does not change `ok`
    return diagnostics


def candidate_points(area: Polygon, params: ViewingParams) -> np.ndarray:
    """Points on rings around the area, following its shape (good for long, thin areas)."""
    points: list[tuple[float, float]] = []
    for d in params.standoffs:
        ring = area.buffer(d).exterior
        n = max(8, int(ring.length / params.candidate_step))
        for i in range(n):
            p = ring.interpolate(i * ring.length / n)
            points.append((p.x, p.y))
    return np.asarray(points, dtype=np.float64)


def _centered_yaw(area: Polygon, x: float, y: float) -> float:
    """Yaw that puts the area in the middle of the view from (x, y)."""
    c = area.centroid
    yaw0 = math.atan2(c.y - y, c.x - x)
    verts = np.asarray(area.exterior.coords)[:-1]
    rel = _wrap(np.arctan2(verts[:, 1] - y, verts[:, 0] - x) - yaw0)
    return float(_wrap(yaw0 + (float(np.max(rel)) + float(np.min(rel))) / 2.0))


def calculate_checkpoint(
    grid: OccupancyGrid,
    polygon: list[list[float]],
    margin: float,
    dock_pose: Pose2D | None = None,
    params: ViewingParams = ViewingParams(),
) -> tuple[Pose2D | None, PoseDiagnostics]:
    """Search for the best viewing pose. Returns (None, diagnostics) when none is valid."""
    area = Polygon(polygon)
    reach, note = _reach_mask(grid, dock_pose, params)
    samples = area_samples(grid, area, margin, params.sample_step)
    candidates = candidate_points(area, params)

    # Cheap filters first, vectorized over all candidates.
    failures: Counter[str] = Counter()
    clearance = grid.clearance_at(candidates)
    keep = clearance >= params.required_clearance
    failures[TOO_CLOSE_OBSTACLE] += int((~keep).sum())
    if reach is not None:
        reachable = grid.mask_at(reach, candidates)
        failures[UNREACHABLE] += int((keep & ~reachable).sum())
        keep &= reachable

    best: tuple[float, Pose2D, PoseDiagnostics] | None = None
    for x, y in candidates[keep]:
        pose = Pose2D(x=float(x), y=float(y), yaw=_centered_yaw(area, float(x), float(y)))
        diagnostics, codes = _evaluate(grid, area, pose, params, reach, samples)
        if codes:
            failures[codes[0]] += 1
            continue
        if best is None or diagnostics.score > best[0]:
            best = (diagnostics.score, pose, diagnostics)

    if best is not None:
        _, pose, diagnostics = best
        if note:
            diagnostics.reasons = [note]  # ok stays True; the note is informational
        return Pose2D(x=round(pose.x, 3), y=round(pose.y, 3), yaw=round(pose.yaw, 4)), diagnostics

    reasons = [f"no valid viewing pose among {len(candidates)} candidates"]
    reasons += [_SUMMARY[code].format(n=n) for code, n in failures.most_common() if n > 0]
    if note:
        reasons.append(note)
    return None, PoseDiagnostics(ok=False, reachable=None, reasons=reasons)


# --------------------------------------------------------------------- patrol order


def path_distance_matrix(
    grid: OccupancyGrid, points: np.ndarray, radius: float, max_cells: int = 250_000
) -> np.ndarray:
    """Shortest-path length (m) between every pair of points through traversable cells.

    Large maps are downsampled so the graph stays small. Unreachable pairs are inf.
    """
    points = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    trav = grid.traversable(radius)
    h, w = trav.shape
    factor = max(1, int(math.ceil(math.sqrt(h * w / max_cells))))
    if factor > 1:
        hp, wp = int(math.ceil(h / factor)) * factor, int(math.ceil(w / factor)) * factor
        padded = np.zeros((hp, wp), dtype=bool)
        padded[:h, :w] = trav
        trav = padded.reshape(hp // factor, factor, wp // factor, factor).any(axis=(1, 3))
    ch, cw = trav.shape
    cell = grid.resolution * factor

    index = -np.ones(trav.shape, dtype=np.int64)
    index[trav] = np.arange(int(trav.sum()))
    n = int(trav.sum())
    if n == 0:
        return np.full((len(points), len(points)), np.inf)

    rows, cols, weights = [], [], []
    for dr, dc, wgt in ((0, 1, 1.0), (1, 0, 1.0), (1, 1, math.sqrt(2)), (1, -1, math.sqrt(2))):
        r0, r1 = 0, ch - dr
        c0, c1 = max(0, -dc), cw - max(0, dc)
        a = index[r0:r1, c0:c1]
        b = index[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
        both = (a >= 0) & (b >= 0)
        rows.append(a[both])
        cols.append(b[both])
        weights.append(np.full(int(both.sum()), wgt * cell))
    graph = coo_matrix(
        (np.concatenate(weights), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n)
    ).tocsr()

    # Snap every point to its nearest traversable coarse cell.
    _, (near_r, near_c) = ndimage.distance_transform_edt(~trav, return_indices=True)
    col, row = grid.geometry.world_to_cell(points[:, 0], points[:, 1])
    row = np.clip(row // factor, 0, ch - 1)
    col = np.clip(col // factor, 0, cw - 1)
    nodes = index[near_r[row, col], near_c[row, col]]
    dist = dijkstra(graph, directed=False, indices=nodes)
    return dist[:, nodes]


def order_checkpoints(
    grid: OccupancyGrid,
    start: Pose2D | None,
    poses: list[tuple[int, Pose2D | None]],
    params: ViewingParams = ViewingParams(),
) -> list[int]:
    """Nearest-neighbor tour from the pre-dock pose, by path length on the map.

    Checkpoints without a pose keep their relative order at the end.
    """
    with_pose = [(cid, p) for cid, p in poses if p is not None]
    without = [cid for cid, p in poses if p is None]
    if not with_pose:
        return without
    pts = [[p.x, p.y] for _, p in with_pose]
    if start is not None:
        s = predock_pose(start, params)
        pts = [[s.x, s.y]] + pts
    pts_arr = np.asarray(pts)
    dist = path_distance_matrix(grid, pts_arr, params.robot_radius)
    euclid = np.linalg.norm(pts_arr[:, None, :] - pts_arr[None, :, :], axis=2)
    dist = np.where(np.isfinite(dist), dist, euclid + 1e6)  # unreachable ones go last

    offset = 1 if start is not None else 0
    remaining = list(range(offset, len(pts)))
    current = 0 if start is not None else remaining.pop(0)
    tour = [] if start is not None else [current]
    while remaining:
        nxt = min(remaining, key=lambda j: dist[current, j])
        remaining.remove(nxt)
        tour.append(nxt)
        current = nxt
    return [with_pose[i - offset][0] for i in tour] + without


# --------------------------------------------------------------------- patrol route


def route_legs(
    grid: OccupancyGrid,
    waypoints: np.ndarray,
    radius: float,
    max_cells: int = 250_000,
    inflation: float = 0.45,
    inflation_weight: float = 3.0,
) -> list[tuple[list[list[float]], float | None]]:
    """Estimated path for each leg waypoints[i] -> waypoints[i + 1] through traversable cells.

    Like Nav2's inflation layer, cells closer than `inflation` to an obstacle cost more, so
    the path keeps off walls where there is room. It is an estimate for the dashboard: Nav2
    plans its own path on its own costmap. Returns (points, length in m) per leg; with no
    path, points is the straight segment and the length is None.
    """
    pts = np.asarray(waypoints, dtype=np.float64).reshape(-1, 2)
    if len(pts) < 2:
        return []
    clear = grid.clearance
    h, w = clear.shape
    factor = max(1, int(math.ceil(math.sqrt(h * w / max_cells))))
    if factor > 1:  # keep the best clearance of each block, like path_distance_matrix's any()
        hp, wp = int(math.ceil(h / factor)) * factor, int(math.ceil(w / factor)) * factor
        padded = np.zeros((hp, wp))
        padded[:h, :w] = clear
        clear = padded.reshape(hp // factor, factor, wp // factor, factor).max(axis=(1, 3))
    trav = clear >= radius
    ch, cw = trav.shape
    cell = grid.resolution * factor
    n = int(trav.sum())
    straight = [([pts[i].tolist(), pts[i + 1].tolist()], None) for i in range(len(pts) - 1)]
    if n == 0:
        return straight

    index = -np.ones(trav.shape, dtype=np.int64)
    index[trav] = np.arange(n)
    span = max(inflation - radius, 1e-6)
    cost = np.clip((inflation - clear) / span, 0.0, 1.0)

    rows, cols, weights = [], [], []
    for dr, dc, step in ((0, 1, 1.0), (1, 0, 1.0), (1, 1, math.sqrt(2)), (1, -1, math.sqrt(2))):
        r0, r1 = 0, ch - dr
        c0, c1 = max(0, -dc), cw - max(0, dc)
        a = index[r0:r1, c0:c1]
        b = index[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
        both = (a >= 0) & (b >= 0)
        ca = cost[r0:r1, c0:c1][both]
        cb = cost[r0 + dr:r1 + dr, c0 + dc:c1 + dc][both]
        rows.append(a[both])
        cols.append(b[both])
        weights.append(step * cell * (1.0 + inflation_weight * (ca + cb) / 2.0))
    graph = coo_matrix(
        (np.concatenate(weights), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n)
    ).tocsr()

    _, (near_r, near_c) = ndimage.distance_transform_edt(~trav, return_indices=True)
    col, row = grid.geometry.world_to_cell(pts[:, 0], pts[:, 1])
    row = np.clip(row // factor, 0, ch - 1)
    col = np.clip(col // factor, 0, cw - 1)
    nodes = index[near_r[row, col], near_c[row, col]]
    node_rc = np.argwhere(trav)  # node id -> (row, col), same order as index

    sources = sorted(set(int(v) for v in nodes[:-1]))
    dist, pred = dijkstra(graph, directed=False, indices=sources, return_predecessors=True)
    where = {s: k for k, s in enumerate(sources)}

    legs: list[tuple[list[list[float]], float | None]] = []
    for i in range(len(pts) - 1):
        k, target = where[int(nodes[i])], int(nodes[i + 1])
        if not np.isfinite(dist[k, target]):
            legs.append(straight[i])
            continue
        chain = [target]
        while chain[-1] != int(nodes[i]):
            chain.append(int(pred[k, chain[-1]]))
        chain.reverse()
        rc = node_rc[chain]
        x, y = grid.geometry.cell_to_world(rc[:, 1] * factor + (factor - 1) / 2,
                                           rc[:, 0] * factor + (factor - 1) / 2)
        line = [pts[i].tolist()] + np.column_stack((x, y)).tolist() + [pts[i + 1].tolist()]
        simple = LineString(line).simplify(cell, preserve_topology=False)
        coords = [[round(float(a), 3), round(float(b), 3)] for a, b in simple.coords]
        legs.append((coords, round(float(LineString(line).length), 2)))
    return legs
