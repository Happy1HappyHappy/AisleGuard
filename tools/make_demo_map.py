#!/usr/bin/env python3
"""Write a demo map (.pgm + .yaml) in the same format SLAM Toolbox / map_saver produce.

Useful for trying the dashboard before you have a real SLAM map.

    .venv/bin/python tools/make_demo_map.py            # -> tools/demo_map/demo.{pgm,yaml}

Suggested dock pose for this map: x=0.45, y=1.0, yaw=pi (docked against the left wall).
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image

RES = 0.05
ORIGIN = (-0.5, -0.5)
SIZE = (13.0, 9.0)  # meters, including unknown margin

FREE, OCCUPIED, UNKNOWN = 254, 0, 205


def build() -> np.ndarray:
    w, h = int(SIZE[0] / RES), int(SIZE[1] / RES)
    cols, rows = np.meshgrid(np.arange(w), np.arange(h))
    x = ORIGIN[0] + (cols + 0.5) * RES
    y = ORIGIN[1] + (h - rows - 0.5) * RES
    img = np.full((h, w), UNKNOWN, dtype=np.uint8)

    def box(x0, y0, x1, y1, value):
        img[(x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)] = value

    box(0.0, 0.0, 12.0, 8.0, FREE)                     # building interior
    t = 0.1
    box(0.0, 0.0, 12.0, t, OCCUPIED)                   # outer walls
    box(0.0, 8.0 - t, 12.0, 8.0, OCCUPIED)
    box(0.0, 0.0, t, 8.0, OCCUPIED)
    box(12.0 - t, 0.0, 12.0, 8.0, OCCUPIED)
    box(5.0, 0.0, 5.0 + t, 8.0, OCCUPIED)              # partition wall ...
    box(5.0, 3.0, 5.0 + t, 4.2, FREE)                  # ... with a 1.2 m doorway
    box(2.0, 8.0 - t, 3.2, 8.0, FREE)                  # emergency exit door (opening)
    box(2.0, 8.0, 3.2, 8.1, OCCUPIED)                  # door leaf just outside
    box(8.0, 5.0, 8.4, 5.4, OCCUPIED)                  # pillar
    box(9.5, 0.1, 11.9, 0.7, OCCUPIED)                 # shelves along the bottom wall
    box(0.1, 4.5, 0.6, 6.0, OCCUPIED)                  # cabinet on the left wall
    box(0.1, 0.9, 0.2, 1.1, OCCUPIED)                  # the dock itself
    return img


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "demo_map")
    parser.add_argument("--name", default="demo")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    pgm = args.out / f"{args.name}.pgm"
    Image.fromarray(build(), mode="L").save(pgm, format="PPM")
    (args.out / f"{args.name}.yaml").write_text(
        f"image: {pgm.name}\nmode: trinary\nresolution: {RES}\n"
        f"origin: [{ORIGIN[0]}, {ORIGIN[1]}, 0.0]\nnegate: 0\n"
        "occupied_thresh: 0.65\nfree_thresh: 0.25\n"
    )
    print(f"wrote {pgm} and {pgm.with_suffix('.yaml')}")


if __name__ == "__main__":
    main()
