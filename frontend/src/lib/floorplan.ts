// Floor plan layer: load a DXF or image plan, and the plan <-> map-frame transform.
// See docs/interfaces.md §3.8 for the coordinate conventions.
import DxfParser from 'dxf-parser';
import type { MapMeta } from './api';
import { imageToMap, mapToImage } from './coords';

export type XY = [number, number];

/** map = scale · R(rotation) · plan + (tx, ty) */
export interface PlanTransform {
  scale: number;
  rotation: number;
  tx: number;
  ty: number;
}

export interface PlanText {
  x: number;
  y: number;
  height: number;
  /** degrees, counter-clockwise, in plan coordinates */
  rotation: number;
  text: string;
  anchor: 'start' | 'middle' | 'end';
  baseline: 'auto' | 'central' | 'hanging';
}

export type PlanGeometry =
  | {
      kind: 'dxf';
      /** SVG path data in *local* coordinates (plan x, -plan y). */
      path: string;
      texts: PlanText[];
      bounds: { minX: number; minY: number; maxX: number; maxY: number };
      /** Map meters per drawing unit from $INSUNITS, or null when the file doesn't say. */
      unitMeters: number | null;
      unitLabel: string | null;
      segments: number;
      truncated: boolean;
    }
  | {
      kind: 'image';
      url: string;
      width: number;
      height: number;
      bounds: { minX: number; minY: number; maxX: number; maxY: number };
      unitMeters: null;
      unitLabel: null;
    };

// ---------------------------------------------------------------- transform math

export function planToMap(t: PlanTransform, p: XY): XY {
  const c = Math.cos(t.rotation);
  const s = Math.sin(t.rotation);
  return [t.scale * (c * p[0] - s * p[1]) + t.tx, t.scale * (s * p[0] + c * p[1]) + t.ty];
}

export function mapToPlan(t: PlanTransform, q: XY): XY {
  const c = Math.cos(t.rotation);
  const s = Math.sin(t.rotation);
  const dx = (q[0] - t.tx) / t.scale;
  const dy = (q[1] - t.ty) / t.scale;
  return [c * dx + s * dy, -s * dx + c * dy];
}

/** SVG matrix(a b c d e f) taking local plan coordinates (x, -y) to map image pixels. */
export function localToImageMatrix(map: MapMeta, t: PlanTransform): string {
  const img = (local: XY) => {
    const [x, y] = planToMap(t, [local[0], -local[1]]);
    return mapToImage(map, x, y);
  };
  const o = img([0, 0]);
  const ex = img([1, 0]);
  const ey = img([0, 1]);
  return `matrix(${ex[0] - o[0]} ${ex[1] - o[1]} ${ey[0] - o[0]} ${ey[1] - o[1]} ${o[0]} ${o[1]})`;
}

/** Centered on the map, at the drawing's own scale if known, else filling most of the map. */
export function defaultTransform(geom: PlanGeometry, map: MapMeta): PlanTransform {
  const b = geom.bounds;
  const w = Math.max(b.maxX - b.minX, 1e-9);
  const h = Math.max(b.maxY - b.minY, 1e-9);
  const mapW = map.width * map.resolution;
  const mapH = map.height * map.resolution;
  const scale = geom.unitMeters ?? Math.min(mapW / w, mapH / h) * 0.9;
  const [cx, cy] = imageToMap(map, map.width / 2, map.height / 2);
  const mid: XY = [(b.minX + b.maxX) / 2, (b.minY + b.maxY) / 2];
  return { scale, rotation: 0, tx: cx - scale * mid[0], ty: cy - scale * mid[1] };
}

/**
 * Least-squares similarity transform from point pairs (plan point -> map point).
 * With `fixedScale`, only rotation and offset are fitted. Needs 2+ pairs.
 */
