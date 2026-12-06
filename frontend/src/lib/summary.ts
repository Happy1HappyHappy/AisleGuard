// Per-map status derived from the latest patrol: what Overview and the map cards show.
import * as api from './api';
import type { Checkpoint, CheckpointResult, MapMeta, Run, SafeArea } from './api';
import { TERMINAL_STATES } from './constants';
import type { CpStatus } from '../components/BuildingMap';

export interface MapSummary {
  map: MapMeta;
  areas: SafeArea[];
  /** Checkpoints that have a viewing pose, in patrol order. */
  checkpoints: Checkpoint[];
  runs: Run[];
  /** Newest patrol-mode run (setup runs don't check anything), with results. */
  latest: Run | null;
  /** Run that hasn't finished yet, of either mode. */
  active: Run | null;
  status: Map<number, CpStatus>;
  /** Estimated route around obstacles, or null if it couldn't be loaded. */
  route: api.PatrolRoute | null;
  counts: { clear: number; blocked: number; unreachable: number; pending: number; total: number };
}

export function checkpointsOf(areas: SafeArea[]): Checkpoint[] {
  return areas
    .map((a) => a.checkpoint)
    .filter((c): c is Checkpoint => !!c && !!c.pose)
    .sort((a, b) => a.order - b.order || a.id - b.id);
}

/** Last result per checkpoint (a run can retry a point). */
export function lastResults(results: CheckpointResult[] | undefined): Map<number, CheckpointResult> {
  const m = new Map<number, CheckpointResult>();
  for (const r of results ?? []) {
    const prev = m.get(r.checkpoint_id);
    if (!prev || prev.id < r.id) m.set(r.checkpoint_id, r);
  }
  return m;
}

export function summarize(map: MapMeta, areas: SafeArea[], runs: Run[], latest: Run | null, route: api.PatrolRoute | null = null): MapSummary {
  const checkpoints = checkpointsOf(areas);
  const active = runs.find((r) => !TERMINAL_STATES.has(r.state)) ?? null;
  const results = lastResults(latest?.results);
  const status = new Map<number, CpStatus>();
  const counts = { clear: 0, blocked: 0, unreachable: 0, pending: 0, total: checkpoints.length };
  for (const c of checkpoints) {
    const r = results.get(c.id);
    let s: CpStatus = 'pending';
    if (r?.result === 'clear') s = 'clear';
    else if (r?.result === 'obstructed') s = 'blocked';
    // 'unreachable' (never got there) and 'error' (got there, but the check failed): not checked
    else if (r && r.result !== 'captured') s = 'unreachable';
    if (s === 'pending' && active && active.id === latest?.id && active.checkpoint_id === c.id) s = 'target';
    status.set(c.id, s);
    if (s === 'target') counts.pending += 1;
    else counts[s] += 1;
  }
  return { map, areas, checkpoints, runs, latest, active, status, route, counts };
}

export async function loadSummary(map: MapMeta): Promise<MapSummary> {
  const [areas, runs, route] = await Promise.all([
    api.listAreas(map.id),
    api.listRuns(map.id),
    api.getRoute(map.id).catch(() => null),
  ]);
  runs.sort((a, b) => b.id - a.id);
  const newestPatrol = runs.find((r) => r.mode === 'patrol') ?? null;
  const latest = newestPatrol ? await api.getRun(newestPatrol.id) : null;
  return summarize(map, areas, runs, latest, route);
}

/** Where the robot is known to be: at a checkpoint while checking it, or at the dock when idle. */
export function robotPose(s: MapSummary): { x: number; y: number } | null {
  const run = s.active;
  if (run) {
    if (run.state === 'observing' && run.checkpoint_id !== null) {
      const cp = s.areas.find((a) => a.checkpoint?.id === run.checkpoint_id)?.checkpoint;
      return cp?.pose ?? null;
    }
    if ((run.state === 'pending' || run.state === 'starting') && s.map.dock_pose) return s.map.dock_pose;
    return null;
  }
  const last = s.runs[0];
  if (last && last.docked === false) return null;
  // The robot measured where the dock really is; if it couldn't, its position is unknown.
  if (last?.dock_check?.status === 'failed') return null;
  return last?.dock_check?.measured ?? s.map.dock_pose;
}
