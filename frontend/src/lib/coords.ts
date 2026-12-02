// Pixel <-> map-frame conversion. Must match docs/interfaces.md §3.2 and the backend's
// coordinate_transfer.py exactly.
//
// (u, v) is a continuous image coordinate: (0, 0) is the top-left corner of the map
// image, u grows to the right, v grows down. The map frame has its origin at the
// bottom-left of the image (shifted by `origin`), x to the right, y up.

export interface Pose2D {
  x: number;
  y: number;
  yaw: number;
}

export interface MapGeometry {
  resolution: number;
  /** [ox, oy, oyaw] from the map yaml. */
  origin: [number, number, number];
  width: number;
  height: number;
}

/** Continuous image coordinate -> map frame (meters). */
export function imageToMap(g: MapGeometry, u: number, v: number): [number, number] {
  const [ox, oy, oyaw] = g.origin;
  const mx = u * g.resolution;
  const my = (g.height - v) * g.resolution;
  const c = Math.cos(oyaw);
  const s = Math.sin(oyaw);
  return [ox + c * mx - s * my, oy + s * mx + c * my];
}

/** Map frame (meters) -> continuous image coordinate. Inverse of imageToMap. */
export function mapToImage(g: MapGeometry, x: number, y: number): [number, number] {
  const [ox, oy, oyaw] = g.origin;
  const dx = x - ox;
  const dy = y - oy;
  const c = Math.cos(oyaw);
  const s = Math.sin(oyaw);
  const mx = c * dx + s * dy;
  const my = -s * dx + c * dy;
  return [mx / g.resolution, g.height - my / g.resolution];
}

/** Map-frame position of the center of pixel column i, row j. */
export function pixelCenterToMap(g: MapGeometry, i: number, j: number): [number, number] {
  return imageToMap(g, i + 0.5, j + 0.5);
}

/**
 * Screen (SVG) angle, in radians, of a map-frame heading `yaw`.
 * SVG angles are measured from +u towards +v (clockwise on screen, because v points
 * down). A map heading θ becomes θ - oyaw in the image's own frame, and the v flip
 * negates it: φ = oyaw - θ.
 */
export function yawToScreenAngle(g: MapGeometry, yaw: number): number {
  return g.origin[2] - yaw;
}

/** Inverse of yawToScreenAngle. */
export function screenAngleToYaw(g: MapGeometry, angle: number): number {
  return g.origin[2] - angle;
}