export function fitTransform(pairs: { plan: XY; map: XY }[], fixedScale?: number): { t: PlanTransform; rms: number } | null {
  if (pairs.length < 2) return null;
  const n = pairs.length;
  const pc: XY = [pairs.reduce((s, p) => s + p.plan[0], 0) / n, pairs.reduce((s, p) => s + p.plan[1], 0) / n];
  const qc: XY = [pairs.reduce((s, p) => s + p.map[0], 0) / n, pairs.reduce((s, p) => s + p.map[1], 0) / n];
  let a = 0;
  let b = 0;
  let pp = 0;
  for (const { plan, map } of pairs) {
    const px = plan[0] - pc[0];
    const py = plan[1] - pc[1];
    const qx = map[0] - qc[0];
    const qy = map[1] - qc[1];
    a += px * qx + py * qy;
    b += px * qy - py * qx;
    pp += px * px + py * py;
  }
  if (pp < 1e-12) return null;
  const rotation = Math.atan2(b, a);
  const scale = fixedScale ?? Math.hypot(a, b) / pp;
  const c = Math.cos(rotation);
  const s = Math.sin(rotation);
  const t: PlanTransform = {
    scale,
    rotation,
    tx: qc[0] - scale * (c * pc[0] - s * pc[1]),
    ty: qc[1] - scale * (s * pc[0] + c * pc[1]),
  };
  const err = pairs.reduce((sum, p) => {
    const m = planToMap(t, p.plan);
    return sum + (m[0] - p.map[0]) ** 2 + (m[1] - p.map[1]) ** 2;
  }, 0);
  return { t, rms: Math.sqrt(err / n) };
}

// ---------------------------------------------------------------- DXF

// $INSUNITS codes -> meters per unit
const UNITS: Record<number, [number, string]> = {
  1: [0.0254, 'in'],
  2: [0.3048, 'ft'],
  4: [0.001, 'mm'],
  5: [0.01, 'cm'],
  6: [1, 'm'],
  14: [0.1, 'dm'],
};

const MAX_SEGMENTS = 400_000;

type Affine = [number, number, number, number, number, number]; // x' = a x + c y + e, y' = b x + d y + f
const IDENTITY: Affine = [1, 0, 0, 1, 0, 0];

function compose(m: Affine, n: Affine): Affine {
  // m ∘ n
  return [
    m[0] * n[0] + m[2] * n[1],
    m[1] * n[0] + m[3] * n[1],
    m[0] * n[2] + m[2] * n[3],
    m[1] * n[2] + m[3] * n[3],
    m[0] * n[4] + m[2] * n[5] + m[4],
    m[1] * n[4] + m[3] * n[5] + m[5],
  ];
}

const apply = (m: Affine, x: number, y: number): XY => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]];

interface DxfPoint {
  x: number;
  y: number;
  bulge?: number;
}
// dxf-parser's entity typing is loose; read fields defensively.
type DxfEntity = Record<string, unknown> & { type: string; layer?: string };

function arcPoints(cx: number, cy: number, r: number, a0: number, a1: number): XY[] {
  let sweep = a1 - a0;
  while (sweep <= 0) sweep += 2 * Math.PI;
  const n = Math.max(4, Math.ceil((sweep / (2 * Math.PI)) * 64));
  const pts: XY[] = [];
  for (let i = 0; i <= n; i++) {
    const a = a0 + (sweep * i) / n;
    pts.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
  }
  return pts;
}

/** Points of a polyline, with bulges (arc segments) flattened. */
function polylinePoints(verts: DxfPoint[], closed: boolean): XY[] {
  const out: XY[] = [];
  const n = verts.length;
  const last = closed ? n : n - 1;
  for (let i = 0; i < last; i++) {
    const p = verts[i];
    const q = verts[(i + 1) % n];
    if (i === 0) out.push([p.x, p.y]);
    const bulge = p.bulge ?? 0;
    if (Math.abs(bulge) < 1e-9) {
      out.push([q.x, q.y]);
      continue;
    }
    const theta = 4 * Math.atan(bulge);
    const chord = Math.hypot(q.x - p.x, q.y - p.y);
    const r = chord / (2 * Math.sin(Math.abs(theta) / 2));
    const mx = (p.x + q.x) / 2;
    const my = (p.y + q.y) / 2;
    const h = Math.sqrt(Math.max(r * r - (chord / 2) ** 2, 0)) * Math.sign(bulge) * (Math.abs(theta) > Math.PI ? -1 : 1);
    const nx = -(q.y - p.y) / chord;
    const ny = (q.x - p.x) / chord;
    const cx = mx + nx * h;
    const cy = my + ny * h;
    const a0 = Math.atan2(p.y - cy, p.x - cx);
    const steps = Math.max(2, Math.ceil((Math.abs(theta) / (2 * Math.PI)) * 64));
    for (let k = 1; k <= steps; k++) {
      const a = a0 + (theta * k) / steps;
      out.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
    }
  }
  if (n === 1) out.push([verts[0].x, verts[0].y]);
  return out;
}

