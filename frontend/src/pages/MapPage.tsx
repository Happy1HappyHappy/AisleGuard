import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, PointerEvent as ReactPointerEvent } from 'react';
import * as api from '../lib/api';
import type { Checkpoint, MapMeta, PoseDiagnostics, SafeArea } from '../lib/api';
import { imageToMap, mapToImage, type Pose2D } from '../lib/coords';
import { dist, fovPolygon, pointInPolygon, polygonCentroid, radToDeg, type XY } from '../lib/geometry';
import { DEFAULT_MARGIN_M, EVALUATE_THROTTLE_MS, FOV_DEG, FOV_RANGE_M } from '../lib/constants';
import { throttle } from '../lib/throttle';
import { fmt } from '../lib/storage';
import { MapCanvas, type CanvasApi } from '../components/MapCanvas';
import { DiagnosticsView } from '../components/DiagnosticsView';
import { UploadMapForm } from '../components/UploadMapForm';

type Tool = 'select' | 'draw' | 'dock' | 'place';

interface DragState {
  cpId: number;
  mode: 'move' | 'rotate';
  pose: Pose2D;
}

interface Props {
  map: MapMeta | null;
  hasMaps: boolean;
  onMapUploaded(m: MapMeta): void;
  onMapUpdated(m: MapMeta): void;
  onMapDeleted(id: number): void;
}

const TOOL_LABEL: Record<Tool, string> = {
  select: '選取／調整',
  draw: '畫安全區',
  dock: '設定 Dock',
  place: '放置觀察點',
};

const TOOL_HINT: Record<Tool, string> = {
  select: '點安全區選取。拖曳觀察點移動，拖曳前方的小圓點旋轉。拖曳空白處平移，滾輪縮放。',
  draw: '依序點出安全區的頂點，雙擊或按 Enter 完成，Esc 取消。',
  dock: '在機器人停靠的位置按下，朝充電座的方向拖曳後放開（停靠時機器人面向充電座）。',
  place: '在地圖上點一下放置觀察點，方向會自動朝向安全區中心。Esc 取消。',
};

// Overlay sizes in *screen* pixels; divided by the canvas scale when drawn.
const MARKER_R = 8;
const ARROW_LEN = 26;
const HANDLE_DIST = 44;
const HANDLE_R = 6;
const VERTEX_R = 4;
const DOCK_HALF = 7;
const LABEL_FONT = 12;

