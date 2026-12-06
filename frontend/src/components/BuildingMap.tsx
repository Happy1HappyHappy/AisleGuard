import { useId } from 'react';
import * as api from '../lib/api';
import type { Checkpoint, MapMeta, SafeArea } from '../lib/api';
import { mapToImage, type Pose2D } from '../lib/coords';
import { fovPolygon, type XY } from '../lib/geometry';
import { FOV_DEG, FOV_RANGE_M } from '../lib/constants';

/**
 * Shared SVG defs. Render once near the root: the occupancy-grid PNG is grayscale
 * (free = white, wall = black, unknown = gray), and this filter recolors it into the
 * dashboard's navy floor-plan look (free = navy, wall = pale blue, unknown = deep navy).
 */
export function MapDefs() {
  return (
    <svg width="0" height="0" style={{ position: 'absolute' }} aria-hidden="true" focusable="false">
      <defs>
        <filter id="ag-map-navy" colorInterpolationFilters="sRGB">
          <feComponentTransfer>
            <feFuncR type="table" tableValues="0.863 0.62 0.34 0.059 0.059 0.090" />
            <feFuncG type="table" tableValues="0.906 0.68 0.40 0.153 0.153 0.212" />
            <feFuncB type="table" tableValues="0.961 0.78 0.55 0.278 0.278 0.373" />
          </feComponentTransfer>
        </filter>
        {/* Floor plan images: dark ink becomes amber lines, light paper becomes transparent. */}
        <filter id="ag-plan-lines" colorInterpolationFilters="sRGB">
          <feColorMatrix
            type="matrix"
            values="0 0 0 0 1  0 0 0 0 0.784  0 0 0 0 0.341  -0.2126 -0.7152 -0.0722 0 1"
            result="ink"
          />
          <feComposite in="ink" in2="SourceAlpha" operator="in" />
        </filter>
      </defs>
    </svg>
  );
}

export type CpStatus = 'clear' | 'blocked' | 'unreachable' | 'pending' | 'target';

interface Props {
  map: MapMeta;
  areas: SafeArea[];
  checkpoints?: Checkpoint[];
  status?: Map<number, CpStatus>;
  /** Label next to blocked checkpoints (defaults to the zone name). */
  labelFor?(cp: Checkpoint): string;
  robot?: { pose: { x: number; y: number }; label?: string } | null;
  showRoute?: boolean;
  /** Obstacle-aware route from GET /api/maps/{id}/route; straight lines without it. */
  route?: api.PatrolRoute | null;
  showFov?: boolean;
  highlightAreaId?: number | null;
  /** Map-frame point to mark in orange (where the obstruction was found). */
  hit?: { x: number; y: number } | null;
  /** LiDAR points to draw (map frame): the whole scan, and the ones inside the zone. */
  scan?: XY[];
  scanInside?: XY[];
  /** Zoom to these zones instead of everything on the map. */
  focusAreaIds?: number[];
  aspect?: number;
  ariaLabel: string;
  className?: string;
}

function routePoints(map: MapMeta, cps: Checkpoint[]): XY[] {
  const ordered = cps.filter((c) => c.pose).sort((a, b) => a.order - b.order || a.id - b.id);
  const pts: XY[] = ordered.map((c) => [c.pose!.x, c.pose!.y]);
  if (map.dock_pose && pts.length) {
    const d: XY = [map.dock_pose.x, map.dock_pose.y];
    return [d, ...pts, d];
  }
  return pts;
}