/** Points along a B-spline (de Boor), or through its fit points. */
function splinePoints(e: DxfEntity): XY[] {
  const ctrl = (e.controlPoints as DxfPoint[] | undefined) ?? [];
  const knots = (e.knotValues as number[] | undefined) ?? [];
  const degree = (e.degreeOfSplineCurve as number | undefined) ?? 3;
  const weights = (e.weights as number[] | undefined) ?? [];
  if (ctrl.length > degree && knots.length === ctrl.length + degree + 1) {
    const lo = knots[degree];
    const hi = knots[knots.length - degree - 1];
    const samples = Math.max(16, ctrl.length * 8);
    const pts: XY[] = [];
    for (let i = 0; i <= samples; i++) {
      const u = lo + ((hi - lo) * i) / samples;
      let k = degree;
      while (k < ctrl.length - 1 && u >= knots[k + 1]) k++;
      const d = Array.from({ length: degree + 1 }, (_, j) => {
        const c = ctrl[k - degree + j];
        const w = weights[k - degree + j] ?? 1;
        return [c.x * w, c.y * w, w];
      });
      for (let r = 1; r <= degree; r++) {
        for (let j = degree; j >= r; j--) {
          const idx = k - degree + j;
          const den = knots[idx + degree - r + 1] - knots[idx];
          const alpha = den === 0 ? 0 : (u - knots[idx]) / den;
          d[j] = [0, 1, 2].map((m) => (1 - alpha) * d[j - 1][m] + alpha * d[j][m]);
        }
      }
      pts.push([d[degree][0] / d[degree][2], d[degree][1] / d[degree][2]]);
    }
    return pts;
  }
  const fit = (e.fitPoints as DxfPoint[] | undefined) ?? ctrl;
  return fit.map((p) => [p.x, p.y]);
}

function cleanMText(raw: string): string {
  return raw
    .replace(/\\P/g, '\n')
    .replace(/\\[A-Za-z][^;\\{}]*;/g, '')
    .replace(/[{}]/g, '')
    .replace(/\\~/g, ' ')
    .trim();
}

const MTEXT_ANCHOR: Record<number, [PlanText['anchor'], PlanText['baseline']]> = {
  1: ['start', 'hanging'],
  2: ['middle', 'hanging'],
  3: ['end', 'hanging'],
  4: ['start', 'central'],
  5: ['middle', 'central'],
  6: ['end', 'central'],
  7: ['start', 'auto'],
  8: ['middle', 'auto'],
  9: ['end', 'auto'],
};

