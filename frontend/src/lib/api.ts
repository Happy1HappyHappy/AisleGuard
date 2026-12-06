// Typed client for the Aisle Guard backend. Shapes mirror docs/interfaces.md §3.
import type { Pose2D } from './coords';

export type { Pose2D };
export type XYPoint = [number, number];

// ---------------------------------------------------------------- types

export interface Health {
  status: string;
  rosbridge: { connected: boolean; url?: string | null };
}

export interface MapMeta {
  id: number;
  name: string;
  resolution: number;
  origin: [number, number, number];
  width: number;
  height: number;
  image_url: string;
  dock_pose: Pose2D | null;
  created_at: string;
}

export interface PoseDiagnostics {
  ok: boolean;
  score: number | null;
  visible_fraction: number | null;
  near_dist: number | null;
  far_dist: number | null;
  clearance: number | null;
  fov_used_deg: number | null;
  reachable: boolean | null;
  reasons: string[];
}

export interface Checkpoint {
  id: number;
  map_id: number;
  area_id: number;
  pose: Pose2D | null;
  order: number;
  manual: boolean;
  diagnostics: PoseDiagnostics | null;
  reference_photo_url: string | null;
}

export interface SafeArea {
  id: number;
  map_id: number;
  name: string;
  polygon: XYPoint[];
  margin: number;
  checkpoint: Checkpoint | null;
}

export type RunMode = 'patrol' | 'setup';
export type RunState =
  | 'pending'
  | 'starting'
  | 'undocking'
  | 'navigating'
  | 'observing'
  | 'returning'
  | 'docking'
  | 'done'
  | 'failed'
  | 'cancelled';

export type CheckpointResultValue = 'clear' | 'obstructed' | 'unreachable' | 'error' | 'captured';
export type DetectedBy = 'lidar' | 'depth' | 'both' | null;

export interface ResultDetail {
  lidar_points?: number;
  lidar_ratio?: number;
  depth_voxels?: number;
  depth_ratio?: number;
  detected_by?: DetectedBy;
  location?: { x: number; y: number } | null;
  observe_s?: number;
  floor_fit?: string;
  docked?: boolean;
  /** Last LiDAR frame at the checkpoint, map frame [[x, y], ...]. */
  scan?: [number, number][];
  /** LiDAR points counted inside the zone (frame with the most of them). */
  scan_inside?: [number, number][];
  /** Where the robot really was while observing (map frame). */
  robot_pose?: { x: number; y: number; yaw: number };
  [key: string]: unknown;
}

export interface GroundTruth {
  obstructed: boolean;
  x?: number | null;
  y?: number | null;
  person_walking?: boolean | null;
  note?: string | null;
}

export interface CheckpointResult {
  id: number;
  run_id: number;
  checkpoint_id: number;
  area_id: number;
  area_name: string;
  result: CheckpointResultValue | string;
  detail: ResultDetail;
  created_at: string;
  ground_truth: GroundTruth | null;
  /** Camera photo taken at this checkpoint in this run (any result). */
  photo_url?: string | null;
}

export interface Run {
  id: number;
  map_id: number;
  mode: RunMode;
  state: RunState | string;
  checkpoint_id: number | null;
  index: number | null;
  total: number | null;
  message: string;
  docked: boolean | null;
  /** The robot's check of the dock pose before undocking (docs/interfaces.md §1.2). */
  dock_check?: DockCheck | null;
  started_at: string;
  ended_at: string | null;
  results?: CheckpointResult[];
}

export interface DockCheck {
  status: 'ok' | 'corrected' | 'failed';
  marked: Pose2D;
  measured: Pose2D | null;
  offset_m: number | null;
  offset_deg: number | null;
  match: number;
  match_at_marked: number;
  points: number;
  message: string;
}

export interface AlertEvent {
  id: number;
  run_id: number;
  map_id: number;
  checkpoint_id: number;
  area_id: number;
  area_name: string;
  location: { x: number; y: number } | null;
  detected_by: DetectedBy;
  lidar_points: number | null;
  depth_voxels: number | null;
  duration_s: number | null;
  photo_url: string | null;
  reference_photo_url: string | null;
  acknowledged: boolean;
  created_at: string;
}