/** Read-only floor plan with zones, checkpoints, the robot and the patrol route. */
export function BuildingMap({
  map,
  areas,
  checkpoints = [],
  status,
  labelFor,
  robot,
  showRoute,
  route,
  showFov,
  highlightAreaId,
  hit,
  scan,
  scanInside,
  focusAreaIds,
  aspect = 16 / 10,
  ariaLabel,
  className,
}: Props) {
  const gridId = useId().replace(/:/g, '');
  const px = (x: number, y: number) => mapToImage(map, x, y);

  // ---- choose the view: everything that matters, padded, at the requested aspect ratio
  const focus = focusAreaIds?.length ? areas.filter((a) => focusAreaIds.includes(a.id)) : areas;
  const focusCps = focusAreaIds?.length ? checkpoints.filter((c) => focusAreaIds.includes(c.area_id)) : checkpoints;
  const pts: XY[] = [];
  for (const a of focus) for (const [x, y] of a.polygon) pts.push(px(x, y));
  for (const c of focusCps) if (c.pose) pts.push(px(c.pose.x, c.pose.y));
  if (!focusAreaIds?.length && map.dock_pose) pts.push(px(map.dock_pose.x, map.dock_pose.y));
  if (hit) pts.push(px(hit.x, hit.y));
  if (robot) pts.push(px(robot.pose.x, robot.pose.y));

  let x0 = 0;
  let y0 = 0;
  let w = map.width;
  let h = map.height;
  if (pts.length) {
    const us = pts.map((p) => p[0]);
    const vs = pts.map((p) => p[1]);
    const pad = (focusAreaIds?.length ? 0.8 : 1.2) / map.resolution;
    x0 = Math.min(...us) - pad;
    y0 = Math.min(...vs) - pad;
    w = Math.max(...us) + pad - x0;
    h = Math.max(...vs) + pad - y0;
    const minSide = 3 / map.resolution;
    if (w < minSide) {
      x0 -= (minSide - w) / 2;
      w = minSide;
    }
    if (h < minSide / aspect) {
      y0 -= (minSide / aspect - h) / 2;
      h = minSide / aspect;
    }
  }
  if (w / h > aspect) {
    const nh = w / aspect;
    y0 -= (nh - h) / 2;
    h = nh;
  } else {
    const nw = h * aspect;
    x0 -= (nw - w) / 2;
    w = nw;
  }

  // Marker sizes are a fraction of the view width, so they look the same on any card.
  const k = w / 40;
  const poly = (p: XY[]) =>
    p
      .map(([x, y]) => {
        const [u, v] = px(x, y);
        return `${u.toFixed(1)},${v.toFixed(1)}`;
      })
      .join(' ');
  const grid = 1 / map.resolution;

  return (
    <svg
      className={`building-map${className ? ` ${className}` : ''}`}
      viewBox={`${x0} ${y0} ${w} ${h}`}
      preserveAspectRatio="xMidYMid meet"
      role="img"
      aria-label={ariaLabel}
      style={{ aspectRatio: String(aspect) }}
    >
      <defs>
        <pattern id={`g${gridId}`} width={grid} height={grid} patternUnits="userSpaceOnUse">
          <path d={`M ${grid} 0 L 0 0 0 ${grid}`} fill="none" stroke="rgba(220,231,245,0.08)" strokeWidth={k * 0.06} />
        </pattern>
      </defs>
      <rect x={x0} y={y0} width={w} height={h} className="bm-backdrop" />
      <image
        href={api.apiUrl(map.image_url) ?? undefined}
        x={0}
        y={0}
        width={map.width}
        height={map.height}
        preserveAspectRatio="none"
        filter="url(#ag-map-navy)"
        style={{ imageRendering: 'pixelated' }}
      />
      <rect x={x0} y={y0} width={w} height={h} fill={`url(#g${gridId})`} />

      {areas.map((a) => (
        <polygon
          key={a.id}
          className={`bm-zone${a.id === highlightAreaId ? ' highlight' : ''}`}
          points={poly(a.polygon)}
          strokeWidth={k * (a.id === highlightAreaId ? 0.18 : 0.12)}
          strokeDasharray={`${k * 0.4} ${k * 0.25}`}
        />
      ))}

      {showFov &&
        checkpoints.map((c) =>
          c.pose ? <polygon key={`f${c.id}`} className="bm-fov" points={poly(fovPolygon(c.pose, FOV_DEG, FOV_RANGE_M))} strokeWidth={k * 0.08} /> : null,
        )}

      {showRoute &&
        (route?.legs.length
          ? route.legs.map((leg, i) => (
              <polyline
                key={i}
                className={leg.reachable ? 'bm-route' : 'bm-route bm-route-bad'}
                points={poly(leg.points)}
                strokeWidth={k * 0.12}
                strokeDasharray={`${k * 0.35} ${k * 0.3}`}
              />
            ))
          : (
              <polyline
                className="bm-route"
                points={poly(routePoints(map, checkpoints))}
                strokeWidth={k * 0.12}
                strokeDasharray={`${k * 0.35} ${k * 0.3}`}
              />
            ))}

      {scan?.map(([x, y], i) => {
        const [u, v] = px(x, y);
        return <circle key={`s${i}`} cx={u} cy={v} r={k * 0.13} className="bm-scan" />;
      })}
      {scanInside?.map(([x, y], i) => {
        const [u, v] = px(x, y);
        return <circle key={`i${i}`} cx={u} cy={v} r={k * 0.2} className="bm-scan-inside" />;
      })}

      {map.dock_pose && !focusAreaIds?.length && <DockMark pose={map.dock_pose} px={px} k={k} />}

      {checkpoints.map((c) => {
        if (!c.pose) return null;
        const [u, v] = px(c.pose.x, c.pose.y);
        const st = status?.get(c.id) ?? 'pending';
        const label = labelFor ? labelFor(c) : areas.find((a) => a.id === c.area_id)?.name ?? '';
        return <CpMark key={c.id} u={u} v={v} k={k} status={st} label={st === 'blocked' ? label : undefined} />;
      })}

      {hit &&
        (() => {
          const [u, v] = px(hit.x, hit.y);
          return (
            <g className="bm-hit">
              <circle cx={u} cy={v} r={k * 0.9} className="bm-hit-glow" />
              <circle cx={u} cy={v} r={k * 0.45} className="bm-hit-dot" strokeWidth={k * 0.12} />
            </g>
          );
        })()}

      {robot &&
        (() => {
          const [u, v] = px(robot.pose.x, robot.pose.y);
          const r = k * 0.72;
          return (
            <g className="bm-robot">
              <circle cx={u} cy={v} r={r + k * 0.14} className="bm-robot-halo" />
              <circle cx={u} cy={v} r={r} className="bm-robot-body" strokeWidth={k * 0.12} />
              <circle cx={u} cy={v} r={r * 0.45} className="bm-robot-eye" strokeWidth={k * 0.1} />
              {robot.label && <Chip u={u} v={v - r - k * 0.9} k={k} text={robot.label} tone="light" />}
            </g>
          );
        })()}
    </svg>
  );
}