export function dxfToGeometry(text: string): PlanGeometry {
  const dxf = new DxfParser().parseSync(text);
  if (!dxf) throw new Error('The DXF file could not be read.');
  const header = (dxf.header ?? {}) as Record<string, unknown>;
  const unit = UNITS[Number(header.$INSUNITS)] ?? null;
  const layers = ((dxf.tables as unknown as { layer?: { layers?: Record<string, { visible?: boolean; frozen?: boolean }> } })?.layer?.layers) ?? {};
  const blocks = (dxf.blocks ?? {}) as unknown as Record<string, { entities?: DxfEntity[]; position?: DxfPoint }>;

  const parts: string[] = [];
  const texts: PlanText[] = [];
  let segments = 0;
  let truncated = false;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  const grow = (x: number, y: number) => {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
  };

  const stroke = (m: Affine, pts: XY[], closed = false) => {
    if (pts.length < 2 || truncated) return;
    if (segments + pts.length > MAX_SEGMENTS) {
      truncated = true;
      return;
    }
    let d = '';
    pts.forEach(([x, y], i) => {
      const [px, py] = apply(m, x, y);
      grow(px, py);
      d += `${i ? 'L' : 'M'}${px.toFixed(2)} ${(-py).toFixed(2)}`;
    });
    parts.push(closed ? `${d}Z` : d);
    segments += pts.length;
  };

  const hidden = (layer?: string) => {
    const l = layer ? layers[layer] : undefined;
    return !!l && (l.visible === false || l.frozen === true);
  };

  const rotOf = (m: Affine) => (Math.atan2(m[1], m[0]) * 180) / Math.PI;
  const scaleOf = (m: Affine) => Math.hypot(m[0], m[1]);

  const walk = (entities: DxfEntity[] | undefined, m: Affine, depth: number) => {
    if (!entities || depth > 8) return;
    for (const e of entities) {
      if (hidden(e.layer) || e.inPaperSpace) continue;
      const v = (e.vertices as DxfPoint[] | undefined) ?? [];
      switch (e.type) {
        case 'LINE':
          if (v.length >= 2) stroke(m, [[v[0].x, v[0].y], [v[1].x, v[1].y]]);
          break;
        case 'LWPOLYLINE':
        case 'POLYLINE': {
          const closed = !!e.shape;
          stroke(m, polylinePoints(v, closed), closed);
          break;
        }
        case 'CIRCLE': {
          const c = e.center as DxfPoint;
          stroke(m, arcPoints(c.x, c.y, e.radius as number, 0, 2 * Math.PI), true);
          break;
        }
        case 'ARC': {
          const c = e.center as DxfPoint;
          stroke(m, arcPoints(c.x, c.y, e.radius as number, e.startAngle as number, e.endAngle as number));
          break;
        }
        case 'ELLIPSE': {
          const c = e.center as DxfPoint;
          const major = e.majorAxisEndPoint as DxfPoint;
          const ratio = (e.axisRatio as number) ?? 1;
          const a0 = (e.startAngle as number) ?? 0;
          let a1 = (e.endAngle as number) ?? 2 * Math.PI;
          if (a1 <= a0) a1 += 2 * Math.PI;
          const ang = Math.atan2(major.y, major.x);
          const ra = Math.hypot(major.x, major.y);
          const rb = ra * ratio;
          const n = Math.max(8, Math.ceil(((a1 - a0) / (2 * Math.PI)) * 64));
          const pts: XY[] = [];
          for (let i = 0; i <= n; i++) {
            const t = a0 + ((a1 - a0) * i) / n;
            const x = ra * Math.cos(t);
            const y = rb * Math.sin(t);
            pts.push([c.x + x * Math.cos(ang) - y * Math.sin(ang), c.y + x * Math.sin(ang) + y * Math.cos(ang)]);
          }
          stroke(m, pts);
          break;
        }
        case 'SPLINE':
          stroke(m, splinePoints(e), !!e.closed);
          break;
        case 'SOLID':
        case '3DFACE':
          if (v.length >= 3) stroke(m, v.map((p) => [p.x, p.y] as XY), true);
          break;
        case 'INSERT': {
          const block = blocks[e.name as string];
          if (!block) break;
          const pos = (e.position as DxfPoint) ?? { x: 0, y: 0 };
          const base = block.position ?? { x: 0, y: 0 };
          const sx = (e.xScale as number) ?? 1;
          const sy = (e.yScale as number) ?? 1;
          const r = (((e.rotation as number) ?? 0) * Math.PI) / 180;
          const c = Math.cos(r);
          const s = Math.sin(r);
          // translate(pos) · rotate(r) · scale(sx, sy) · translate(-base)
          const local: Affine = [c * sx, s * sx, -s * sy, c * sy, 0, 0];
          const withBase = compose(local, [1, 0, 0, 1, -base.x, -base.y]);
          withBase[4] += pos.x;
          withBase[5] += pos.y;
          walk(block.entities, compose(m, withBase), depth + 1);
          break;
        }
        case 'DIMENSION': {
          const block = blocks[e.block as string];
          if (block) walk(block.entities, m, depth + 1);
          break;
        }
        case 'TEXT':
        case 'ATTRIB': {
          const raw = String(e.text ?? '').trim();
          if (!raw) break;
          const aligned = ((e.halign as number) || (e.valign as number)) && e.endPoint;
          const p = (aligned ? e.endPoint : e.startPoint) as DxfPoint;
          const [x, y] = apply(m, p.x, p.y);
          const halign = (e.halign as number) ?? 0;
          const valign = (e.valign as number) ?? 0;
          grow(x, y);
          texts.push({
            x,
            y,
            height: ((e.textHeight as number) ?? 1) * scaleOf(m),
            rotation: ((e.rotation as number) ?? 0) + rotOf(m),
            text: raw,
            anchor: halign === 1 || halign === 4 ? 'middle' : halign === 2 ? 'end' : 'start',
            baseline: valign === 2 ? 'central' : valign === 3 ? 'hanging' : 'auto',
          });
          break;
        }
        case 'MTEXT': {
          const raw = cleanMText(String(e.text ?? ''));
          if (!raw) break;
          const p = e.position as DxfPoint;
          const [x, y] = apply(m, p.x, p.y);
          const [anchor, baseline] = MTEXT_ANCHOR[(e.attachmentPoint as number) ?? 1] ?? ['start', 'hanging'];
          grow(x, y);
          texts.push({
            x,
            y,
            height: ((e.height as number) ?? 1) * scaleOf(m),
            rotation: ((e.rotation as number) ?? 0) + rotOf(m),
            text: raw.split('\n')[0] + (raw.includes('\n') ? ` ${raw.split('\n').slice(1).join(' ')}` : ''),
            anchor,
            baseline,
          });
          break;
        }
        default:
          break;
      }
    }
  };

  walk(dxf.entities as unknown as DxfEntity[], IDENTITY, 0);
  if (!Number.isFinite(minX)) throw new Error('The DXF file has nothing to draw in model space.');
  return {
    kind: 'dxf',
    path: parts.join(''),
    texts,
    bounds: { minX, minY, maxX, maxY },
    unitMeters: unit ? unit[0] : null,
    unitLabel: unit ? unit[1] : null,
    segments,
    truncated,
  };
}