export interface RateMetric {
  value: number | null;
  target: number;
  [count: string]: number | null;
}

export interface Metrics {
  detection_rate: RateMetric;
  false_alarm_rate: RateMetric;
  location_error_m: { mean: number | null; max: number | null; n: number; target: number };
  checkpoint_reach_rate: RateMetric;
  dock_success_rate: RateMetric;
}

/** Raw /patrol/status JSON forwarded by the backend (docs §1.2). */
export interface PatrolStatus {
  run_id: number;
  state: RunState | string;
  checkpoint_id: number | null;
  index: number | null;
  total: number | null;
  result: CheckpointResultValue | string | null;
  detail: ResultDetail;
  message: string;
  stamp: number;
}

export type WsMessage =
  | { type: 'bridge'; data: { connected: boolean } }
  | { type: 'run'; data: Run }
  | { type: 'status'; data: PatrolStatus }
  | { type: 'alert'; data: AlertEvent };

// ---------------------------------------------------------------- plumbing

const API_BASE: string = ((import.meta.env.VITE_API_BASE as string | undefined) ?? '').replace(/\/$/, '');

/** Where API calls go, for error messages. Empty base = same origin (Vite proxies to :8000). */
export const API_TARGET_LABEL = API_BASE || 'http://localhost:8000 (Vite forwards /api and /ws)';

