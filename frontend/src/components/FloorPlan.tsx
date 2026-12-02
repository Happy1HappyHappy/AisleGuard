import { memo, useCallback, useEffect, useRef, useState } from 'react';
import type { ChangeEvent, FormEvent, PointerEvent as ReactPointerEvent } from 'react';
import * as api from '../lib/api';
import type { FloorPlan, MapMeta } from '../lib/api';
import { mapToImage } from '../lib/coords';
import { degToRad, radToDeg } from '../lib/geometry';
import { fmt } from '../lib/storage';
import {
  loadGeometry,
  localToImageMatrix,
  mapToPlan,
  planToMap,
  type PlanGeometry,
  type PlanTransform,
  type XY,
} from '../lib/floorplan';
import type { CanvasApi } from './MapCanvas';

// ---------------------------------------------------------------- data

export function useFloorPlan(map: MapMeta | null) {
  const [plan, setPlan] = useState<FloorPlan | null>(null);
  const [geom, setGeom] = useState<PlanGeometry | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mapId = map?.id ?? null;

  const load = useCallback(async () => {
    if (mapId === null) return;
    setLoading(true);
    try {
      const p = await api.getFloorPlan(mapId);
      setPlan(p);
      setGeom(p ? await loadGeometry(api.apiUrl(p.file_url)!, p.kind, p.filename) : null);
      setError(null);
    } catch (e) {
      setError(api.errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [mapId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => () => {
    if (geom?.kind === 'image') URL.revokeObjectURL(geom.url);
  }, [geom]);

  return { plan, setPlan, geom, loading, error, setError, reload: load };
}

export function planCenter(geom: PlanGeometry): XY {
  const b = geom.bounds;
  return [(b.minX + b.maxX) / 2, (b.minY + b.maxY) / 2];
}

/** Same transform, moved so the plan point `p` lands on the map point `q`. */
export function placeAt(t: PlanTransform, p: XY, q: XY): PlanTransform {
  const now = planToMap(t, p);
  return { ...t, tx: t.tx + q[0] - now[0], ty: t.ty + q[1] - now[1] };
}

/** Rotate / scale about the plan point `p`, which stays where it is. */
export function aroundPoint(t: PlanTransform, p: XY, change: Partial<Pick<PlanTransform, 'rotation' | 'scale'>>): PlanTransform {
  const fixed = planToMap(t, p);
  return placeAt({ ...t, ...change }, p, fixed);
}

// ---------------------------------------------------------------- drawing

/** The plan itself, in map image pixels (inside MapCanvas). Memoized: panning doesn't rebuild it. */
export const PlanDrawing = memo(function PlanDrawing({
  map,
  geom,
  transform,
  opacity,
  recolor,
}: {
  map: MapMeta;
  geom: PlanGeometry;
  transform: PlanTransform;
  opacity: number;
  recolor: boolean;
}) {
  const matrix = localToImageMatrix(map, transform);
  if (geom.kind === 'image') {
    return (
      <g transform={matrix} opacity={opacity} pointerEvents="none">
        <image
          href={geom.url}
          x={0}
          y={0}
          width={geom.width}
          height={geom.height}
          preserveAspectRatio="none"
          filter={recolor ? 'url(#ag-plan-lines)' : undefined}
        />
      </g>
    );
  }
  return (
    <g transform={matrix} opacity={opacity} pointerEvents="none" className="plan">
      <path d={geom.path} className="plan-lines" vectorEffect="non-scaling-stroke" />
      {geom.texts.map((t, i) => (
        <text
          key={i}
          x={t.x}
          y={-t.y}
          fontSize={t.height}
          textAnchor={t.anchor}
          dominantBaseline={t.baseline}
          transform={t.rotation ? `rotate(${-t.rotation} ${t.x} ${-t.y})` : undefined}
          className="plan-text"
        >
          {t.text}
        </text>
      ))}
    </g>
  );
});

export interface PlanPair {
  plan: XY;
  map: XY | null;
}

/** Outline, handles and matched point pairs while aligning (inside MapCanvas). */
export function PlanAlignOverlay({
  map,
  geom,
  transform,
  capi,
  pairs,
  scaleLocked,
  onChange,
}: {
  map: MapMeta;
  geom: PlanGeometry;
  transform: PlanTransform;
  capi: CanvasApi;
  pairs: PlanPair[];
  scaleLocked: boolean;
  onChange(t: PlanTransform, done: boolean): void;
}) {
  const s = capi.scale;
  const b = geom.bounds;
  const px = (p: XY) => {
    const [x, y] = planToMap(transform, p);
    return mapToImage(map, x, y);
  };
  const corners: XY[] = [
    [b.minX, b.minY],
    [b.maxX, b.minY],
    [b.maxX, b.maxY],
    [b.minX, b.maxY],
  ];
  const outline = corners.map((c) => px(c).map((v) => v.toFixed(2)).join(',')).join(' ');
  const center = planCenter(geom);
  const [cu, cv] = px(center);
  const right = px([b.maxX, center[1]]);
  const dir = [right[0] - cu, right[1] - cv];
  const len = Math.hypot(dir[0], dir[1]) || 1;
  const rot: XY = [right[0] + (dir[0] / len) * (36 / s), right[1] + (dir[1] / len) * (36 / s)];
  const corner = px([b.maxX, b.maxY]);

  const toMap = (u: number, v: number): XY => {
    // image pixel -> map frame, through the inverse of mapToImage
    const res = map.resolution;
    const [ox, oy, oyaw] = map.origin;
    const mx = u * res;
    const my = (map.height - v) * res;
    return [ox + Math.cos(oyaw) * mx - Math.sin(oyaw) * my, oy + Math.sin(oyaw) * mx + Math.cos(oyaw) * my];
  };

  const startRotate = (e: ReactPointerEvent) => {
    const start = transform;
    const c = planToMap(start, center);
    const [u0, v0] = capi.toImage(e.clientX, e.clientY);
    const p0 = toMap(u0, v0);
    const a0 = Math.atan2(p0[1] - c[1], p0[0] - c[0]);
    const at = (u: number, v: number) => {
      const p = toMap(u, v);
      const a = Math.atan2(p[1] - c[1], p[0] - c[0]);
      return aroundPoint(start, center, { rotation: start.rotation + a - a0 });
    };
    capi.startDrag(e, { move: (u, v) => onChange(at(u, v), false), end: (u, v) => onChange(at(u, v), true) });
  };

  const startScale = (e: ReactPointerEvent) => {
    const start = transform;
    const c = planToMap(start, center);
    const [u0, v0] = capi.toImage(e.clientX, e.clientY);
    const p0 = toMap(u0, v0);
    const d0 = Math.hypot(p0[0] - c[0], p0[1] - c[1]) || 1;
    const at = (u: number, v: number) => {
      const p = toMap(u, v);
      const k = Math.max(0.05, Math.hypot(p[0] - c[0], p[1] - c[1]) / d0);
      return aroundPoint(start, center, { scale: start.scale * k });
    };
    capi.startDrag(e, { move: (u, v) => onChange(at(u, v), false), end: (u, v) => onChange(at(u, v), true) });
  };

  return (
    <g className="plan-align">
      <polygon points={outline} className="plan-frame" vectorEffect="non-scaling-stroke" />
      <line x1={cu} y1={cv} x2={rot[0]} y2={rot[1]} className="plan-arm" vectorEffect="non-scaling-stroke" />
      <circle cx={cu} cy={cv} r={4 / s} className="plan-center" />
      <circle cx={rot[0]} cy={rot[1]} r={9 / s} className="plan-handle" vectorEffect="non-scaling-stroke" onPointerDown={startRotate}>
        <title>Drag to turn the plan</title>
      </circle>
      {!scaleLocked && (
        <rect
          x={corner[0] - 7 / s}
          y={corner[1] - 7 / s}
          width={14 / s}
          height={14 / s}
          className="plan-handle"
          vectorEffect="non-scaling-stroke"
          onPointerDown={startScale}
        >
          <title>Drag to resize the plan</title>
        </rect>
      )}
      {pairs.map((p, i) => {
        const a = px(p.plan);
        const m = p.map ? mapToImage(map, p.map[0], p.map[1]) : null;
        return (
          <g key={i} className="pair">
            {m && <line x1={a[0]} y1={a[1]} x2={m[0]} y2={m[1]} className="pair-link" vectorEffect="non-scaling-stroke" />}
            <circle cx={a[0]} cy={a[1]} r={7 / s} className="pair-plan" vectorEffect="non-scaling-stroke" />
            {m && <circle cx={m[0]} cy={m[1]} r={7 / s} className="pair-map" vectorEffect="non-scaling-stroke" />}
            <text x={a[0] + 10 / s} y={a[1] - 10 / s} fontSize={12 / s} className="pair-num">
              {i + 1}
            </text>
          </g>
        );
      })}
    </g>
  );
}

// ---------------------------------------------------------------- side panel

interface CardProps {
  map: MapMeta;
  plan: FloorPlan | null;
  geom: PlanGeometry | null;
  loading: boolean;
  error: string | null;
  aligning: boolean;
  draft: PlanTransform | null;
  savedTransform: PlanTransform | null;
  scaleLocked: boolean;
  pairs: PlanPair[];
  picking: 'plan' | 'map' | null;
  pairRms: number | null;
  recolor: boolean;
  busy: boolean;
  onUpload(file: File): void;
  onRemove(): void;
  onStartAlign(): void;
  onDraft(t: PlanTransform): void;
  onSave(): void;
  onCancel(): void;
  onReset(): void;
  onScaleLocked(v: boolean): void;
  onPick(): void;
  onClearPairs(): void;
  onOpacity(v: number): void;
  onRecolor(v: boolean): void;
  onDockFromPlan(pose: { x: number; y: number; yaw: number }): void;
}

function NumberField({
  label,
  value,
  digits,
  unit,
  step,
  onCommit,
}: {
  label: string;
  value: number;
  digits: number;
  unit: string;
  step: number;
  onCommit(v: number): void;
}) {
  const [text, setText] = useState(value.toFixed(digits));
  const focused = useRef(false);
  useEffect(() => {
    if (!focused.current) setText(value.toFixed(digits));
  }, [value, digits]);
  const commit = () => {
    const v = Number(text);
    if (Number.isFinite(v)) onCommit(v);
    else setText(value.toFixed(digits));
  };
  return (
    <label className="field">
      <span>{label}</span>
      <span className="input-unit stepper">
        <button type="button" className="step" aria-label={`Decrease ${label}`} onClick={() => onCommit(value - step)}>
          −
        </button>
        <input
          value={text}
          inputMode="decimal"
          onFocus={() => (focused.current = true)}
          onBlur={() => {
            focused.current = false;
            commit();
          }}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commit();
          }}
        />
        <span>{unit}</span>
        <button type="button" className="step" aria-label={`Increase ${label}`} onClick={() => onCommit(value + step)}>
          +
        </button>
      </span>
    </label>
  );
}

export function FloorPlanCard(props: CardProps) {
  const { map, plan, geom, loading, error, aligning, draft, savedTransform, busy } = props;
  const fileRef = useRef<HTMLInputElement>(null);
  const [dockX, setDockX] = useState('');
  const [dockY, setDockY] = useState('');
  const [dockFacing, setDockFacing] = useState('0');
  const [dockErr, setDockErr] = useState<string | null>(null);

  const pickFile = (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = '';
    if (f) props.onUpload(f);
  };
  const fileInput = (
    <input ref={fileRef} type="file" accept=".dxf,.png,.jpg,.jpeg,.svg" onChange={pickFile} className="visually-hidden" tabIndex={-1} />
  );

  if (!plan) {
    return (
      <section className="card">
        <h2 className="card-title">Floor plan</h2>
        <p className="muted small">
          Show a CAD drawing (DXF) or an image of the floor plan over this map, so you can place the dock and zones against a drawing you
          trust. Only people see it; the robot keeps using the map.
        </p>
        {error && <p className="error-text small">{error}</p>}
        <button type="button" onClick={() => fileRef.current?.click()} disabled={busy || loading}>
          Upload floor plan
        </button>
        <p className="faint small">.dxf (ASCII), .png, .jpg or .svg, up to 25 MB. Save DWG drawings as DXF first.</p>
        {fileInput}
      </section>
    );
  }

  const unit = geom?.unitLabel ?? (geom?.kind === 'image' ? 'px' : 'units');
  const t = draft ?? savedTransform;
  const center = geom ? planCenter(geom) : null;
  const centerMap = t && center ? planToMap(t, center) : null;
  const scalePct = t && geom?.unitMeters ? (t.scale / geom.unitMeters) * 100 : null;

  const setDock = (e: FormEvent) => {
    e.preventDefault();
    if (!savedTransform) return;
    const x = Number(dockX);
    const y = Number(dockY);
    const f = Number(dockFacing);
    if (![x, y, f].every(Number.isFinite) || dockX.trim() === '' || dockY.trim() === '') {
      setDockErr('Enter the dock position in plan coordinates.');
      return;
    }
    setDockErr(null);
    const [mx, my] = planToMap(savedTransform, [x, y]);
    props.onDockFromPlan({ x: mx, y: my, yaw: savedTransform.rotation + degToRad(f) });
  };

  return (
    <section className={`card${aligning ? ' card-active' : ''}`}>
      <div className="card-head">
        <h2 className="card-title">Floor plan</h2>
        <span className={`tag ${savedTransform ? 'tag-clear' : 'tag-warn'}`}>{savedTransform ? 'Aligned' : 'Not aligned yet'}</span>
      </div>
      <p className="small">
        <strong>{plan.filename}</strong>
        <span className="muted">
          {' '}
          · {plan.kind === 'dxf' ? `DXF${geom?.unitLabel ? `, ${geom.unitLabel}` : ', no units'}` : 'image'}
          {geom?.kind === 'dxf' && geom.truncated ? ' · very large, partly drawn' : ''}
        </span>
      </p>
      {loading && <p className="muted small">Loading the plan…</p>}
      {error && <p className="error-text small">{error}</p>}

      {geom && !aligning && (
        <>
          <label className="field">
            <span>Opacity</span>
            <input
              type="range"
              min={0.1}
              max={1}
              step={0.05}
              value={plan.opacity}
              onChange={(e) => props.onOpacity(Number(e.target.value))}
              aria-label="Floor plan opacity"
            />
          </label>
          {geom.kind === 'image' && (
            <label className="check small">
              <input type="checkbox" checked={props.recolor} onChange={(e) => props.onRecolor(e.target.checked)} />
              Show dark lines in amber (clearer on the navy map)
            </label>
          )}
          <div className="row wrap">
            <button type="button" className="primary" onClick={props.onStartAlign} disabled={busy}>
              {savedTransform ? 'Adjust alignment' : 'Align with the map'}
            </button>
            <button type="button" onClick={() => fileRef.current?.click()} disabled={busy}>
              Replace
            </button>
            <button type="button" className="danger" onClick={props.onRemove} disabled={busy}>
              Remove
            </button>
          </div>
        </>
      )}

      {geom && aligning && t && centerMap && (
        <div className="stack">
          <p className="small">
            Drag the plan to move it and the round handle to turn it. Arrow keys nudge 5 cm (Shift: 50 cm), <kbd>[</kbd> <kbd>]</kbd>{' '}
            turn 0.5° (Shift: 5°). Mouse wheel zooms; the middle button pans.
          </p>
          <div className="field-row">
            <NumberField label="Center x" value={centerMap[0]} digits={2} unit="m" step={0.05} onCommit={(v) => props.onDraft(placeAt(t, center!, [v, centerMap[1]]))} />
            <NumberField label="Center y" value={centerMap[1]} digits={2} unit="m" step={0.05} onCommit={(v) => props.onDraft(placeAt(t, center!, [centerMap[0], v]))} />
          </div>
          <div className="field-row">
            <NumberField
              label="Rotation"
              value={radToDeg(t.rotation)}
              digits={1}
              unit="°"
              step={0.5}
              onCommit={(v) => props.onDraft(aroundPoint(t, center!, { rotation: degToRad(v) }))}
            />
            {scalePct !== null ? (
              <NumberField
                label="Scale"
                value={scalePct}
                digits={2}
                unit="%"
                step={0.1}
                onCommit={(v) => v > 0 && !props.scaleLocked && props.onDraft(aroundPoint(t, center!, { scale: (v / 100) * geom.unitMeters! }))}
              />
            ) : (
              <NumberField
                label={`Scale (mm per ${unit})`}
                value={t.scale * 1000}
                digits={3}
                unit="mm"
                step={t.scale * 10}
                onCommit={(v) => v > 0 && !props.scaleLocked && props.onDraft(aroundPoint(t, center!, { scale: v / 1000 }))}
              />
            )}
          </div>
          <label className="check small">
            <input type="checkbox" checked={props.scaleLocked} onChange={(e) => props.onScaleLocked(e.target.checked)} />
            {geom.unitMeters ? `Keep the drawing's scale (1 ${geom.unitLabel} = ${geom.unitMeters} m)` : 'Lock the scale'}
          </label>

          <div className="pair-box">
            <strong className="small">Match points</strong>
            <p className="muted small">
              Click a corner on the plan, then the same corner on the map. Two pairs place the plan; more pairs average out the error.
            </p>
            <div className="row wrap">
              <button type="button" className={props.picking ? 'active' : ''} onClick={props.onPick} aria-pressed={!!props.picking}>
                {props.picking === 'plan'
                  ? `Click pair ${props.pairs.filter((p) => p.map).length + 1} on the plan…`
                  : props.picking === 'map'
                    ? 'Now click the same spot on the map…'
                    : props.pairs.length
                      ? 'Add a pair'
                      : 'Start matching'}
              </button>
              {props.pairs.length > 0 && (
                <button type="button" className="small" onClick={props.onClearPairs}>
                  Clear pairs
                </button>
              )}
            </div>
            {props.pairRms !== null && (
              <p className={`small ${props.pairRms > 0.15 ? 'error-text' : 'muted'}`}>
                {props.pairs.filter((p) => p.map).length} pairs, average mismatch {fmt(props.pairRms, 2)} m
                {props.pairRms > 0.15 ? ': check that each pair really is the same spot.' : '.'}
              </p>
            )}
          </div>

          <div className="row wrap">
            <button type="button" className="primary" onClick={props.onSave} disabled={busy}>
              Save alignment
            </button>
            <button type="button" onClick={props.onCancel} disabled={busy}>
              Cancel
            </button>
            <span className="spacer" />
            <button type="button" className="small" onClick={props.onReset} disabled={busy}>
              Reset
            </button>
          </div>
        </div>
      )}

      {geom?.kind === 'dxf' && !aligning && savedTransform && (
        <form className="pair-box" onSubmit={setDock}>
          <strong className="small">Place the dock by plan coordinates</strong>
          <p className="muted small">
            Type where the robot sits on the dock, as measured on the drawing ({unit}), and which way it faces on the drawing (0° = the
            drawing's +x axis).
          </p>
          <div className="field-row">
            <label className="field">
              <span>X ({unit})</span>
              <input value={dockX} onChange={(e) => setDockX(e.target.value)} inputMode="decimal" />
            </label>
            <label className="field">
              <span>Y ({unit})</span>
              <input value={dockY} onChange={(e) => setDockY(e.target.value)} inputMode="decimal" />
            </label>
            <label className="field">
              <span>Facing (°)</span>
              <input value={dockFacing} onChange={(e) => setDockFacing(e.target.value)} inputMode="decimal" />
            </label>
          </div>
          {dockErr && <p className="error-text small">{dockErr}</p>}
          <div className="row wrap">
            <button type="submit" disabled={busy}>
              Set dock here
            </button>
            {map.dock_pose && (
              <span className="muted small">
                Now:{' '}
                {(() => {
                  const p = mapToPlan(savedTransform, [map.dock_pose.x, map.dock_pose.y]);
                  const f = ((radToDeg(map.dock_pose.yaw - savedTransform.rotation) % 360) + 360) % 360;
                  return `${fmt(p[0], 0)}, ${fmt(p[1], 0)} ${unit}, facing ${fmt(f, 0)}°`;
                })()}
              </span>
            )}
          </div>
        </form>
      )}
      {fileInput}
    </section>
  );
}