export function MapPage({ map, hasMaps, onMapUploaded, onMapUpdated, onMapDeleted }: Props) {
  const [areas, setAreas] = useState<SafeArea[]>([]);
  const [checkpoints, setCheckpoints] = useState<Checkpoint[]>([]);
  const [tool, setTool] = useState<Tool>('select');
  const [selectedAreaId, setSelectedAreaId] = useState<number | null>(null);
  const [draft, setDraft] = useState<XY[]>([]);
  const [hover, setHover] = useState<XY | null>(null);
  const [pending, setPending] = useState<XY[] | null>(null);
  const [newName, setNewName] = useState('');
  const [newMargin, setNewMargin] = useState(String(DEFAULT_MARGIN_M));
  const [editName, setEditName] = useState('');
  const [editMargin, setEditMargin] = useState('');
  const [drag, setDrag] = useState<DragState | null>(null);
  const [liveDiag, setLiveDiag] = useState<{ cpId: number; diag: PoseDiagnostics } | null>(null);
  const [dockDraft, setDockDraft] = useState<Pose2D | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);

  const mapId = map?.id ?? null;
  const mapIdRef = useRef(mapId);
  mapIdRef.current = mapId;
  const toolRef = useRef(tool);
  toolRef.current = tool;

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
    setAreas([]);
    setCheckpoints([]);
    setSelectedAreaId(null);
    setTool('select');
    setDraft([]);
    setPending(null);
    setDrag(null);
    setLiveDiag(null);
    setDockDraft(null);
    void reload();
  }, [reload]);

  const cpByArea = useMemo(() => {
    const m = new Map<number, Checkpoint>();
    for (const c of checkpoints) m.set(c.area_id, c);
    for (const a of areas) if (a.checkpoint && !m.has(a.id)) m.set(a.id, a.checkpoint);
    return m;
  }, [areas, checkpoints]);

  const ordered = useMemo(() => [...checkpoints].sort((a, b) => a.order - b.order || a.id - b.id), [checkpoints]);
  const areaName = (areaId: number) => areas.find((a) => a.id === areaId)?.name ?? `#${areaId}`;
  const selectedArea = areas.find((a) => a.id === selectedAreaId) ?? null;
  const selectedCp = selectedArea ? cpByArea.get(selectedArea.id) ?? null : null;

  useEffect(() => {
    if (selectedArea) {
      setEditName(selectedArea.name);
      setEditMargin(String(selectedArea.margin));
    }
  }, [selectedArea?.id, selectedArea?.name, selectedArea?.margin]); // eslint-disable-line react-hooks/exhaustive-deps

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
      setError('安全區至少要 3 個頂點');
      return;
    }
    setPending(draft);
    setNewName(`安全區 ${areas.length + 1}`);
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
    if (tool === 'select') {
      const hit = [...areas].reverse().find((a) => pointInPolygon(p, a.polygon));
      setSelectedAreaId(hit ? hit.id : null);
    }
  };

  const handleBackgroundDown = (u: number, v: number, e: ReactPointerEvent, capi: CanvasApi): boolean => {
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
      setError('內縮距離要是 0 以上的數字（公尺）');
      return;
    }
    const polygon = pending;
    void run(async () => {
      const a = await api.createArea(map.id, { name: newName.trim() || `安全區 ${areas.length + 1}`, polygon, margin });
      setPending(null);
      await reload();
      setSelectedAreaId(a.id);
    });
  };

  const saveArea = () => {
    if (!selectedArea) return;
    const margin = parseFloat(editMargin);
    if (!Number.isFinite(margin) || margin < 0) {
      setError('內縮距離要是 0 以上的數字（公尺）');
      return;
    }
    const patch: { name?: string; margin?: number } = {};
    if (editName.trim() && editName.trim() !== selectedArea.name) patch.name = editName.trim();
    if (margin !== selectedArea.margin) patch.margin = margin;
    if (!Object.keys(patch).length) return;
    void run(async () => {
      const a = await api.updateArea(selectedArea.id, patch);
      setAreas((as) => as.map((x) => (x.id === a.id ? a : x)));
      if (a.checkpoint) applyCheckpoint(a.checkpoint);
    });
  };

  const removeArea = () => {
    if (!selectedArea) return;
    if (!window.confirm(`刪除安全區「${selectedArea.name}」？它的觀察點也會一起刪除。`)) return;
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

  const removeMap = () => {
    if (!map) return;
    if (!window.confirm(`刪除地圖「${map.name}」？上面的安全區、觀察點和巡邏紀錄都會一起刪除。`)) return;
    const id = map.id;
    void run(async () => {
      await api.deleteMap(id);
      onMapDeleted(id);
    });
  };

  // ------------------------------------------------------------ render

  if (!map) {
    return (
      <div className="empty-page">
        <section className="card narrow">
          <h2>{hasMaps ? '請在上方選一張地圖，或上傳新地圖' : '先上傳一張地圖'}</h2>
          <UploadMapForm onUploaded={onMapUploaded} />
        </section>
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

    return (
      <g>
        {areas.map((a) => {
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
                strokeWidth={3 / s}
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

        {ordered.map((cp, i) => {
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
              <text className="cp-num" x={cu} y={cv} fontSize={10 / s} textAnchor="middle" dominantBaseline="central">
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
                <title>拖曳旋轉</title>
              </circle>
            </g>
          );
        })}

        {dock &&
          (() => {
            const [du, dv] = px(dock.x, dock.y);
            const [dx, dy] = dirOf(dock);
            const h = DOCK_HALF / s;
            return (
              <g className={`dock${dockDraft ? ' draft-dock' : ''}`}>
                <line x1={du} y1={dv} x2={du + (dx * 26) / s} y2={dv + (dy * 26) / s} vectorEffect="non-scaling-stroke" />
                <rect x={du - h} y={dv - h} width={2 * h} height={2 * h} vectorEffect="non-scaling-stroke" />
                <text
                  className="map-label"
                  x={du}
                  y={dv + h + 9 / s}
                  fontSize={11 / s}
                  strokeWidth={3 / s}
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
      </g>
    );
  };

  const shownDiag =
    selectedCp && drag && drag.cpId === selectedCp.id && liveDiag?.cpId === selectedCp.id
      ? liveDiag.diag
      : selectedCp?.diagnostics ?? null;
  const shownPose = selectedCp && drag && drag.cpId === selectedCp.id ? drag.pose : selectedCp?.pose ?? null;

  return (
    <div className="map-page">
      <section className="canvas-col">
        <div className="toolbar">
          {(['select', 'draw', 'dock'] as Tool[]).map((t) => (
            <button
              key={t}
              type="button"
              className={tool === t ? 'active' : ''}
              onClick={() => chooseTool(t)}
              aria-pressed={tool === t}
            >
              {TOOL_LABEL[t]}
            </button>
          ))}
          {tool === 'place' && <span className="badge badge-warn">放置觀察點中</span>}
          {tool === 'draw' && draft.length > 0 && (
            <button type="button" className="primary" onClick={finishDraft}>
              完成（{draft.length} 點）
            </button>
          )}
          {loading && <span className="muted small">載入中…</span>}
        </div>
        <p className="hint">{TOOL_HINT[tool]}</p>
        <MapCanvas
          width={map.width}
          height={map.height}
          imageUrl={api.apiUrl(map.image_url)}
          fitKey={map.id}
          cursor={tool === 'select' ? 'default' : tool === 'place' ? 'copy' : 'crosshair'}
          onClick={handleClick}
          onDoubleClick={() => {
            if (toolRef.current === 'draw') finishRef.current();
          }}
          onHover={(p) => setHover(p ? imageToMap(map, p[0], p[1]) : null)}
          onBackgroundDown={handleBackgroundDown}
        >
          {overlay}
        </MapCanvas>
        <div className="statusbar">
          <span>{hover ? `x = ${hover[0].toFixed(2)} m, y = ${hover[1].toFixed(2)} m` : '游標不在地圖上'}</span>
          <span>
            {map.width}×{map.height} px · {map.resolution} m/px
          </span>
        </div>
      </section>

      <aside className="side-col">
        {error && (
          <div className="banner banner-error" role="alert">
            <span>{error}</span>
            <button type="button" className="link" onClick={() => setError(null)} aria-label="關閉">
              ×
            </button>
          </div>
        )}

        {pending && (
          <section className="card">
            <h3>新的安全區</h3>
            <form className="stack" onSubmit={submitArea}>
              <label className="field">
                <span>名稱</span>
                <input value={newName} onChange={(e) => setNewName(e.target.value)} autoFocus />
              </label>
              <label className="field">
                <span>內縮距離 m（扣掉定位誤差）</span>
                <input value={newMargin} onChange={(e) => setNewMargin(e.target.value)} inputMode="decimal" />
              </label>
              <div className="row">
                <button type="submit" className="primary" disabled={busy}>
                  儲存並計算觀察點
                </button>
                <button type="button" onClick={() => setPending(null)} disabled={busy}>
                  放棄
                </button>
              </div>
            </form>
          </section>
        )}

        {selectedArea ? (
          <section className="card">
            <h3>安全區</h3>
            <div className="stack">
              <label className="field">
                <span>名稱</span>
                <input value={editName} onChange={(e) => setEditName(e.target.value)} />
              </label>
              <label className="field">
                <span>內縮距離 m</span>
                <input value={editMargin} onChange={(e) => setEditMargin(e.target.value)} inputMode="decimal" />
              </label>
              <div className="row">
                <button type="button" onClick={saveArea} disabled={busy}>
                  儲存
                </button>
                <button type="button" className="danger" onClick={removeArea} disabled={busy}>
                  刪除安全區
                </button>
              </div>
            </div>

            <h4>觀察點</h4>
            {!selectedCp ? (
              <p className="muted">這個安全區還沒有觀察點。</p>
            ) : (
              <div className="stack">
                <div className="row wrap">
                  {shownPose ? (
                    <span className="mono">
                      x {fmt(shownPose.x)} · y {fmt(shownPose.y)} · {fmt(radToDeg(shownPose.yaw), 0)}°
                    </span>
                  ) : (
                    <span className="badge badge-bad">找不到可行的位置</span>
                  )}
                  <span className="badge badge-muted">{selectedCp.manual ? '手動' : '自動'}</span>
                </div>
                <DiagnosticsView diag={shownDiag} live={!!drag} />
                <div className="row wrap">
                  <button type="button" onClick={() => autoCompute(selectedCp)} disabled={busy}>
                    自動計算
                  </button>
                  <button type="button" onClick={() => setTool('place')} disabled={busy}>
                    在地圖上放置
                  </button>
                </div>
                {selectedCp.reference_photo_url && (
                  <figure className="ref-photo">
                    <img src={api.apiUrl(selectedCp.reference_photo_url) ?? undefined} alt="參考照片" />
                    <figcaption>參考照片（setup 巡邏時拍的）</figcaption>
                  </figure>
                )}
              </div>
            )}
          </section>
        ) : (
          <section className="card">
            <h3>安全區</h3>
            <p className="muted">
              {areas.length ? `共 ${areas.length} 個安全區。點地圖上的安全區來編輯。` : '還沒有安全區。用「畫安全區」在地圖上畫一個。'}
            </p>
          </section>
        )}

        <section className="card">
          <div className="card-head">
            <h3>巡邏順序</h3>
            <button type="button" className="small" onClick={autoOrder} disabled={busy || ordered.length < 2}>
              自動排序
            </button>
          </div>
          {ordered.length === 0 ? (
            <p className="muted">沒有觀察點。</p>
          ) : (
            <ol className="order-list">
              {ordered.map((cp, i) => {
                const state = !cp.pose ? 'none' : cp.diagnostics && cp.diagnostics.ok ? 'ok' : 'bad';
                return (
                  <li key={cp.id} className={cp.area_id === selectedAreaId ? 'selected' : ''}>
                    <button type="button" className="link order-name" onClick={() => setSelectedAreaId(cp.area_id)}>
                      <span className={`dot dot-${state}`} aria-hidden="true" />
                      {i + 1}. {areaName(cp.area_id)}
                    </button>
                    <span className="order-btns">
                      <button
                        type="button"
                        className="small"
                        onClick={() => moveInOrder(i, -1)}
                        disabled={busy || i === 0}
                        aria-label="往前"
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        className="small"
                        onClick={() => moveInOrder(i, 1)}
                        disabled={busy || i === ordered.length - 1}
                        aria-label="往後"
                      >
                        ↓
                      </button>
                    </span>
                  </li>
                );
              })}
            </ol>
          )}
          <p className="muted small">自動排序從 Dock 出發，依實際路徑長度挑最近的下一個點。</p>
        </section>

        <section className="card">
          <h3>Dock</h3>
          {map.dock_pose ? (
            <p className="mono">
              x {fmt(map.dock_pose.x)} · y {fmt(map.dock_pose.y)} · {fmt(radToDeg(map.dock_pose.yaw), 0)}°
            </p>
          ) : (
            <p className="muted">還沒設定。巡邏前一定要設定，機器人才知道從哪裡出發、回哪裡停靠。</p>
          )}
          <button type="button" onClick={() => chooseTool('dock')} disabled={busy}>
            {map.dock_pose ? '重新設定 Dock' : '設定 Dock'}
          </button>
        </section>

        <section className="card">
          <details>
            <summary>地圖管理</summary>
            <dl className="kv">
              <dt>名稱</dt>
              <dd>{map.name}</dd>
              <dt>原點</dt>
              <dd className="mono">
                {map.origin.map((n) => n.toFixed(2)).join(', ')}
              </dd>
            </dl>
            <h4>上傳新地圖</h4>
            <UploadMapForm onUploaded={onMapUploaded} />
            <hr />
            <button type="button" className="danger" onClick={removeMap} disabled={busy}>
              刪除這張地圖
            </button>
          </details>
        </section>
      </aside>
    </div>
  );
}
