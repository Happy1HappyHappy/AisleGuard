import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, PointerEvent as ReactPointerEvent } from 'react';
import * as api from '../lib/api';
import type { Checkpoint, MapMeta, PoseDiagnostics, Run, SafeArea } from '../lib/api';
import { imageToMap, mapToImage, type Pose2D } from '../lib/coords';
import { dist, fovPolygon, pointInPolygon, polygonCentroid, radToDeg, type XY } from '../lib/geometry';
import { DEFAULT_MARGIN_M, EVALUATE_THROTTLE_MS, FOV_DEG, FOV_RANGE_M } from '../lib/constants';
import { throttle } from '../lib/throttle';
import { fmt, formatDay, pct, plural, readStored, writeStored } from '../lib/storage';
import { useWsMessages } from '../lib/ws';
import { DockCheckCard, dockCheckState } from '../components/DockCheck';
import { navigate, paths } from '../lib/router';
import { MapCanvas, type CanvasApi } from '../components/MapCanvas';
import { DiagnosticsView } from '../components/DiagnosticsView';
import { UploadMapForm } from '../components/UploadMapForm';
import { PlusIcon } from '../components/Icons';
import { FloorPlanCard, PlanAlignOverlay, PlanDrawing, aroundPoint, placeAt, planCenter, useFloorPlan, type PlanPair } from '../components/FloorPlan';
import { defaultTransform, fitTransform, mapToPlan, type PlanTransform } from '../lib/floorplan';
import { Banner, Chips, Empty, MapTabs, PageHeader, Tag } from '../components/ui';

type Tool = 'select' | 'draw' | 'dock' | 'place' | 'plan';
type Filter = 'all' | 'ready' | 'attention' | 'nophoto';

interface DragState {
  cpId: number;
  mode: 'move' | 'rotate';
  pose: Pose2D;
}

interface Props {
  map: MapMeta | null;
  maps: MapMeta[];
  mapsLoaded: boolean;
  initialAreaId: number | null;
  onMapUploaded(m: MapMeta): void;
  onMapUpdated(m: MapMeta): void;
  onMapDeleted(id: number): void;
}

const TOOL_LABEL: Record<'select' | 'draw' | 'dock', string> = {
  select: 'Select and drag',
  draw: 'Draw clear zone',
  dock: 'Set dock',
};

const TOOL_HINT: Record<Tool, string> = {
  select: 'Click a zone to select it. Drag a numbered dot to move its viewing pose, or the small handle to turn it. Drag the background to pan, scroll to zoom.',
  draw: 'Click each corner of the area that must stay clear. Double-click or press Enter to finish, Esc to cancel.',
  dock: 'Press where the robot sits when docked, drag toward the dock, then let go. The robot faces the dock when docked.',
  place: 'Click the map where the robot should stop. It will face the middle of the zone. Esc cancels.',
  plan: 'Drag the floor plan to move it and the round handle to turn it. Esc cancels.',
};

// Overlay sizes in *screen* pixels; divided by the canvas scale when drawn.
const MARKER_R = 10;
const ARROW_LEN = 28;
const HANDLE_DIST = 46;
const HANDLE_R = 6;
const VERTEX_R = 4;
const DOCK_HALF = 8;
const LABEL_FONT = 12;

/** Size of a zone along the map axes, e.g. "1.2 × 0.7 m". */
export function zoneSize(poly: XY[]): string {
  if (poly.length < 3) return '—';
  const xs = poly.map((p) => p[0]);
  const ys = poly.map((p) => p[1]);
  return `${fmt(Math.max(...xs) - Math.min(...xs), 1)} × ${fmt(Math.max(...ys) - Math.min(...ys), 1)} m`;
}

export function poseText(p: Pose2D | null | undefined): string {
  if (!p) return 'No viewing pose';
  const deg = ((radToDeg(p.yaw) % 360) + 360) % 360;
  return `x ${fmt(p.x)} m, y ${fmt(p.y)} m, facing ${fmt(deg, 0)}°`;
}

export function cpState(cp: Checkpoint | null | undefined): 'ok' | 'bad' | 'none' {
  if (!cp || !cp.pose) return 'none';
  return cp.diagnostics && cp.diagnostics.ok ? 'ok' : 'bad';
}

export function cpStatusText(cp: Checkpoint | null | undefined): string {
  const s = cpState(cp);
  if (s === 'none') return cp?.diagnostics?.reasons[0] ?? 'No usable viewing pose found';
  if (s === 'bad') return cp?.diagnostics?.reasons[0] ?? 'Viewing pose needs attention';
  return `Viewing pose OK, ${pct(cp?.diagnostics?.visible_fraction)} in view`;
}

