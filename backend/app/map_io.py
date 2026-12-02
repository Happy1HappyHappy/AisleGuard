"""Read maps saved by SLAM Toolbox / nav2 map_saver (a .yaml plus a .pgm or .png)."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass

import numpy as np
import yaml
from PIL import Image

# nav2 map_saver writes unknown cells as this gray value in trinary mode.
UNKNOWN_PIXEL = 205


@dataclass(frozen=True)
class MapYaml:
    image: str
    resolution: float
    origin: tuple[float, float, float]
    negate: bool = False
    occupied_thresh: float = 0.65
    free_thresh: float = 0.25
    mode: str = "trinary"


def parse_map_yaml(text: str | bytes) -> MapYaml:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"cannot parse map yaml: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("map yaml must be a mapping")
    missing = [key for key in ("resolution", "origin") if key not in data]
    if missing:
        raise ValueError(f"map yaml is missing: {', '.join(missing)}")
    try:
        resolution = float(data["resolution"])
        origin_list = [float(v) for v in data["origin"]]
    except (TypeError, ValueError) as exc:
        raise ValueError("resolution and origin must be numbers") from exc
    if resolution <= 0 or not math.isfinite(resolution):
        raise ValueError("resolution must be a positive number")
    if len(origin_list) == 2:
        origin_list.append(0.0)
    if len(origin_list) != 3:
        raise ValueError("origin must be [x, y, yaw]")
    occupied = float(data.get("occupied_thresh", 0.65))
    free = float(data.get("free_thresh", 0.25))
    if not 0.0 <= free < occupied <= 1.0:
        raise ValueError("need 0 <= free_thresh < occupied_thresh <= 1")
    return MapYaml(
        image=str(data.get("image", "")),
        resolution=resolution,
        origin=(origin_list[0], origin_list[1], origin_list[2]),
        negate=bool(int(data.get("negate", 0))),
        occupied_thresh=occupied,
        free_thresh=free,
        mode=str(data.get("mode", "trinary")).lower(),
    )


def load_map_image(data: bytes) -> Image.Image:
    """Load a PGM/PNG map as an 8-bit grayscale image."""
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:  # Pillow raises many different types
        raise ValueError(f"cannot read map image: {exc}") from exc
    if image.mode in ("I;16", "I;16B", "I"):
        arr = np.asarray(image, dtype=np.float64)
        peak = arr.max() if arr.size and arr.max() > 0 else 1.0
        image = Image.fromarray(np.clip(arr / peak * 255.0, 0, 255).astype(np.uint8), mode="L")
    elif image.mode != "L":
        image = image.convert("L")
    if image.width < 2 or image.height < 2:
        raise ValueError("map image is too small")
    return image


def classify_cells(pixels: np.ndarray, meta: MapYaml) -> tuple[np.ndarray, np.ndarray]:
    """Return (occupied, free) boolean arrays, shape (H, W), row 0 = top of the image.

    Follows nav2 map_server: occupancy = 1 - pixel/255 (or pixel/255 when negate).
    In trinary mode the map_saver gray value 205 always means unknown, whatever the
    thresholds say.
    """
    shade = pixels.astype(np.float64) / 255.0
    occupancy = shade if meta.negate else 1.0 - shade
    occupied = occupancy > meta.occupied_thresh
    free = occupancy < meta.free_thresh
    if meta.mode == "trinary":
        unknown = pixels == UNKNOWN_PIXEL
        occupied &= ~unknown
        free &= ~unknown
    return occupied, free
