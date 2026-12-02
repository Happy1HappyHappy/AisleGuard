import { describe, expect, it } from 'vitest';
import { defaultTransform, dxfToGeometry, fitTransform, localToImageMatrix, mapToPlan, planToMap, type XY } from './floorplan';
import { mapToImage } from './coords';
import type { MapMeta } from './api';
import demoPlanText from '../../../tools/demo_map/demo_plan.dxf?raw';

// tools/make_demo_plan.py draws the demo building in millimeters, turned 90° and moved away.
const EXPECTED = { scale: 0.001, rotation: Math.PI / 2, tx: 20, ty: -15 };
const toCad = (x: number, y: number): XY => [1000 * y + 15000, -1000 * x + 20000];

const demoMap: MapMeta = {
  id: 1,
  name: 'demo',
  resolution: 0.05,
  origin: [-0.5, -0.5, 0],
  width: 260,
  height: 180,
  image_url: '',
  dock_pose: null,
  created_at: '',
};

describe('plan transform', () => {
  it('round-trips between plan and map', () => {
    const t = { scale: 0.0025, rotation: 0.7, tx: -3, ty: 4.5 };
    const p: XY = [1234, -567];
    const back = mapToPlan(t, planToMap(t, p));
    expect(back[0]).toBeCloseTo(p[0], 6);
    expect(back[1]).toBeCloseTo(p[1], 6);
  });

  it('recovers the demo alignment from two point pairs', () => {
    const corners: XY[] = [
      [0, 0],
      [12, 8],
    ];
    const fit = fitTransform(corners.map((m) => ({ plan: toCad(m[0], m[1]), map: m })));
    expect(fit).not.toBeNull();
    expect(fit!.t.scale).toBeCloseTo(EXPECTED.scale, 9);
    expect(fit!.t.rotation).toBeCloseTo(EXPECTED.rotation, 9);
    expect(fit!.t.tx).toBeCloseTo(EXPECTED.tx, 6);
    expect(fit!.t.ty).toBeCloseTo(EXPECTED.ty, 6);
    expect(fit!.rms).toBeLessThan(1e-9);
  });

  it('keeps a fixed scale and reports the error of noisy pairs', () => {
    const pts: XY[] = [
      [0, 0],
      [12, 0],
      [12, 8],
    ];
    const pairs = pts.map((m, i) => ({ plan: toCad(m[0], m[1]), map: [m[0] + (i === 1 ? 0.06 : 0), m[1]] as XY }));
    const fit = fitTransform(pairs, 0.001)!;
    expect(fit.t.scale).toBe(0.001);
    expect(fit.rms).toBeGreaterThan(0.01);
    expect(fit.rms).toBeLessThan(0.06);
  });

  it('builds an SVG matrix that lands plan points on the right map pixels', () => {
    const m = localToImageMatrix(demoMap, EXPECTED).match(/[-\d.e]+/g)!.map(Number);
    const [cx, cy] = toCad(4, 3);
    const local: XY = [cx, -cy];
    const u = m[0] * local[0] + m[2] * local[1] + m[4];
    const v = m[1] * local[0] + m[3] * local[1] + m[5];
    const [eu, ev] = mapToImage(demoMap, 4, 3);
    expect(u).toBeCloseTo(eu, 6);
    expect(v).toBeCloseTo(ev, 6);
  });
});

describe('dxfToGeometry', () => {
  const geom = dxfToGeometry(demoPlanText);

  it('reads the drawing units and the extents of the building', () => {
    expect(geom.kind).toBe('dxf');
    expect(geom.unitMeters).toBe(0.001);
    // The building spans map x 0..12, y 0..8 (+ the dimension 0.9 m below it).
    const [x0, y0] = toCad(0, 8);
    const [x1, y1] = toCad(12, 0);
    expect(geom.bounds.minX).toBeLessThanOrEqual(x0 + 1);
    expect(geom.bounds.maxY).toBeGreaterThanOrEqual(y0 - 1);
    expect(geom.bounds.maxX).toBeLessThan(x0 + 9100);
    expect(geom.bounds.minY).toBeGreaterThan(y1 - 100);
    expect(geom.bounds.maxX).toBeGreaterThanOrEqual(x1 - 100);
  });

  it('draws blocks, text and curves but not layers that are off', () => {
    if (geom.kind !== 'dxf') throw new Error('expected dxf');
    expect(geom.texts.map((t) => t.text)).toEqual(expect.arrayContaining(['DOCK', 'WAREHOUSE', 'STAGING Area A']));
    expect(geom.segments).toBeGreaterThan(100);
    // The HIDDEN layer has one diagonal line from map (0,0) to (12,8).
    const [ax, ay] = toCad(0, 0);
    const [hx, hy] = toCad(12, 8);
    expect(geom.path).not.toContain(`M${ax.toFixed(2)} ${(-ay).toFixed(2)}L${hx.toFixed(2)} ${(-hy).toFixed(2)}`);
    // The door swing is an arc inside a rotated block: it must end 1.2 m from the hinge.
    const [hingeX, hingeY] = toCad(2.0, 8.0);
    const [swingX, swingY] = toCad(2.0, 9.2);
    expect(geom.path).toContain(`M${hingeX.toFixed(2)} ${(-hingeY).toFixed(2)}L${swingX.toFixed(2)} ${(-swingY).toFixed(2)}`);
    const dock = geom.texts.find((t) => t.text === 'DOCK')!;
    const [dx, dy] = toCad(0.95, 1.0);
    expect(dock.x).toBeCloseTo(dx, 0);
    expect(dock.y).toBeCloseTo(dy, 0);
  });

  it('starts DXF plans at their own scale, centered on the map', () => {
    const t = defaultTransform(geom, demoMap);
    expect(t.scale).toBe(0.001);
    expect(t.rotation).toBe(0);
  });
});