export function MapPage({ map, maps, mapsLoaded, initialAreaId, onMapUploaded, onMapUpdated, onMapDeleted }: Props) {
  const [areas, setAreas] = useState<SafeArea[]>([]);
  const [checkpoints, setCheckpoints] = useState<Checkpoint[]>([]);
  const [tool, setTool] = useState<Tool>('select');
  const [selectedAreaId, setSelectedAreaId] = useState<number | null>(initialAreaId);
  const [draft, setDraft] = useState<XY[]>([]);
  const [hover, setHover] = useState<XY | null>(null);
  const [pending, setPending] = useState<XY[] | null>(null);
  const [newName, setNewName] = useState('');
  const [newMargin, setNewMargin] = useState(String(DEFAULT_MARGIN_M));
  const [drag, setDrag] = useState<DragState | null>(null);
  const [liveDiag, setLiveDiag] = useState<{ cpId: number; diag: PoseDiagnostics } | null>(null);
  const [dockDraft, setDockDraft] = useState<Pose2D | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [showUpload, setShowUpload] = useState(false);
  const [filter, setFilter] = useState<Filter>('all');
  const [layers, setLayers] = useState({ image: true, plan: true, zones: true, poses: true, route: false });
  const floor = useFloorPlan(map);
  const [planDraft, setPlanDraft] = useState<PlanTransform | null>(null);
  const [scaleLocked, setScaleLocked] = useState(false);
  const [pairs, setPairs] = useState<PlanPair[]>([]);
  const [picking, setPicking] = useState<'plan' | 'map' | null>(null);
  const [recolor, setRecolor] = useState(true);
  const [alignAfterLoad, setAlignAfterLoad] = useState(false);
  const opacityTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [checkRun, setCheckRun] = useState<Run | null>(null);
  const [route, setRoute] = useState<api.PatrolRoute | null>(null);
  const [dismissedCheck, setDismissedCheck] = useState<number | null>(() => {
    const v = map ? readStored(`aisle-guard.dockcheck-kept.${map.id}`) : null;
    return v ? Number(v) : null;
  });

  const mapId = map?.id ?? null;
  const mapIdRef = useRef(mapId);
  mapIdRef.current = mapId;
  const toolRef = useRef(tool);
  toolRef.current = tool;
  const checkState = map ? dockCheckState(map, checkRun, dismissedCheck) : null;
  const measuredDock = checkState === 'suggest' ? checkRun?.dock_check?.measured ?? null : null;
  const savedPlanT = floor.plan?.transform ?? null;
  const shownPlanT: PlanTransform | null =
    planDraft ?? savedPlanT ?? (floor.geom && map ? defaultTransform(floor.geom, map) : null);
  const shownPlanRef = useRef(shownPlanT);
  shownPlanRef.current = shownPlanT;
  const pickingRef = useRef(picking);
  pickingRef.current = picking;
  const geomRef = useRef(floor.geom);
  geomRef.current = floor.geom;
  const rotatePlan = (t: PlanTransform, delta: number): PlanTransform => {
    const g = geomRef.current;
    return g ? aroundPoint(t, planCenter(g), { rotation: t.rotation + delta }) : { ...t, rotation: t.rotation + delta };
  };

  // ------------------------------------------------------------ data

  const reload = useCallback(async () => {
    if (mapId === null) return;
    setLoading(true);
    try {
      const [a, c] = await Promise.all([api.listAreas(mapId), api.listCheckpoints(mapId)]);
      if (mapIdRef.current !== mapId) return;
      setAreas(a);
      setCheckpoints(c);
      setError(null);
    } catch (e) {
      if (mapIdRef.current === mapId) setError(api.errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [mapId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    if (mapId === null) return;
    api
      .listRuns(mapId)
      .then((rs) => setCheckRun(rs.sort((a, b) => b.id - a.id).find((r) => r.dock_check) ?? null))
      .catch(() => {
        /* the card is optional */
      });
  }, [mapId]);

  useWsMessages((m) => {
    if (m.type === 'run' && m.data.map_id === mapId && m.data.dock_check) {
      const r = m.data;
      setCheckRun((cur) => (!cur || r.id >= cur.id ? r : cur));
    }
  });

  const cpByArea = useMemo(() => {
    const m = new Map<number, Checkpoint>();
    for (const c of checkpoints) m.set(c.area_id, c);
    for (const a of areas) if (a.checkpoint && !m.has(a.id)) m.set(a.id, a.checkpoint);
    return m;
  }, [areas, checkpoints]);

  const ordered = useMemo(() => [...checkpoints].sort((a, b) => a.order - b.order || a.id - b.id), [checkpoints]);
  const routeKey = JSON.stringify([map?.dock_pose, ordered.map((c) => [c.id, c.pose?.x, c.pose?.y])]);
  useEffect(() => {
    if (!layers.route || mapId === null) return;
    const t = setTimeout(() => {
      api
        .getRoute(mapId)
        .then(setRoute)
        .catch(() => setRoute(null));
    }, 250);
    return () => clearTimeout(t);
  }, [layers.route, mapId, routeKey]);
  const orderIndex = useMemo(() => new Map(ordered.map((c, i) => [c.area_id, i])), [ordered]);
  const listed = useMemo(
    () =>
      [...areas].sort(
        (a, b) => (orderIndex.get(a.id) ?? 1e9) - (orderIndex.get(b.id) ?? 1e9) || a.id - b.id,
      ),
    [areas, orderIndex],
  );
  const areaName = (areaId: number) => areas.find((a) => a.id === areaId)?.name ?? `Zone ${areaId}`;
  const selectedArea = areas.find((a) => a.id === selectedAreaId) ?? null;
  const selectedCp = selectedArea ? cpByArea.get(selectedArea.id) ?? null : null;

  const applyCheckpoint = useCallback((cp: Checkpoint) => {
    setCheckpoints((cs) => (cs.some((c) => c.id === cp.id) ? cs.map((c) => (c.id === cp.id ? cp : c)) : [...cs, cp]));
    setAreas((as) => as.map((a) => (a.id === cp.area_id ? { ...a, checkpoint: cp } : a)));
  }, []);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(api.errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  // live evaluation while dragging a checkpoint
  const evalSeq = useRef(0);
  const evaluator = useMemo(
    () =>
      throttle((mId: number, areaId: number, cpId: number, pose: Pose2D) => {
        const seq = ++evalSeq.current;
        api
          .evaluatePose(mId, areaId, pose)
          .then((d) => {
            if (seq === evalSeq.current) setLiveDiag({ cpId, diag: d });
          })
          .catch(() => {
            /* live feedback is best effort */
          });
      }, EVALUATE_THROTTLE_MS),
    [],
  );
  useEffect(() => () => evaluator.cancel(), [evaluator]);

  // ------------------------------------------------------------ drawing

  const finishDraft = () => {
    if (draft.length < 3) {
      setError('A zone needs at least 3 corners.');
      return;
    }
    setPending(draft);
    setNewName(`Zone ${areas.length + 1}`);
    setNewMargin(String(DEFAULT_MARGIN_M));
    setDraft([]);
    setTool('select');
    setError(null);
  };
  const finishRef = useRef(finishDraft);
  finishRef.current = finishDraft;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)) return;
      if (toolRef.current === 'plan') {
        const t = shownPlanRef.current;
        if (e.key === 'Escape') {
          if (pickingRef.current) {
            setPicking(null);
            setPairs((ps) => ps.filter((p) => p.map));
          } else {
            setPlanDraft(null);
            setPairs([]);
            setTool('select');
          }
          return;
        }
        if (!t) return;
        const step = e.shiftKey ? 0.5 : 0.05;
        const turn = ((e.shiftKey ? 5 : 0.5) * Math.PI) / 180;
        const move: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
        if (move[e.key]) {
          e.preventDefault();
          setPlanDraft({ ...t, tx: t.tx + move[e.key][0], ty: t.ty + move[e.key][1] });
        } else if (e.key === '[' || e.key === ']' || e.key === '{' || e.key === '}') {
          e.preventDefault();
          const sign = e.key === '[' || e.key === '{' ? 1 : -1;
          setPlanDraft(rotatePlan(t, sign * turn));
        }
        return;
      }
      if (e.key === 'Enter' && toolRef.current === 'draw') {
        e.preventDefault();
        finishRef.current();
      } else if (e.key === 'Escape') {
        setDraft([]);
        setDockDraft(null);
        setTool('select');
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const chooseTool = (t: Tool) => {
    setDraft([]);
    if (tool === 'plan' && t !== 'plan') {
      setPlanDraft(null);
      setPairs([]);
      setPicking(null);
    }
    setTool(t);
  };

  const placeCheckpoint = (cp: Checkpoint, p: XY) => {
    const area = areas.find((a) => a.id === cp.area_id);
    const c = area ? polygonCentroid(area.polygon) : p;
    const pose: Pose2D = { x: p[0], y: p[1], yaw: Math.atan2(c[1] - p[1], c[0] - p[0]) };
    void run(async () => applyCheckpoint(await api.setCheckpointPose(cp.id, pose)));
  };

  const handleClick = (u: number, v: number, scale: number) => {
    if (!map) return;
    const p = imageToMap(map, u, v);
    if (tool === 'draw') {
      const last = draft[draft.length - 1];
      if (last) {
        const [lu, lv] = mapToImage(map, last[0], last[1]);
        if (Math.hypot(lu - u, lv - v) * scale < 5) return; // second click of a double-click
      }
      setDraft([...draft, p]);
      return;
    }
    if (tool === 'place') {
      if (selectedCp) placeCheckpoint(selectedCp, p);
      setTool('select');
      return;
    }
    if (tool === 'plan' && picking && shownPlanT) {
      if (picking === 'plan') {
        setPairs((ps) => [...ps.filter((x) => x.map), { plan: mapToPlan(shownPlanT, p), map: null }]);
        setPicking('map');
      } else {
        const done = pairs.filter((x) => x.map).concat(pairs.filter((x) => !x.map).map((x) => ({ ...x, map: p })));
        setPairs(done);
        const complete = done.filter((x): x is { plan: XY; map: XY } => !!x.map);
        if (complete.length === 1) setPlanDraft(placeAt(shownPlanT, complete[0].plan, complete[0].map));
        else {
          const fit = fitTransform(complete, scaleLocked ? shownPlanT.scale : undefined);
          if (fit) setPlanDraft(fit.t);
        }
        setPicking('plan');
      }
      return;
    }
    if (tool === 'select') {
      const hit = [...areas].reverse().find((a) => pointInPolygon(p, a.polygon));
      setSelectedAreaId(hit ? hit.id : null);
    }
  };

  const handleBackgroundDown = (u: number, v: number, e: ReactPointerEvent, capi: CanvasApi): boolean => {
    if (tool === 'plan' && !picking && map && shownPlanT) {
      const start = shownPlanT;
      const p0 = imageToMap(map, u, v);
      const at = (uu: number, vv: number): PlanTransform => {
        const p = imageToMap(map, uu, vv);
        return { ...start, tx: start.tx + p[0] - p0[0], ty: start.ty + p[1] - p0[1] };
      };
      capi.startDrag(e, { move: (uu, vv) => setPlanDraft(at(uu, vv)), end: (uu, vv) => setPlanDraft(at(uu, vv)) });
      return true;
    }
    if (tool !== 'dock' || !map) return false;
    const start = imageToMap(map, u, v);
    const prevYaw = map.dock_pose?.yaw ?? 0;
    const poseAt = (uu: number, vv: number): Pose2D => {
      const p = imageToMap(map, uu, vv);
      const d = dist(start, p);
      return { x: start[0], y: start[1], yaw: d > 0.05 ? Math.atan2(p[1] - start[1], p[0] - start[0]) : prevYaw };
    };
    setDockDraft(poseAt(u, v));
    capi.startDrag(e, {
      move: (uu, vv) => setDockDraft(poseAt(uu, vv)),
      end: (uu, vv) => {
        const pose = poseAt(uu, vv);
        void run(async () => {
          try {
            onMapUpdated(await api.setDockPose(map.id, pose));
            setTool('select');
          } finally {
            setDockDraft(null);
          }
        });
      },
    });
    return true;
  };

  const startCheckpointDrag = (e: ReactPointerEvent, capi: CanvasApi, cp: Checkpoint, mode: 'move' | 'rotate') => {
    if (tool !== 'select' || !map || !cp.pose) return;
    const start = cp.pose;
    const [u0, v0] = capi.toImage(e.clientX, e.clientY);
    const p0 = imageToMap(map, u0, v0);
    const offset: XY = [start.x - p0[0], start.y - p0[1]];
    const poseAt = (u: number, v: number): Pose2D => {
      const p = imageToMap(map, u, v);
      if (mode === 'move') return { x: p[0] + offset[0], y: p[1] + offset[1], yaw: start.yaw };
      return { x: start.x, y: start.y, yaw: Math.atan2(p[1] - start.y, p[0] - start.x) };
    };
    setSelectedAreaId(cp.area_id);
    setDrag({ cpId: cp.id, mode, pose: start });
    capi.startDrag(e, {
      move: (u, v) => {
        const pose = poseAt(u, v);
        setDrag((d) => (d ? { ...d, pose } : d));
        evaluator.call(map.id, cp.area_id, cp.id, pose);
      },
      end: (u, v) => {
        const pose = poseAt(u, v);
        evaluator.cancel();
        evalSeq.current += 1;
        const moved = Math.hypot(pose.x - start.x, pose.y - start.y) > 1e-4 || Math.abs(pose.yaw - start.yaw) > 1e-4;
        if (!moved) {
          setDrag(null);
          setLiveDiag(null);
          return;
        }
        void run(async () => {
          try {
            applyCheckpoint(await api.setCheckpointPose(cp.id, pose));
          } finally {
            setDrag(null);
            setLiveDiag(null);
          }
        });
      },
    });
  };

  // ------------------------------------------------------------ actions

  const submitArea = (e: FormEvent) => {
    e.preventDefault();
    if (!map || !pending) return;
    const margin = parseFloat(newMargin);
    if (!Number.isFinite(margin) || margin < 0) {
      setError('The margin must be a number of meters, 0 or more.');
      return;
    }
    const polygon = pending;
    void run(async () => {
      const a = await api.createArea(map.id, { name: newName.trim() || `Zone ${areas.length + 1}`, polygon, margin });
      setPending(null);
      await reload();
      setSelectedAreaId(a.id);
    });
  };

  const removeArea = () => {
    if (!selectedArea) return;
    if (!window.confirm(`Delete the zone "${selectedArea.name}"? Its checkpoint is deleted too.`)) return;
    const id = selectedArea.id;
    void run(async () => {
      await api.deleteArea(id);
      setSelectedAreaId(null);
      await reload();
    });
  };

  const autoCompute = (cp: Checkpoint) => void run(async () => applyCheckpoint(await api.autoCheckpoint(cp.id)));

  const moveInOrder = (idx: number, delta: number) => {
    if (!map) return;
    const ids = ordered.map((c) => c.id);
    const j = idx + delta;
    if (j < 0 || j >= ids.length) return;
    [ids[idx], ids[j]] = [ids[j], ids[idx]];
    void run(async () => setCheckpoints(await api.setCheckpointOrder(map.id, ids)));
  };

  const autoOrder = () => {
    if (!map) return;
    void run(async () => setCheckpoints(await api.autoCheckpointOrder(map.id)));
  };

  // ------------------------------------------------------------ floor plan

  const startAlign = useCallback(() => {
    if (!floor.geom || !map) return;
    setPlanDraft(shownPlanRef.current ?? defaultTransform(floor.geom, map));
    setScaleLocked(floor.geom.unitMeters !== null);
    setPairs([]);
    setPicking(null);
    setLayers((l) => ({ ...l, plan: true }));
    setSelectedAreaId(null);
    setTool('plan');
  }, [floor.geom, map]);

  useEffect(() => {
    if (alignAfterLoad && floor.geom) {
      setAlignAfterLoad(false);
      startAlign();
    }
  }, [alignAfterLoad, floor.geom, startAlign]);

  const uploadPlan = (file: File) => {
    if (!map) return;
    void run(async () => {
      try {
        floor.setPlan(await api.uploadFloorPlan(map.id, file));
        setPlanDraft(null);
        setAlignAfterLoad(true);
        await floor.reload();
      } catch (e) {
        floor.setError(api.errorMessage(e));
      }
    });
  };

  const removePlan = () => {
    if (!map || !floor.plan) return;
    if (!window.confirm(`Remove the floor plan "${floor.plan.filename}" from this map?`)) return;
    void run(async () => {
      await api.deleteFloorPlan(map.id);
      setPlanDraft(null);
      setTool('select');
      await floor.reload();
    });
  };

  const savePlan = () => {
    if (!map || !planDraft) return;
    void run(async () => {
      floor.setPlan(await api.updateFloorPlan(map.id, { transform: planDraft }));
      setPlanDraft(null);
      setPairs([]);
      setPicking(null);
      setTool('select');
    });
  };

  const cancelPlan = () => {
    setPlanDraft(null);
    setPairs([]);
    setPicking(null);
    setTool('select');
  };

  const setPlanOpacity = (opacity: number) => {
    if (!map || !floor.plan) return;
    floor.setPlan({ ...floor.plan, opacity });
    if (opacityTimer.current) clearTimeout(opacityTimer.current);
    const mapIdNow = map.id;
    opacityTimer.current = setTimeout(() => {
      api.updateFloorPlan(mapIdNow, { opacity }).catch((e) => floor.setError(api.errorMessage(e)));
    }, 400);
  };

  const pairRms = (() => {
    const complete = pairs.filter((x): x is { plan: XY; map: XY } => !!x.map);
    if (complete.length < 2 || !shownPlanT) return null;
    return fitTransform(complete, scaleLocked ? shownPlanT.scale : undefined)?.rms ?? null;
  })();

  const removeMap = () => {
    if (!map) return;
    if (!window.confirm(`Delete the map "${map.name}"? Its zones, checkpoints and patrol history are deleted too.`)) return;
    const id = map.id;
    void run(async () => {
      await api.deleteMap(id);
      onMapDeleted(id);
    });
  };

  // ------------------------------------------------------------ render

  const header = (
    <PageHeader
      title="Maps and checkpoints"
      subtitle="Draw the areas that must stay clear on each map. The robot checks each area from its viewing pose."
      actions={
        <button type="button" className="primary" onClick={() => setShowUpload((v) => !v)} aria-expanded={showUpload}>
          <PlusIcon />
          New map
        </button>
      }
    />
  );

  const uploadCard = (
    <section className="card upload-card">
      <h2 className="card-title">New map</h2>
      <UploadMapForm
        onUploaded={(m) => {
          setShowUpload(false);
          onMapUploaded(m);
        }}
        onCancel={map ? () => setShowUpload(false) : undefined}
      />
    </section>
  );

  if (!map) {
    return (
      <div className="page">
        {header}
        {!mapsLoaded ? (
          <div className="card">
            <Empty>Loading maps…</Empty>
          </div>
        ) : (
          <>
            {maps.length > 0 && <MapTabs maps={maps} mapId={null} hrefFor={(id) => paths.maps(id)} />}
            {uploadCard}
          </>
        )}
      </div>
    );
  }

  const overlay = (capi: CanvasApi) => {
    const s = capi.scale;
    const px = (x: number, y: number) => mapToImage(map, x, y);
    const pts = (poly: XY[]) =>
      poly
        .map(([x, y]) => {
          const [u, v] = px(x, y);
          return `${u.toFixed(2)},${v.toFixed(2)}`;
        })
        .join(' ');
    const dirOf = (pose: Pose2D): XY => {
      const [u0, v0] = px(pose.x, pose.y);
      const [u1, v1] = px(pose.x + Math.cos(pose.yaw), pose.y + Math.sin(pose.yaw));
      const l = Math.hypot(u1 - u0, v1 - v0) || 1;
      return [(u1 - u0) / l, (v1 - v0) / l];
    };
    const dock = dockDraft ?? map.dock_pose;
    const straight: XY[] = ordered.filter((c) => c.pose).map((c) => [c.pose!.x, c.pose!.y]);
    if (dock && straight.length) {
      straight.unshift([dock.x, dock.y]);
      straight.push([dock.x, dock.y]);
    }
    // The route was planned for the poses as they were; while one is dragged, fall back to lines.
    const routeFresh = route && route.map_id === map.id && !drag && !dockDraft;

    return (
      <g>
        {layers.plan && floor.geom && shownPlanT && floor.plan && (
          <PlanDrawing map={map} geom={floor.geom} transform={shownPlanT} opacity={floor.plan.opacity} recolor={recolor} />
        )}
        {layers.zones &&
          areas.map((a) => {
            const c = polygonCentroid(a.polygon);
            const [cu, cv] = px(c[0], c[1]);
            return (
              <g key={a.id} className={`area${a.id === selectedAreaId ? ' selected' : ''}`}>
                <polygon points={pts(a.polygon)} vectorEffect="non-scaling-stroke" />
                <text
                  className="map-label"
                  x={cu}
                  y={cv}
                  fontSize={LABEL_FONT / s}
                  strokeWidth={4 / s}
                  textAnchor="middle"
                  dominantBaseline="central"
                >
                  {a.name}
                </text>
              </g>
            );
          })}

        {pending && (
          <g className="area pending">
            <polygon points={pts(pending)} vectorEffect="non-scaling-stroke" />
          </g>
        )}

        {layers.route &&
          (routeFresh
            ? route.legs.map((leg, i) => {
                const [mu, mv] = (() => {
                  // halfway along the leg
                  const p = leg.points;
                  const seg = p.slice(1).map((q, j) => Math.hypot(q[0] - p[j][0], q[1] - p[j][1]));
                  let left = seg.reduce((t, d) => t + d, 0) / 2;
                  for (let j = 0; j < seg.length; j++) {
                    if (left <= seg[j] && seg[j] > 0) {
                      const f = left / seg[j];
                      return px(p[j][0] + f * (p[j + 1][0] - p[j][0]), p[j][1] + f * (p[j + 1][1] - p[j][1]));
                    }
                    left -= seg[j];
                  }
                  return px(p[0][0], p[0][1]);
                })();
                return (
                  <g key={i}>
                    <polyline
                      className={leg.reachable ? 'route-line' : 'route-line bad'}
                      points={pts(leg.points as XY[])}
                      vectorEffect="non-scaling-stroke"
                    />
                    {!leg.reachable && (
                      <text className="map-label route-bad-label" x={mu} y={mv} fontSize={11 / s} strokeWidth={4 / s} textAnchor="middle" dominantBaseline="central">
                        No way through
                      </text>
                    )}
                  </g>
                );
              })
            : straight.length > 2 && <polyline className="route-line pending" points={pts(straight)} vectorEffect="non-scaling-stroke" />)}

        {layers.poses &&
          ordered.map((cp, i) => {
            const pose = drag && drag.cpId === cp.id ? drag.pose : cp.pose;
            if (!pose) return null;
            const diag = drag && drag.cpId === cp.id && liveDiag?.cpId === cp.id ? liveDiag.diag : cp.diagnostics;
            const bad = !diag || !diag.ok;
            const [cu, cv] = px(pose.x, pose.y);
            const [dx, dy] = dirOf(pose);
            const selected = cp.area_id === selectedAreaId;
            return (
              <g key={cp.id} className={`cp${bad ? ' bad' : ''}${selected ? ' selected' : ''}`}>
                <polygon className="fov" points={pts(fovPolygon(pose, FOV_DEG, FOV_RANGE_M))} vectorEffect="non-scaling-stroke" />
                <line
                  className="cp-arrow"
                  x1={cu}
                  y1={cv}
                  x2={cu + (dx * ARROW_LEN) / s}
                  y2={cv + (dy * ARROW_LEN) / s}
                  vectorEffect="non-scaling-stroke"
                />
                <circle
                  className="cp-body"
                  cx={cu}
                  cy={cv}
                  r={MARKER_R / s}
                  vectorEffect="non-scaling-stroke"
                  onPointerDown={(e) => startCheckpointDrag(e, capi, cp, 'move')}
                >
                  <title>{`${i + 1}. ${areaName(cp.area_id)}`}</title>
                </circle>
                <text className="cp-num" x={cu} y={cv} fontSize={11 / s} textAnchor="middle" dominantBaseline="central">
                  {i + 1}
                </text>
                <circle
                  className="cp-handle"
                  cx={cu + (dx * HANDLE_DIST) / s}
                  cy={cv + (dy * HANDLE_DIST) / s}
                  r={HANDLE_R / s}
                  vectorEffect="non-scaling-stroke"
                  onPointerDown={(e) => startCheckpointDrag(e, capi, cp, 'rotate')}
                >
                  <title>Drag to turn</title>
                </circle>
              </g>
            );
          })}

        {measuredDock &&
          dock &&
          (() => {
            const [mu, mv] = px(measuredDock.x, measuredDock.y);
            const [du, dv] = px(dock.x, dock.y);
            const [dx, dy] = dirOf(measuredDock);
            const h = DOCK_HALF / s;
            return (
              <g className="dock measured">
                <line x1={du} y1={dv} x2={mu} y2={mv} className="measured-link" vectorEffect="non-scaling-stroke" />
                <line x1={mu} y1={mv} x2={mu + (dx * 26) / s} y2={mv + (dy * 26) / s} vectorEffect="non-scaling-stroke" />
                <rect x={mu - h} y={mv - h} width={2 * h} height={2 * h} rx={2 / s} vectorEffect="non-scaling-stroke" />
                <text className="map-label" x={mu} y={mv - h - 10 / s} fontSize={11 / s} strokeWidth={4 / s} textAnchor="middle" dominantBaseline="central">
                  Measured
                </text>
              </g>
            );
          })()}

        {dock &&
          (() => {
            const [du, dv] = px(dock.x, dock.y);
            const [dx, dy] = dirOf(dock);
            const h = DOCK_HALF / s;
            return (
              <g className={`dock${dockDraft ? ' draft-dock' : ''}`}>
                <line x1={du} y1={dv} x2={du + (dx * 26) / s} y2={dv + (dy * 26) / s} vectorEffect="non-scaling-stroke" />
                <rect x={du - h} y={dv - h} width={2 * h} height={2 * h} rx={2 / s} vectorEffect="non-scaling-stroke" />
                <text
                  className="map-label"
                  x={du}
                  y={dv + h + 10 / s}
                  fontSize={11 / s}
                  strokeWidth={4 / s}
                  textAnchor="middle"
                  dominantBaseline="central"
                >
                  Dock
                </text>
              </g>
            );
          })()}

        {tool === 'draw' && draft.length > 0 && (
          <g className="draft">
            <polyline points={pts(hover ? [...draft, hover] : draft)} vectorEffect="non-scaling-stroke" />
            {draft.map((p, i) => {
              const [u, v] = px(p[0], p[1]);
              return <circle key={i} cx={u} cy={v} r={VERTEX_R / s} vectorEffect="non-scaling-stroke" />;
            })}
          </g>
        )}

        {tool === 'plan' && floor.geom && shownPlanT && (
          <PlanAlignOverlay
            map={map}
            geom={floor.geom}
            transform={shownPlanT}
            capi={capi}
            pairs={pairs}
            scaleLocked={scaleLocked}
            onChange={(t) => setPlanDraft(t)}
          />
        )}
      </g>
    );
  };

  const shownDiag =
    selectedCp && drag && drag.cpId === selectedCp.id && liveDiag?.cpId === selectedCp.id
      ? liveDiag.diag
      : selectedCp?.diagnostics ?? null;
  const shownPose = selectedCp && drag && drag.cpId === selectedCp.id ? drag.pose : selectedCp?.pose ?? null;

  const withPhoto = checkpoints.filter((c) => c.reference_photo_url).length;
  const counts = {
    all: areas.length,
    ready: areas.filter((a) => cpState(cpByArea.get(a.id)) === 'ok').length,
    attention: areas.filter((a) => cpState(cpByArea.get(a.id)) !== 'ok').length,
    nophoto: areas.filter((a) => !cpByArea.get(a.id)?.reference_photo_url).length,
  };
  const visible = listed.filter((a) => {
    const cp = cpByArea.get(a.id);
    if (filter === 'ready') return cpState(cp) === 'ok';
    if (filter === 'attention') return cpState(cp) !== 'ok';
    if (filter === 'nophoto') return !cp?.reference_photo_url;
    return true;
  });
  const dockDeg = map.dock_pose ? ((radToDeg(map.dock_pose.yaw) % 360) + 360) % 360 : 0;

  return (
    <div className="page">
      {header}
      {showUpload && uploadCard}
      <MapTabs maps={maps} mapId={map.id} hrefFor={(id) => paths.maps(id)} countFor={(id) => (id === map.id ? plural(areas.length, 'zone') : null)} />

      <ol className="steps" aria-label="Setup steps">
        <li className="done">
          <span className="step-num">1</span>
          <strong>Upload the map</strong>
          <span>done {formatDay(map.created_at)}</span>
        </li>
        <li className={map.dock_pose ? 'done' : 'todo'}>
          <span className="step-num">2</span>
          <button type="button" className="step-btn" onClick={() => chooseTool('dock')}>
            Set the dock
          </button>
          <span>{!map.dock_pose ? 'not set' : checkState === 'confirmed' ? 'confirmed by the robot' : 'done'}</span>
        </li>
        <li className={areas.length ? 'done' : 'todo'}>
          <span className="step-num">3</span>
          <button type="button" className="step-btn" onClick={() => chooseTool('draw')}>
            Draw clear zones
          </button>
          <span>{areas.length} drawn</span>
        </li>
        <li className={checkpoints.length && withPhoto === checkpoints.length ? 'done' : 'todo'}>
          <span className="step-num">4</span>
          <a className="step-btn" href={paths.patrols(map.id)}>
            Take reference photos
          </a>
          <span>
            {withPhoto} of {checkpoints.length}
          </span>
        </li>
      </ol>

      {error && <Banner onClose={() => setError(null)}>{error}</Banner>}

      <div className="split split-main">
        <div className="grow col-stack">
          <section className="card map-card">
            <div className="map-card-head">
              <div>
                <h2>{map.name}</h2>
                <p className="muted small">
                  Uploaded {formatDay(map.created_at)} · {map.width} × {map.height} px · {map.resolution} m per pixel
                </p>
              </div>
              <button type="button" className="danger" onClick={removeMap} disabled={busy}>
                Delete map
              </button>
            </div>
            <div className="map-toolbar">
              <div className="segmented" role="group" aria-label="Map tool">
                {(['select', 'draw', 'dock'] as const).map((t) => (
                  <button key={t} type="button" className={tool === t ? 'active' : ''} aria-pressed={tool === t} onClick={() => chooseTool(t)}>
                    {TOOL_LABEL[t]}
                  </button>
                ))}
              </div>
              {tool === 'place' && <Tag tone="warn">Placing the viewing pose</Tag>}
              {tool === 'draw' && draft.length > 0 && (
                <button type="button" className="primary" onClick={finishDraft}>
                  Finish zone ({plural(draft.length, 'corner')})
                </button>
              )}
              {loading && <span className="muted small">Loading…</span>}
            </div>
            <div className="layers" role="group" aria-label="Layers">
              <span className="layers-label">Layers</span>
              {(
                [
                  ['image', 'Map'],
                  ...(floor.plan ? ([['plan', 'Floor plan']] as const) : []),
                  ['zones', 'Clear zones'],
                  ['poses', 'Viewing poses'],
                  ['route', 'Patrol route'],
                ] as const
              ).map(([k, label]) => (
                <label key={k} className="check">
                  <input type="checkbox" checked={layers[k]} onChange={(e) => setLayers((l) => ({ ...l, [k]: e.target.checked }))} />
                  {label}
                </label>
              ))}
            </div>
            <div className="map-wrap">
              <MapCanvas
                width={map.width}
                height={map.height}
                imageUrl={api.apiUrl(map.image_url)}
                fitKey={map.id}
                showImage={layers.image}
                gridPx={1 / map.resolution}
                cursor={tool === 'select' ? 'default' : tool === 'place' ? 'copy' : tool === 'plan' && !picking ? 'move' : 'crosshair'}
                onClick={handleClick}
                onDoubleClick={() => {
                  if (toolRef.current === 'draw') finishRef.current();
                }}
                onHover={(p) => setHover(p ? imageToMap(map, p[0], p[1]) : null)}
                onBackgroundDown={handleBackgroundDown}
              >
                {overlay}
              </MapCanvas>
              {tool !== 'select' && (
                <p className="map-tip" role="status">
                  {tool === 'plan' && picking === 'plan'
                    ? 'Click a recognizable point on the floor plan (a wall corner, a door edge).'
                    : tool === 'plan' && picking === 'map'
                      ? 'Now click the same point on the map.'
                      : TOOL_HINT[tool]}
                </p>
              )}
            </div>
            <div className="statusbar">
              <span>
                {hover ? `x ${hover[0].toFixed(2)} m, y ${hover[1].toFixed(2)} m` : 'Pointer is off the map'}
                {hover && floor.geom?.kind === 'dxf' && shownPlanT && layers.plan
                  ? (() => {
                      const q = mapToPlan(shownPlanT, hover);
                      return ` · plan ${q[0].toFixed(0)}, ${q[1].toFixed(0)} ${floor.geom.unitLabel ?? ''}`;
                    })()
                  : ''}
              </span>
              <span>
                {map.dock_pose
                  ? `Dock at x ${fmt(map.dock_pose.x)}, y ${fmt(map.dock_pose.y)}, facing ${fmt(dockDeg, 0)}°`
                  : 'Dock not set yet'}
              </span>
            </div>
            <div className="map-notes">
              <p>{TOOL_HINT.select}</p>
              <p>Numbers show the patrol order. Dashed boxes are the zones that must stay clear. The cone shows what the camera sees.</p>
              <p>An orange dot means the viewing pose has a problem: select the zone to see why.</p>
              <p>
                The patrol route is estimated on this map and keeps off walls like Nav2 does; the robot plans its own path, which can
                differ a little. A red leg has no way through.
                {route && route.map_id === map.id && route.total_m !== null && layers.route ? ` Estimated length: ${fmt(route.total_m, 1)} m.` : ''}
              </p>
              <p>If racks or walls move, upload a new map. Zones are drawn per map, so you will need to draw them again.</p>
            </div>
          </section>

          {selectedArea && (
            <section className="card selected-card">
              <span className="eyebrow">Selected checkpoint</span>
              <h2>{selectedArea.name}</h2>
              <dl className="kv kv-wide">
                <dt>Viewing pose</dt>
                <dd>
                  {poseText(shownPose)}
                  {selectedCp && <span className="muted"> ({selectedCp.manual ? 'placed by hand' : 'found automatically'})</span>}
                </dd>
                <dt>Clear zone</dt>
                <dd>
                  {zoneSize(selectedArea.polygon)}, {plural(selectedArea.polygon.length, 'corner')}, shrunk by {fmt(selectedArea.margin)} m
                </dd>
                <dt>Reference photo</dt>
                <dd>{selectedCp?.reference_photo_url ? 'Taken' : 'Not taken yet (run a setup patrol)'}</dd>
              </dl>
              {selectedCp ? (
                <DiagnosticsView diag={shownDiag} live={!!drag} />
              ) : (
                <p className="muted">This zone has no checkpoint yet.</p>
              )}
              <div className="card-actions">
                <button type="button" className="danger" onClick={removeArea} disabled={busy}>
                  Delete zone
                </button>
                <span className="spacer" />
                {selectedCp && (
                  <>
                    <button type="button" onClick={() => autoCompute(selectedCp)} disabled={busy}>
                      Find best pose
                    </button>
                    <button type="button" onClick={() => setTool('place')} disabled={busy}>
                      Place on map
                    </button>
                  </>
                )}
                <button type="button" className="primary" onClick={() => navigate(paths.checkpoint(map.id, selectedArea.id))}>
                  Open settings
                </button>
              </div>
            </section>
          )}
        </div>

        <aside className="side side-wide">
          {checkRun && (checkState === 'suggest' || checkState === 'failed') && (
            <DockCheckCard
              run={checkRun}
              state={checkState}
              busy={busy}
              onUseMeasured={(pose) => void run(async () => onMapUpdated(await api.setDockPose(map.id, pose)))}
              onKeep={() => {
                writeStored(`aisle-guard.dockcheck-kept.${map.id}`, String(checkRun.id));
                setDismissedCheck(checkRun.id);
              }}
              onRemark={() => chooseTool('dock')}
            />
          )}
          <FloorPlanCard
            map={map}
            plan={floor.plan}
            geom={floor.geom}
            loading={floor.loading}
            error={floor.error}
            aligning={tool === 'plan'}
            draft={planDraft}
            savedTransform={savedPlanT}
            scaleLocked={scaleLocked}
            pairs={pairs}
            picking={picking}
            pairRms={pairRms}
            recolor={recolor}
            busy={busy}
            onUpload={uploadPlan}
            onRemove={removePlan}
            onStartAlign={startAlign}
            onDraft={setPlanDraft}
            onSave={savePlan}
            onCancel={cancelPlan}
            onReset={() => {
              if (floor.geom) setPlanDraft(defaultTransform(floor.geom, map));
              setPairs([]);
            }}
            onScaleLocked={setScaleLocked}
            onPick={() => {
              if (picking) {
                setPicking(null);
                setPairs((ps) => ps.filter((x) => x.map));
              } else setPicking('plan');
            }}
            onClearPairs={() => {
              setPairs([]);
              setPicking(null);
            }}
            onOpacity={setPlanOpacity}
            onRecolor={setRecolor}
            onDockFromPlan={(pose) => void run(async () => onMapUpdated(await api.setDockPose(map.id, pose)))}
          />
          {pending && (
            <section className="card">
              <h2 className="card-title">New clear zone</h2>
              <form className="stack" onSubmit={submitArea}>
                <label className="field">
                  <span>Name</span>
                  <input value={newName} onChange={(e) => setNewName(e.target.value)} autoFocus />
                </label>
                <label className="field">
                  <span>Margin, to allow for localization error</span>
                  <span className="input-unit">
                    <input value={newMargin} onChange={(e) => setNewMargin(e.target.value)} inputMode="decimal" />
                    <span>meters</span>
                  </span>
                </label>
                <div className="row">
                  <button type="submit" className="primary" disabled={busy}>
                    Save and find viewing pose
                  </button>
                  <button type="button" onClick={() => setPending(null)} disabled={busy}>
                    Discard
                  </button>
                </div>
              </form>
            </section>
          )}

          <section className="card">
            <div className="card-head">
              <h2 className="card-title">Checkpoints</h2>
              <span className="muted small">{counts.all} total</span>
            </div>
            <Chips<Filter>
              label="Filter checkpoints"
              value={filter}
              onChange={setFilter}
              options={[
                { id: 'all', label: 'All', count: counts.all },
                { id: 'ready', label: 'Ready', count: counts.ready },
                { id: 'attention', label: 'Needs attention', count: counts.attention },
                { id: 'nophoto', label: 'No photo', count: counts.nophoto },
              ]}
            />
            {areas.length === 0 ? (
              <Empty>No zones yet. Use Draw clear zone to add one.</Empty>
            ) : visible.length === 0 ? (
              <Empty>Nothing matches this filter.</Empty>
            ) : (
              <ul className="cp-list">
                {visible.map((a) => {
                  const cp = cpByArea.get(a.id);
                  const idx = orderIndex.get(a.id);
                  const st = cpState(cp);
                  const sel = a.id === selectedAreaId;
                  return (
                    <li key={a.id} className={sel ? 'selected' : ''}>
                      <button type="button" className="cp-item" onClick={() => setSelectedAreaId(sel ? null : a.id)} aria-pressed={sel}>
                        <span className={`cp-dot cp-dot-${st}`}>{idx !== undefined ? idx + 1 : '–'}</span>
                        <span className="cp-text">
                          <strong>{a.name}</strong>
                          <span>{cpStatusText(cp)}</span>
                        </span>
                        <span className="cp-tags">
                          {cp?.reference_photo_url && <Tag tone="muted">Photo</Tag>}
                          {cp?.manual && <Tag tone="muted">Manual</Tag>}
                        </span>
                      </button>
                      {sel && idx !== undefined && (
                        <span className="order-btns">
                          <button type="button" className="small" onClick={() => moveInOrder(idx, -1)} disabled={busy || idx === 0} aria-label="Move earlier in the patrol">
                            ↑
                          </button>
                          <button
                            type="button"
                            className="small"
                            onClick={() => moveInOrder(idx, 1)}
                            disabled={busy || idx === ordered.length - 1}
                            aria-label="Move later in the patrol"
                          >
                            ↓
                          </button>
                        </span>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            <div className="card-foot">
              <button type="button" className="small" onClick={autoOrder} disabled={busy || ordered.length < 2}>
                Auto order
              </button>
              <span className="muted small">Starts at the dock and always drives to the nearest next point.</span>
            </div>
          </section>
        </aside>
      </div>
    </div>
  );
}