/** Resolve a backend-relative URL (e.g. "/api/maps/1/image"). */
export function apiUrl(path: string | null | undefined): string | null {
  if (!path) return null;
  if (/^https?:\/\//.test(path)) return path;
  return API_BASE + path;
}

export function wsUrl(path: string): string {
  if (API_BASE) return API_BASE.replace(/^http/, 'ws') + path;
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}${path}`;
}

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
  }
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.status ? `${e.message} (${e.status})` : e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}

function formatDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        if (d && typeof d === 'object' && 'msg' in d) {
          const loc = Array.isArray((d as { loc?: unknown }).loc) ? (d as { loc: unknown[] }).loc.join('.') : '';
          return loc ? `${loc}: ${(d as { msg: string }).msg}` : String((d as { msg: string }).msg);
        }
        return JSON.stringify(d);
      })
      .join('; ');
  }
  return JSON.stringify(detail);
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { 'Content-Type': 'application/json' };
  }
  let res: Response;
  try {
    res = await fetch(API_BASE + path, init);
  } catch {
    throw new ApiError(0, "Can't reach the backend server");
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (j && j.detail !== undefined) msg = formatDetail(j.detail);
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, msg);
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : '';
}

// ---------------------------------------------------------------- 3.1 health

export const health = () => request<Health>('GET', '/api/health');

// ---------------------------------------------------------------- 3.2 maps

export const listMaps = () => request<MapMeta[]>('GET', '/api/maps');
export const getMap = (mapId: number) => request<MapMeta>('GET', `/api/maps/${mapId}`);

export function uploadMap(name: string, yaml: File, image: File) {
  const fd = new FormData();
  fd.set('name', name);
  fd.set('yaml', yaml);
  fd.set('image', image);
  return request<MapMeta>('POST', '/api/maps', fd);
}

export const setDockPose = (mapId: number, pose: Pose2D) =>
  request<MapMeta>('PUT', `/api/maps/${mapId}/dock_pose`, pose);
export const deleteMap = (mapId: number) => request<void>('DELETE', `/api/maps/${mapId}`);

// ---------------------------------------------------------------- 3.3 safe areas

export const listAreas = (mapId: number) => request<SafeArea[]>('GET', `/api/maps/${mapId}/areas`);
export const createArea = (mapId: number, body: { name: string; polygon: XYPoint[]; margin?: number }) =>
  request<SafeArea>('POST', `/api/maps/${mapId}/areas`, body);
export const updateArea = (areaId: number, patch: { name?: string; polygon?: XYPoint[]; margin?: number }) =>
  request<SafeArea>('PUT', `/api/areas/${areaId}`, patch);
export const deleteArea = (areaId: number) => request<void>('DELETE', `/api/areas/${areaId}`);

// ---------------------------------------------------------------- 3.4 checkpoints

export const listCheckpoints = (mapId: number) =>
  request<Checkpoint[]>('GET', `/api/maps/${mapId}/checkpoints`);
export const setCheckpointPose = (checkpointId: number, pose: Pose2D) =>
  request<Checkpoint>('PUT', `/api/checkpoints/${checkpointId}`, { pose });
export const autoCheckpoint = (checkpointId: number) =>
  request<Checkpoint>('POST', `/api/checkpoints/${checkpointId}/auto`);
export const evaluatePose = (mapId: number, areaId: number, pose: Pose2D) =>
  request<PoseDiagnostics>('POST', `/api/maps/${mapId}/evaluate_pose`, { area_id: areaId, pose });
export const setCheckpointOrder = (mapId: number, ids: number[]) =>
  request<Checkpoint[]>('PUT', `/api/maps/${mapId}/checkpoint_order`, { ids });
export interface RouteLeg {
  /** null: the dock */
  from_checkpoint: number | null;
  to_checkpoint: number | null;
  points: XYPoint[];
  /** null: no path found; points is then the straight line */
  length_m: number | null;
  reachable: boolean;
}

/** Estimated patrol route around obstacles (dock -> checkpoints in order -> dock). */
export interface PatrolRoute {
  map_id: number;
  legs: RouteLeg[];
  total_m: number | null;
}

export const getRoute = (mapId: number) => request<PatrolRoute>('GET', `/api/maps/${mapId}/route`);
export const autoCheckpointOrder = (mapId: number) =>
  request<Checkpoint[]>('POST', `/api/maps/${mapId}/checkpoint_order/auto`);
export const referencePhotoUrl = (checkpointId: number) => apiUrl(`/api/checkpoints/${checkpointId}/reference_photo`);

// ---------------------------------------------------------------- 3.5 runs

export const startRun = (mapId: number, mode: RunMode) => request<Run>('POST', '/api/runs', { map_id: mapId, mode });
export const listRuns = (mapId?: number) => request<Run[]>('GET', `/api/runs${query({ map_id: mapId })}`);
export const getRun = (runId: number) => request<Run>('GET', `/api/runs/${runId}`);
export const cancelRun = (runId: number) => request<Run>('POST', `/api/runs/${runId}/cancel`);
export const setGroundTruth = (resultId: number, gt: GroundTruth) =>
  request<CheckpointResult>('PUT', `/api/results/${resultId}/ground_truth`, gt);

// ---------------------------------------------------------------- 3.6 events

export const listEvents = (opts: { mapId?: number; runId?: number; unacked?: boolean } = {}) =>
  request<AlertEvent[]>(
    'GET',
    `/api/events${query({ map_id: opts.mapId, run_id: opts.runId, unacked: opts.unacked ? true : undefined })}`,
  );
export const ackEvent = (eventId: number) => request<AlertEvent>('POST', `/api/events/${eventId}/ack`);

// ---------------------------------------------------------------- 3.7 metrics

export const getMetrics = (mapId?: number) => request<Metrics>('GET', `/api/metrics${query({ map_id: mapId })}`);

// ---------------------------------------------------------------- 3.8 floor plan

export interface FloorPlan {
  map_id: number;
  filename: string;
  kind: 'dxf' | 'image';
  file_url: string;
  /** map = scale · R(rotation) · plan + (tx, ty); null until aligned. */
  transform: { scale: number; rotation: number; tx: number; ty: number } | null;
  opacity: number;
  created_at: string;
  updated_at: string;
}

export async function getFloorPlan(mapId: number): Promise<FloorPlan | null> {
  try {
    return await request<FloorPlan>('GET', `/api/maps/${mapId}/floorplan`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export function uploadFloorPlan(mapId: number, file: File) {
  const fd = new FormData();
  fd.set('file', file);
  return request<FloorPlan>('PUT', `/api/maps/${mapId}/floorplan`, fd);
}

export const updateFloorPlan = (mapId: number, patch: { transform?: FloorPlan['transform']; opacity?: number }) =>
  request<FloorPlan>('PATCH', `/api/maps/${mapId}/floorplan`, patch);
export const deleteFloorPlan = (mapId: number) => request<void>('DELETE', `/api/maps/${mapId}/floorplan`);
