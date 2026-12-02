#!/usr/bin/env python3
"""Mark hand-drawn lines (glass walls and doors) as occupied cells in a map image.

LiDAR passes through glass, so SLAM leaves glass walls out of the map, and Nav2 then plans
straight through them. This burns the lines of an extras file (the same YAML that
tools/map_to_dxf.py --extra reads, map-frame meters) into the map as walls `--width` wide.
Keep the untouched SLAM output and write the edited map next to it:

    .venv/bin/python tools/add_map_obstacles.py --yaml maps/floor.yaml \\
        --image maps/floor_slam.pgm --extra maps/floor_extra.yaml --out maps/floor.pgm

The map's .yaml (resolution, origin, thresholds) stays the same. Copy both files to the
robot and upload the new map in the dashboard; zones are per map, so draw them there.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
import yaml
from PIL import Image
from shapely.geometry import LineString, Point
from shapely.prepared import prep


def burn(gray: np.ndarray, meta: dict, lines: list[dict], width: float) -> tuple[np.ndarray, int]:
    """Copy of `gray` with every cell whose center is within width/2 of a line set occupied."""
    res = float(meta["resolution"])
    ox, oy, oyaw = (float(v) for v in meta["origin"])
    occupied_value = 255 if int(meta.get("negate", 0)) else 0
    h, w = gray.shape
    out = gray.copy()
    changed = 0
    c, s = math.cos(oyaw), math.sin(oyaw)
    for line in lines:
        shape = LineString(line["points"]).buffer(width / 2, cap_style="round")
        fast = prep(shape)
        minx, miny, maxx, maxy = shape.bounds
        # Map frame -> cell indices: undo the origin yaw, then divide by the resolution.
        corners = [((x - ox) * c + (y - oy) * s, -(x - ox) * s + (y - oy) * c)
                   for x in (minx, maxx) for y in (miny, maxy)]
        gx0 = max(0, int(min(p[0] for p in corners) / res) - 1)
        gx1 = min(w - 1, int(max(p[0] for p in corners) / res) + 1)
        gy0 = max(0, int(min(p[1] for p in corners) / res) - 1)
        gy1 = min(h - 1, int(max(p[1] for p in corners) / res) + 1)
        for gy in range(gy0, gy1 + 1):
            row = h - 1 - gy  # image row 0 is the top (largest y)
            for gx in range(gx0, gx1 + 1):
                mx, my = (gx + 0.5) * res, (gy + 0.5) * res
                x, y = ox + mx * c - my * s, oy + mx * s + my * c
                if fast.contains(Point(x, y)) and out[row, gx] != occupied_value:
                    out[row, gx] = occupied_value
                    changed += 1
    return out, changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yaml", type=Path, required=True, help="the map's .yaml (resolution, origin)")
    parser.add_argument("--image", type=Path, required=True, help="map image to start from (.pgm/.png)")
    parser.add_argument("--extra", type=Path, required=True, help="YAML with the lines to mark")
    parser.add_argument("--out", type=Path, required=True, help="where to write the edited .pgm")
    parser.add_argument("--width", type=float, default=0.15, help="wall thickness to draw, meters")
    parser.add_argument("--layer", action="append", help="only lines on this layer (repeatable)")
    args = parser.parse_args()

    meta = yaml.safe_load(args.yaml.read_text())
    gray = np.asarray(Image.open(args.image).convert("L"))
    data = yaml.safe_load(args.extra.read_text()) or {}
    lines = [
        {"name": item.get("name", ""), "points": [(float(x), float(y)) for x, y in item["points"]]}
        for item in data.get("lines", [])
        if not args.layer or str(item.get("layer", "EXTRA")).upper() in {l.upper() for l in args.layer}
    ]
    if not lines:
        raise SystemExit("no lines to mark")
    out, changed = burn(gray, meta, lines, args.width)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out, mode="L").save(args.out, format="PPM" if args.out.suffix.lower() == ".pgm" else None)
    names = ", ".join(l["name"] or "line" for l in lines)
    print(f"marked {names}: {changed} cells set occupied ({args.width:.2f} m wide) -> {args.out}")


if __name__ == "__main__":
    main()