function Chip({ u, v, k, text, tone, anchor = 'middle' }: { u: number; v: number; k: number; text: string; tone: 'light' | 'orange'; anchor?: 'middle' | 'end' }) {
  const fs = k * 0.62;
  const tw = text.length * fs * 0.6 + k * 0.6;
  const th = fs * 1.5;
  const x = anchor === 'middle' ? u - tw / 2 : u - tw;
  return (
    <g className={`bm-chip bm-chip-${tone}`}>
      <rect x={x} y={v - th / 2} width={tw} height={th} rx={k * 0.2} />
      <text x={x + tw / 2} y={v} fontSize={fs} textAnchor="middle" dominantBaseline="central">
        {text}
      </text>
    </g>
  );
}

function CpMark({ u, v, k, status, label }: { u: number; v: number; k: number; status: CpStatus; label?: string }) {
  const r = k * 0.5;
  const sw = k * 0.12;
  if (status === 'clear') {
    return (
      <g className="bm-cp clear">
        <circle cx={u} cy={v} r={r} />
        <path d={`M ${u - r * 0.45} ${v + r * 0.02} l ${r * 0.32} ${r * 0.32} l ${r * 0.6} ${-r * 0.62}`} strokeWidth={sw} />
      </g>
    );
  }
  if (status === 'blocked') {
    return (
      <g className="bm-cp blocked">
        <circle cx={u} cy={v} r={r * 1.55} className="bm-glow" />
        <circle cx={u} cy={v} r={r} />
        <path d={`M ${u - r * 0.38} ${v - r * 0.38} l ${r * 0.76} ${r * 0.76} M ${u + r * 0.38} ${v - r * 0.38} l ${-r * 0.76} ${r * 0.76}`} strokeWidth={sw} />
        {label && <Chip u={u - r * 1.9} v={v} k={k} text={label} tone="orange" anchor="end" />}
      </g>
    );
  }
  if (status === 'unreachable') {
    return (
      <g className="bm-cp unreachable">
        <circle cx={u} cy={v} r={r} strokeWidth={sw} />
        <path d={`M ${u} ${v - r * 0.45} v ${r * 0.5} M ${u} ${v + r * 0.42} v 0.01`} strokeWidth={sw} />
      </g>
    );
  }
  return (
    <g className={`bm-cp ${status === 'target' ? 'target' : 'pending'}`}>
      {status === 'target' && <circle cx={u} cy={v} r={r * 1.6} className="bm-target" strokeWidth={sw * 0.8} />}
      <circle cx={u} cy={v} r={r} strokeWidth={sw} />
    </g>
  );
}

function DockMark({ pose, px, k }: { pose: Pose2D; px(x: number, y: number): [number, number]; k: number }) {
  const [u, v] = px(pose.x, pose.y);
  const s = k * 0.55;
  return (
    <g className="bm-dock">
      <rect x={u - s} y={v - s * 0.7} width={2 * s} height={1.4 * s} rx={k * 0.15} strokeWidth={k * 0.1} />
      <text x={u} y={v + k * 1.6} fontSize={k * 0.6} textAnchor="middle" dominantBaseline="central">
        Dock
      </text>
    </g>
  );
}
