import { describe, expect, it } from 'vitest';
import {
  MapGeometry,
  imageToMap,
  mapToImage,
  pixelCenterToMap,
  screenAngleToYaw,
  yawToScreenAngle,
} from './coords';

const flat: MapGeometry = { resolution: 0.05, origin: [-10, -5, 0], width: 400, height: 300 };
const rotated: MapGeometry = { resolution: 0.05, origin: [1, 2, Math.PI / 2], width: 200, height: 100 };

function wrap(a: number): number {
  let r = a % (2 * Math.PI);
  if (r <= -Math.PI) r += 2 * Math.PI;
  if (r > Math.PI) r -= 2 * Math.PI;
  return r;
}

describe('imageToMap / mapToImage', () => {
  it('puts the map origin at the bottom-left image corner', () => {
    const [x, y] = imageToMap(flat, 0, flat.height);
    expect(x).toBeCloseTo(-10);
    expect(y).toBeCloseTo(-5);
  });

  it('flips the y axis (top of the image is the largest y)', () => {
    const [, yTop] = imageToMap(flat, 0, 0);
    const [, yBottom] = imageToMap(flat, 0, flat.height);
    expect(yTop).toBeCloseTo(-5 + flat.height * flat.resolution);
    expect(yTop).toBeGreaterThan(yBottom);
    // moving down the image (v +1 px) moves -res in y
    const [, y1] = imageToMap(flat, 10, 50);
    const [, y2] = imageToMap(flat, 10, 51);
    expect(y2 - y1).toBeCloseTo(-flat.resolution);
  });

  it('uses the pixel center for integer pixel indices', () => {
    const [x, y] = pixelCenterToMap(flat, 0, flat.height - 1);
    expect(x).toBeCloseTo(-10 + 0.025);
    expect(y).toBeCloseTo(-5 + 0.025);
  });

  it('round-trips for a zero origin yaw', () => {
    for (const [u, v] of [
      [0, 0],
      [12.3, 45.6],
      [399.9, 0.1],
      [200, 150],
    ]) {
      const [x, y] = imageToMap(flat, u, v);
      const [u2, v2] = mapToImage(flat, x, y);
      expect(u2).toBeCloseTo(u, 9);
      expect(v2).toBeCloseTo(v, 9);
    }
  });

  it('applies a non-zero origin yaw', () => {
    // u axis of the image points along +y in the map when oyaw = 90°
    const [x, y] = imageToMap(rotated, 10, rotated.height);
    expect(x).toBeCloseTo(1);
    expect(y).toBeCloseTo(2 + 10 * 0.05);
    // image "up" (decreasing v) points along -x
    const [x2, y2] = imageToMap(rotated, 0, rotated.height - 20);
    expect(x2).toBeCloseTo(1 - 20 * 0.05);
    expect(y2).toBeCloseTo(2);
  });

  it('round-trips for a non-zero origin yaw', () => {
    const g: MapGeometry = { resolution: 0.1, origin: [3.2, -1.5, 0.7], width: 123, height: 77 };
    for (const [x, y] of [
      [0, 0],
      [3.2, -1.5],
      [5.5, 4.25],
      [-2, 7],
    ]) {
      const [u, v] = mapToImage(g, x, y);
      const [x2, y2] = imageToMap(g, u, v);
      expect(x2).toBeCloseTo(x, 9);
      expect(y2).toBeCloseTo(y, 9);
    }
  });
});

describe('yaw on screen', () => {
  for (const g of [flat, rotated, { ...flat, origin: [0, 0, -0.4] as [number, number, number] }]) {
    it(`matches the direction of mapToImage (oyaw=${g.origin[2].toFixed(2)})`, () => {
      for (const yaw of [0, 0.5, Math.PI / 2, 2.5, -1.2]) {
        const [u0, v0] = mapToImage(g, 1, 1);
        const [u1, v1] = mapToImage(g, 1 + Math.cos(yaw), 1 + Math.sin(yaw));
        const expected = Math.atan2(v1 - v0, u1 - u0);
        expect(wrap(yawToScreenAngle(g, yaw) - expected)).toBeCloseTo(0, 9);
        expect(wrap(screenAngleToYaw(g, yawToScreenAngle(g, yaw)) - yaw)).toBeCloseTo(0, 9);
      }
    });
  }
});
