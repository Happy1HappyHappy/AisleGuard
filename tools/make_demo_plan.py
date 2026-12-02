#!/usr/bin/env python3
"""Write a CAD floor plan (.dxf, millimeters) of the demo building from make_demo_map.py.

Use it to try the floor-plan layer: upload it on the demo map and align it by hand. Like a
real drawing, it is not in the robot's map frame: it is in millimeters, its origin is far
away and it is turned 90°, so the alignment the dashboard should end up with is

    scale 0.001, rotation 90°, tx 20.0 m, ty -15.0 m

    .venv/bin/pip install ezdxf
    .venv/bin/python tools/make_demo_plan.py      # -> tools/demo_map/demo_plan.dxf
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment

# map frame (meters) -> drawing (millimeters): turn -90°, then move the origin away.
OFFSET = (15000.0, 20000.0)


def to_cad(x: float, y: float) -> tuple[float, float]:
    return (1000.0 * y + OFFSET[0], -1000.0 * x + OFFSET[1])


def cad_angle(deg_in_map: float) -> float:
    return deg_in_map - 90.0


def box(msp, x0, y0, x1, y1, layer):
    pts = [to_cad(x0, y0), to_cad(x1, y0), to_cad(x1, y1), to_cad(x0, y1)]
    msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": layer})


def line(msp, a, b, layer):
    msp.add_line(to_cad(*a), to_cad(*b), dxfattribs={"layer": layer})


def label(msp, text, x, y, height=250, layer="TEXT", angle=0.0):
    msp.add_text(text, height=height, dxfattribs={"layer": layer, "rotation": cad_angle(angle)}).set_placement(
        to_cad(x, y), align=TextEntityAlignment.MIDDLE_CENTER
    )


def build(doc) -> None:
    for name, color in [("WALLS", 7), ("DOORS", 3), ("FURNITURE", 5), ("TEXT", 2), ("DIMS", 8), ("HIDDEN", 1)]:
        doc.layers.add(name, color=color)
    doc.layers.get("HIDDEN").off()
    msp = doc.modelspace()

    # Exterior walls, 100 mm thick, with the emergency exit opening in the top wall.
    t = 0.1
    outer = [(2.0, 8.0), (0.0, 8.0), (0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (3.2, 8.0)]
    inner = [(2.0, 8.0 - t), (t, 8.0 - t), (t, t), (12.0 - t, t), (12.0 - t, 8.0 - t), (3.2, 8.0 - t)]
    msp.add_lwpolyline([to_cad(*p) for p in outer], dxfattribs={"layer": "WALLS"})
    msp.add_lwpolyline([to_cad(*p) for p in inner], dxfattribs={"layer": "WALLS"})
    line(msp, (2.0, 8.0), (2.0, 8.0 - t), "WALLS")
    line(msp, (3.2, 8.0), (3.2, 8.0 - t), "WALLS")

    # Partition wall with a 1.2 m doorway.
    for y0, y1 in [(t, 3.0), (4.2, 8.0 - t)]:
        box(msp, 5.0, y0, 5.0 + t, y1, "WALLS")

    # Door block: leaf + 90° swing, inserted at the exit (opens outward).
    door = doc.blocks.new("DOOR_1200")
    door.add_line((0, 0), (0, 1200), dxfattribs={"layer": "DOORS"})
    door.add_arc((0, 0), 1200, 0, 90, dxfattribs={"layer": "DOORS"})
    msp.add_blockref("DOOR_1200", to_cad(2.0, 8.0), dxfattribs={"layer": "DOORS", "rotation": cad_angle(0.0)})

    # Pillar, rack, fire cabinet.
    box(msp, 8.0, 5.0, 8.4, 5.4, "WALLS")
    line(msp, (8.0, 5.0), (8.4, 5.4), "WALLS")
    line(msp, (8.0, 5.4), (8.4, 5.0), "WALLS")
    box(msp, 9.5, 0.1, 11.9, 0.7, "FURNITURE")
    label(msp, "RACK R1", 10.7, 0.4, 180)
    box(msp, 0.1, 4.5, 0.6, 6.0, "FURNITURE")
    label(msp, "FIRE CAB.", 0.35, 5.25, 140, angle=90.0)
    msp.add_circle(to_cad(0.35, 4.2), 120, dxfattribs={"layer": "FURNITURE"})  # extinguisher
    label(msp, "EXT", 0.75, 4.2, 120)

    # Charging dock against the left wall, and where the robot sits on it.
    dock = doc.blocks.new("TB4_DOCK")
    dock.add_lwpolyline([(0, -170), (100, -170), (100, 170), (0, 170)], close=True)
    dock.add_lwpolyline([(100, -100), (250, -100), (250, 100), (100, 100)], close=True)
    msp.add_blockref("TB4_DOCK", to_cad(0.1, 1.0), dxfattribs={"layer": "FURNITURE", "rotation": cad_angle(0.0)})
    msp.add_circle(to_cad(0.45, 1.0), 170, dxfattribs={"layer": "FURNITURE"})  # robot footprint, docked
    label(msp, "DOCK", 0.95, 1.0, 160)

    # Room names, exit sign, a dimension, and a curved floor marking.
    msp.add_mtext("STAGING\\PArea A", dxfattribs={"layer": "TEXT", "char_height": 300,
                                                  "rotation": cad_angle(0.0)}).set_location(
        to_cad(2.5, 2.0), attachment_point=ezdxf.enums.MTextEntityAlignment.MIDDLE_CENTER
    )
    label(msp, "WAREHOUSE", 8.5, 3.0, 350)
    label(msp, "EMERGENCY EXIT", 2.6, 7.4, 180)
    dim = msp.add_aligned_dim(p1=to_cad(0.0, -0.6), p2=to_cad(12.0, -0.6), distance=-300,
                              dxfattribs={"layer": "DIMS"})
    dim.render()
    fit = [to_cad(6.0, 6.5), to_cad(7.0, 7.2), to_cad(8.5, 6.8), to_cad(10.0, 7.4)]
    msp.add_spline(fit, dxfattribs={"layer": "FURNITURE"})

    # On a layer that is turned off: must not show up in the dashboard.
    line(msp, (0.0, 0.0), (12.0, 8.0), "HIDDEN")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "demo_map" / "demo_plan.dxf")
    args = parser.parse_args()
    doc = ezdxf.new("R2010", setup=True, units=ezdxf.units.MM)
    build(doc)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(args.out)
    s, rot, tx, ty = 0.001, 90.0, *(-0.001 * v for v in (-OFFSET[1], OFFSET[0]))
    print(f"wrote {args.out}  (expected alignment: scale {s}, rotation {rot}°, tx {tx:.1f} m, ty {ty:.1f} m)")
    assert math.isclose(tx, 20.0) and math.isclose(ty, -15.0)


if __name__ == "__main__":
    main()
