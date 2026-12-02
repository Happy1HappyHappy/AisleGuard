#!/usr/bin/env python3
"""Trace the walls of a SLAM occupancy map into a clean CAD floor plan (.dxf, millimeters).

Obstacles that stand inside the free space (table and chair legs, boxes, people) are
dropped: only occupied cells that border the outside of the explored area count as walls.
Edges of the explored area that have no wall next to them (open doors, places the LiDAR
never reached) go on a separate layer that is turned off.

The plan comes out in the map frame, so with --yaml it lines up with the map exactly
(alignment scale 0.001, rotation 0, offset 0). A plan traced from SLAM inherits SLAM's
errors: it is easier to read than the raw map, but it is not an independent survey.

    .venv/bin/pip install ezdxf
    .venv/bin/python tools/map_to_dxf.py maps/floor.pgm --yaml maps/floor.yaml \
        --extra maps/floor_extra.yaml --out maps/floor_walls.dxf

Things the LiDAR can't see (glass walls and doors) are missing from the map. Draw them in
an --extra YAML file, in map-frame meters, and they are added on their own layer:

    lines:
      - name: Lab glass door
        layer: GLASS
        points: [[-9.13, -1.12], [-8.72, -1.19], ...]

Use the map file itself. A screenshot of a map works only when you say how many screen
pixels one map cell takes (`--cell-px`, may be fractional, e.g. 3.8 on a zoomed Retina
view): the scale of a screenshot cannot be read from the picture, and guessing it is how
a plan ends up twice its real size.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment
import numpy as np
import yaml
from PIL import Image, ImageDraw
from scipy import ndimage
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.ops import unary_union


def looks_zoomed(classes: np.ndarray) -> bool:
    """True when neighboring pixels come in 2 x 2 blocks, i.e. the image is a zoomed view.

    It only says *that* the image was enlarged, not by how much: a 3.8x zoom also passes
    this test, so the factor has to come from the user (--cell-px).
    """
    h, w = (classes.shape[0] // 2) * 2, (classes.shape[1] // 2) * 2
    if h == 0 or w == 0:
        return False
    b = classes[:h, :w].reshape(h // 2, 2, w // 2, 2)
    return bool((b == b[:, :1, :, :1]).all(axis=(1, 3)).mean() > 0.99)


def resample(classes: np.ndarray, cell_px: float) -> np.ndarray:
    """One sample per map cell, at the cell centers, for an image enlarged by `cell_px`."""
    rows = np.floor((np.arange(int(classes.shape[0] / cell_px)) + 0.5) * cell_px).astype(int)
    cols = np.floor((np.arange(int(classes.shape[1] / cell_px)) + 0.5) * cell_px).astype(int)
    return classes[np.ix_(rows, cols)]


def mask_to_polygons(mask: np.ndarray, res: float, origin: tuple[float, float]) -> MultiPolygon:
    """Union of the cells of `mask` as polygons in map-frame meters (y up)."""
    h = mask.shape[0]
    ox, oy = origin
    boxes = []
    for j, row in enumerate(mask):
        edges = np.flatnonzero(np.diff(np.r_[0, row.astype(np.int8), 0]))
        for start, stop in zip(edges[::2], edges[1::2]):
            boxes.append(box(ox + start * res, oy + (h - j - 1) * res, ox + stop * res, oy + (h - j) * res))
    merged = unary_union(boxes)
    return merged if isinstance(merged, MultiPolygon) else MultiPolygon([merged])


def visvalingam(pts: list[tuple[float, float]], area_tol: float) -> list[tuple[float, float]]:
    """Drop vertices of a closed ring whose triangle with its neighbors is smaller than area_tol."""
    pts = list(pts)

    def area(i: int) -> float:
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
        return abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])) / 2

    while len(pts) > 4:
        areas = [area(i) for i in range(len(pts))]
        i = int(np.argmin(areas))
        if areas[i] >= area_tol:
            break
        pts.pop(i)
    return pts


def dominant_angle(rings: list[list[tuple[float, float]]]) -> float:
    """Main wall direction (mod 90°), weighted by edge length."""
    hist = np.zeros(90)
    for pts in rings:
        for a, b in zip(pts, pts[1:] + pts[:1]):
            length = math.dist(a, b)
            deg = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 90
            hist[int(deg) % 90] += length
    smooth = np.convolve(np.r_[hist[-3:], hist, hist[:3]], np.ones(7), "valid")
    return math.radians(float(np.argmax(smooth)) + 0.5)


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def regularize(pts, theta0, snap_deg, merge_dist):
    """Snap near-orthogonal edges to the main directions, merge collinear runs, rebuild corners."""
    n = len(pts)
    lines = []  # [direction angle, point on line, start point, end point, length]
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        ang = math.atan2(b[1] - a[1], b[0] - a[0])
        snapped = theta0 + round((ang - theta0) / (math.pi / 2)) * (math.pi / 2)
        if abs(_wrap(ang - snapped)) <= math.radians(snap_deg):
            ang = snapped
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        lines.append([ang, mid, a, b, math.dist(a, b)])

    def offset(line, p):  # signed distance of p from the line
        ang, (mx, my) = line[0], line[1]
        return -(p[0] - mx) * math.sin(ang) + (p[1] - my) * math.cos(ang)

    merged = []
    for ln in lines:
        prev = merged[-1] if merged else None
        if prev and abs(_wrap(prev[0] - ln[0])) < 1e-6 and abs(offset(prev, ln[1])) < merge_dist:
            w = prev[4] + ln[4]
            shift = offset(prev, ln[1]) * ln[4] / w
            prev[1] = (prev[1][0] - shift * math.sin(prev[0]), prev[1][1] + shift * math.cos(prev[0]))
            prev[3], prev[4] = ln[3], w
        else:
            merged.append(list(ln))
    if len(merged) > 2 and abs(_wrap(merged[0][0] - merged[-1][0])) < 1e-6 and abs(offset(merged[-1], merged[0][1])) < merge_dist:
        last = merged.pop()
        merged[0][2], merged[0][4] = last[2], merged[0][4] + last[4]

    def project(line, p):
        ang, (mx, my) = line[0], line[1]
        t = (p[0] - mx) * math.cos(ang) + (p[1] - my) * math.sin(ang)
        return (mx + t * math.cos(ang), my + t * math.sin(ang))

    out = []
    m = len(merged)
    for i in range(m):
        l1, l2 = merged[i - 1], merged[i]
        joint = l2[2]
        diff = abs(_wrap(l1[0] - l2[0]))
        diff = min(diff, math.pi - diff)
        if diff > math.radians(15):
            # Corner: intersect the two lines.
            d1 = (math.cos(l1[0]), math.sin(l1[0]))
            d2 = (math.cos(l2[0]), math.sin(l2[0]))
            den = d1[0] * d2[1] - d1[1] * d2[0]
            dx, dy = l2[1][0] - l1[1][0], l2[1][1] - l1[1][1]
            t = (dx * d2[1] - dy * d2[0]) / den
            p = (l1[1][0] + t * d1[0], l1[1][1] + t * d1[1])
            if math.dist(p, joint) < 1.0:
                out.append(p)
                continue
        # Nearly parallel (a jog) or a far-away intersection: step between the two lines.
        out.append(project(l1, l1[3]))
        out.append(project(l2, joint))
    return out


def load_extras(path: Path) -> list[dict]:
    """Hand-drawn lines from a YAML file: [{name, layer, points: [[x, y], ...]}] in meters."""
    data = yaml.safe_load(Path(path).read_text()) or {}
    out = []
    for i, item in enumerate(data.get("lines", [])):
        pts = [(float(x), float(y)) for x, y in item["points"]]
        if len(pts) < 2:
            raise SystemExit(f"{path}: line {i + 1} needs at least 2 points")
        out.append({"name": str(item.get("name", "")), "layer": str(item.get("layer", "EXTRA")).upper(), "points": pts})
    return out


def trace(args: argparse.Namespace) -> None:
    gray = np.asarray(Image.open(args.image).convert("L")).astype(np.int16)
    classes = np.where(gray <= args.occ_max, 0, np.where(gray >= args.free_min, 1, 2))

    res, origin = args.resolution, (0.0, 0.0)
    if args.yaml:
        meta = yaml.safe_load(Path(args.yaml).read_text())
        res = float(meta["resolution"])
        origin = (float(meta["origin"][0]), float(meta["origin"][1]))
        if abs(float(meta["origin"][2])) > 1e-9:
            print("note: the map origin has a yaw; the plan ignores it")
    if args.cell_px <= 0:
        raise SystemExit("--cell-px must be positive")
    if args.cell_px == 1 and looks_zoomed(classes):
        print("warning: this image looks like a zoomed screenshot (pixels come in blocks). The plan's scale "
              "will be wrong unless you pass --cell-px (screen px per map cell), or better, use the map's "
              ".pgm and .yaml.")
    if not args.yaml and args.cell_px == 1:
        print(f"note: no --yaml, so {res} m per cell and origin (0, 0) are assumed")
    if args.cell_px != 1:
        classes = resample(classes, args.cell_px)
    print(f"{args.cell_px:g} image px per map cell -> grid {classes.shape[1]} x {classes.shape[0]} cells at {res} m")

    occ, free = classes == 0, classes == 1
    # Floor = explored free space with everything standing inside it filled in.
    floor = ndimage.binary_fill_holes(free)
    labels, n = ndimage.label(floor)
    sizes = ndimage.sum(floor, labels, range(1, n + 1))
    keep = [i + 1 for i, s in enumerate(sizes) if s * res * res >= args.min_area]
    floor = np.isin(labels, keep)
    # Smooth the outline: fill notches and cut thin spurs (laser rays through doorways).
    if args.smooth > 0:
        r = args.smooth
        yy, xx = np.mgrid[-r : r + 1, -r : r + 1]
        disk = xx * xx + yy * yy <= r * r
        floor = ndimage.binary_closing(np.pad(floor, r), structure=disk)[r:-r, r:-r]
        floor = ndimage.binary_opening(floor, structure=disk)
    floor = ndimage.binary_fill_holes(floor)
    # Walls are occupied cells outside the floor; distance to them in cells.
    walls = occ & ~floor
    dist = ndimage.distance_transform_edt(~walls)

    polys = mask_to_polygons(floor, res, origin).simplify(args.tolerance * res, preserve_topology=True)
    h = classes.shape[0]
    rings = []
    for poly in getattr(polys, "geoms", [polys]):
        for ring in (poly.exterior, *poly.interiors):
            pts = visvalingam(list(ring.coords)[:-1], args.notch * res * res)
            if len(pts) >= 3:
                rings.append(pts)
    if not args.no_square:
        theta0 = dominant_angle(rings)
        print(f"main wall direction {math.degrees(theta0):.1f}° (and every 90° from it)")
        rings = [regularize(r, theta0, args.snap, args.merge * res) for r in rings]

    def near_wall(x: float, y: float) -> bool:
        i = int((x - origin[0]) / res)
        j = int(h - (y - origin[1]) / res)
        if not (0 <= j < dist.shape[0] and 0 <= i < dist.shape[1]):
            return False
        return dist[min(max(j, 0), h - 1), i] <= args.wall_dist

    wall_runs: list[list[tuple[float, float]]] = []
    open_runs: list[list[tuple[float, float]]] = []
    for pts in rings:
        if True:
            n_pts = len(pts)
            flags = []
            for a in range(n_pts):
                seg = LineString([pts[a], pts[(a + 1) % n_pts]])
                steps = max(2, int(seg.length / (0.5 * res)))
                samples = [seg.interpolate(t / steps, normalized=True) for t in range(steps + 1)]
                # Probe just outside the floor: walls sit on the far side of the boundary.
                hits = sum(near_wall(p.x, p.y) for p in samples)
                flags.append(hits / len(samples) >= args.wall_fraction)
            # Group consecutive edges with the same flag into polylines.
            if all(flags) or not any(flags):
                (wall_runs if flags and flags[0] else open_runs).append(pts + [pts[0]])
                continue
            start = flags.index(not flags[0])
            order = [(start + a) % n_pts for a in range(n_pts)]
            run = [pts[order[0]]]
            current = flags[order[0]]
            for a in order:
                if flags[a] != current:
                    (wall_runs if current else open_runs).append(run)
                    run = [pts[a]]
                    current = flags[a]
                run.append(pts[(a + 1) % n_pts])
            (wall_runs if current else open_runs).append(run)

    def length(run):
        return sum(math.dist(run[i], run[i + 1]) for i in range(len(run) - 1))

    wall_runs = [r for r in wall_runs if length(r) >= args.min_wall]
    total = sum(length(r) for r in wall_runs)
    print(f"{len(wall_runs)} wall polylines, {total:.1f} m of wall; {len(open_runs)} open edges")

    doc = ezdxf.new("R2010", units=ezdxf.units.MM)
    doc.layers.add("WALLS", color=7, lineweight=50)
    doc.layers.add("UNEXPLORED_EDGES", color=8, linetype="DASHED")
    doc.layers.get("UNEXPLORED_EDGES").off()
    doc.layers.add("NOTES", color=2)
    msp = doc.modelspace()
    mm = lambda run: [(x * 1000.0, y * 1000.0) for x, y in run]  # noqa: E731
    for run in wall_runs:
        msp.add_lwpolyline(mm(run), close=run[0] == run[-1] and len(run) > 3, dxfattribs={"layer": "WALLS"})
    for run in open_runs:
        msp.add_lwpolyline(mm(run), dxfattribs={"layer": "UNEXPLORED_EDGES"})
    extras = load_extras(args.extra) if args.extra else []
    for item in extras:
        if item["layer"] not in doc.layers:
            doc.layers.add(item["layer"], color=4, lineweight=50)
        msp.add_lwpolyline(mm(item["points"]), dxfattribs={"layer": item["layer"]})
        if item["name"]:
            line = LineString(item["points"])
            mid = line.interpolate(0.5, normalized=True)
            a = line.interpolate(0.45, normalized=True)
            b = line.interpolate(0.55, normalized=True)
            angle = math.degrees(math.atan2(b.y - a.y, b.x - a.x))
            if angle > 90 or angle < -90:
                angle += 180
            msp.add_text(item["name"], height=200, dxfattribs={"layer": item["layer"], "rotation": angle}).set_placement(
                (mid.x * 1000, mid.y * 1000 + 150), align=TextEntityAlignment.BOTTOM_CENTER
            )
        print(f"added {item['name'] or 'line'} on layer {item['layer']} ({LineString(item['points']).length:.2f} m)")
    minx, miny, _, _ = polys.bounds
    note = f"Walls traced from {Path(args.image).name}, {res} m per cell" + ("" if args.yaml else " (assumed)")
    msp.add_text(note, height=250, dxfattribs={"layer": "NOTES"}).set_placement((minx * 1000, miny * 1000 - 600))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(args.out)
    print(f"wrote {args.out}")

    if args.preview:
        scale = 2
        img = Image.fromarray(np.where(classes == 0, 0, np.where(classes == 1, 254, 205)).astype(np.uint8))
        img = img.convert("RGB").resize((img.width * scale, img.height * scale), Image.NEAREST)
        draw = ImageDraw.Draw(img)
        to_px = lambda p: ((p[0] - origin[0]) / res * scale, (h - (p[1] - origin[1]) / res) * scale)  # noqa: E731
        for run in open_runs:
            draw.line([to_px(p) for p in run], fill=(120, 160, 230), width=2)
        for run in wall_runs:
            draw.line([to_px(p) for p in run], fill=(230, 60, 20), width=4)
        for item in extras:
            draw.line([to_px(p) for p in item["points"]], fill=(20, 150, 220), width=4)
        img.save(args.preview)
        print(f"wrote {args.preview}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path, help="map .pgm/.png, or a screenshot of one")
    parser.add_argument("--yaml", type=Path, help="map .yaml (gives resolution and origin)")
    parser.add_argument("--resolution", type=float, default=0.05, help="m per cell without --yaml")
    parser.add_argument("--cell-px", type=float, default=1.0,
                        help="image px per map cell: 1 for the map file, more for a zoomed screenshot")
    parser.add_argument("--out", type=Path, help="output .dxf (default: next to the image)")
    parser.add_argument("--preview", type=Path, help="also write a PNG with the traced walls")
    parser.add_argument("--extra", type=Path, help="YAML with hand-drawn lines to add (glass walls, doors)")
    parser.add_argument("--occ-max", type=int, default=100, help="gray value at or below = occupied")
    parser.add_argument("--free-min", type=int, default=250, help="gray value at or above = free")
    parser.add_argument("--min-area", type=float, default=2.0, help="drop free patches smaller than this (m²)")
    parser.add_argument("--smooth", type=int, default=4, help="smooth the outline with a disk of this radius, in cells")
    parser.add_argument("--tolerance", type=float, default=3.0, help="line simplification, in cells")
    parser.add_argument("--notch", type=float, default=100.0, help="drop bumps smaller than this, in cells²")
    parser.add_argument("--snap", type=float, default=12.0, help="square walls within this many degrees")
    parser.add_argument("--merge", type=float, default=4.0, help="merge parallel wall pieces within this many cells")
    parser.add_argument("--no-square", action="store_true", help="keep wall angles as traced")
    parser.add_argument("--wall-dist", type=float, default=3.0, help="edge counts as wall within this many cells")
    parser.add_argument("--wall-fraction", type=float, default=0.5, help="share of an edge that must touch a wall")
    parser.add_argument("--min-wall", type=float, default=0.3, help="drop wall pieces shorter than this (m)")
    args = parser.parse_args()
    args.out = args.out or args.image.with_suffix(".dxf")
    trace(args)


if __name__ == "__main__":
    main()