// ---------------------------------------------------------------- images

function svgSize(text: string): [number, number] | null {
  const svg = text.match(/<svg\b[^>]*>/i)?.[0];
  if (!svg) return null;
  const num = (name: string) => {
    const m = svg.match(new RegExp(`\\b${name}\\s*=\\s*["']\\s*([\\d.]+)`, 'i'));
    return m ? Number(m[1]) : null;
  };
  const w = num('width');
  const h = num('height');
  if (w && h) return [w, h];
  const vb = svg.match(/viewBox\s*=\s*["']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)/i);
  return vb ? [Number(vb[1]), Number(vb[2])] : null;
}

function imageSize(url: string): Promise<[number, number]> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve([img.naturalWidth, img.naturalHeight]);
    img.onerror = () => reject(new Error('The floor plan image could not be loaded.'));
    img.src = url;
  });
}

/** Fetch the uploaded file and turn it into something the map can draw. */
export async function loadGeometry(fileUrl: string, kind: 'dxf' | 'image', filename: string): Promise<PlanGeometry> {
  const res = await fetch(fileUrl);
  if (!res.ok) throw new Error(`Could not download the floor plan (${res.status}).`);
  if (kind === 'dxf') return dxfToGeometry(await res.text());
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  let size: [number, number] | null = null;
  if (/\.svg$/i.test(filename)) size = svgSize(await blob.text());
  if (!size || !size[0] || !size[1]) size = await imageSize(url);
  const [width, height] = size;
  return { kind: 'image', url, width, height, bounds: { minX: 0, minY: -height, maxX: width, maxY: 0 }, unitMeters: null, unitLabel: null };
}
