from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.coordinate_transfer import MapGeometry, OccupancyGrid  # noqa: E402


def make_grid(
    walls: list[tuple[float, float, float, float]],
    *,
    resolution: float = 0.05,
    origin: tuple[float, float] = (-1.0, -1.0),
    size: tuple[float, float] = (8.0, 6.0),
    border: float = 0.1,
) -> OccupancyGrid:
    """Room of `size` meters starting at `origin`, with a wall border and extra wall boxes.

    Each wall is (xmin, ymin, xmax, ymax) in map-frame meters.
    """
    width = int(round(size[0] / resolution))
    height = int(round(size[1] / resolution))
    geometry = MapGeometry(resolution, origin[0], origin[1], 0.0, width, height)
    cols, rows = np.meshgrid(np.arange(width), np.arange(height))
    x, y = geometry.cell_to_world(cols, rows)
    occupied = np.zeros((height, width), dtype=bool)
    ox, oy = origin
    occupied |= (x < ox + border) | (x > ox + size[0] - border)
    occupied |= (y < oy + border) | (y > oy + size[1] - border)
    for xmin, ymin, xmax, ymax in walls:
        occupied |= (x >= xmin) & (x <= xmax) & (y >= ymin) & (y <= ymax)
    return OccupancyGrid(geometry, occupied, ~occupied)


@pytest.fixture
def room() -> OccupancyGrid:
    """8 x 6 m room; interior is x in [-0.9, 6.9], y in [-0.9, 4.9]."""
    return make_grid([])
