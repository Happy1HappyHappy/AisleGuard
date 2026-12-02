import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../lib/api';
import type { CheckpointResult, MapMeta, Metrics, PatrolStatus, Run, RunMode, SafeArea } from '../lib/api';
import { DETECTED_BY_LABEL, RESULT_LABEL, RUN_STATE_LABEL, TERMINAL_STATES } from '../lib/constants';
import { fmt, formatTime, pct } from '../lib/storage';
import { useWsMessages } from '../lib/ws';

interface Props {
  map: MapMeta | null;
  bridgeConnected: boolean;
}

function upsertRun(list: Run[], r: Run): Run[] {
  const idx = list.findIndex((x) => x.id === r.id);
  const next = idx >= 0 ? list.map((x) => (x.id === r.id ? { ...x, ...r, results: r.results ?? x.results } : x)) : [r, ...list];
  return next.sort((a, b) => b.id - a.id);
}

const MODE_LABEL: Record<string, string> = { patrol: '巡邏', setup: 'Setup（拍參考照片）' };

function resultClass(result: string): string {
  if (result === 'clear' || result === 'captured') return 'badge-ok';
  if (result === 'obstructed') return 'badge-bad';
  return 'badge-warn';
}

export function PatrolPage({ map, bridgeConnected }: Props) {
  const [runs, setRuns] = useState<Run[]>([]);
  const [areas, setAreas] = useState<SafeArea[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [detail, setDetail] = useState<Run | null>(null);
  const [status, setStatus] = useState<PatrolStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [metricsKey, setMetricsKey] = useState(0);

  const mapId = map?.id ?? null;
  const selectedRef = useRef(selectedRunId);
  selectedRef.current = selectedRunId;

  const load = useCallback(async () => {
    if (mapId === null) return;
    try {
      const [r, a] = await Promise.all([api.listRuns(mapId), api.listAreas(mapId)]);
      setRuns(r.sort((x, y) => y.id - x.id));
      setAreas(a);
      setError(null);
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, [mapId]);

  useEffect(() => {
    setRuns([]);
    setAreas([]);
    setSelectedRunId(null);
    setDetail(null);
    setStatus(null);
    void load();
  }, [load]);

  const loadDetail = useCallback(async (runId: number) => {
    try {
      const r = await api.getRun(runId);
      if (selectedRef.current === runId) setDetail(r);
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, []);

  useEffect(() => {
    if (selectedRunId === null) {
      setDetail(null);
      return;
    }
    void loadDetail(selectedRunId);
  }, [selectedRunId, loadDetail]);

  useWsMessages((m) => {
    if (m.type === 'run') {
      const r = m.data;
      if (mapId === null || r.map_id !== mapId) return;
      setRuns((rs) => upsertRun(rs, r));
      if (r.id === selectedRef.current) {
        if (r.results) setDetail((d) => (d && d.id === r.id ? { ...d, ...r } : d));
        else void loadDetail(r.id);
      }
      if (TERMINAL_STATES.has(r.state)) setMetricsKey((k) => k + 1);
    } else if (m.type === 'status') {
      setStatus(m.data);
    }
  });

  const cpAreaName = useMemo(() => {
    const m = new Map<number, string>();
    for (const a of areas) if (a.checkpoint) m.set(a.checkpoint.id, a.name);
    return m;
  }, [areas]);

  const activeRun = runs.find((r) => !TERMINAL_STATES.has(r.state)) ?? null;
  const usable = areas.filter((a) => a.checkpoint?.pose).length;

  const disabledReason = !map
    ? '請先選一張地圖'
    : !bridgeConnected
      ? 'rosbridge 沒有連線，機器人收不到指令'
      : !map.dock_pose
        ? '還沒設定 Dock 位置（地圖頁 → 設定 Dock）'
        : usable === 0
          ? '沒有可用的觀察點'
          : activeRun
            ? '已經有巡邏在進行'
            : null;

  const act = async (fn: () => Promise<void>) => {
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

  const start = (mode: RunMode) =>
    act(async () => {
      if (!map) return;
      const r = await api.startRun(map.id, mode);
      setRuns((rs) => upsertRun(rs, r));
      setStatus(null);
      setSelectedRunId(r.id);
      setDetail(r);
    });

  const cancel = () =>
    act(async () => {
      if (!activeRun) return;
      const r = await api.cancelRun(activeRun.id);
      setRuns((rs) => upsertRun(rs, r));
    });

  const onResultSaved = (res: CheckpointResult) => {
    setDetail((d) =>
      d && d.id === res.run_id ? { ...d, results: (d.results ?? []).map((x) => (x.id === res.id ? res : x)) } : d,
    );
    setMetricsKey((k) => k + 1);
  };

  if (!map) {
    return (
      <div className="empty-page">
        <section className="card narrow">
          <h2>請先在上方選一張地圖</h2>
        </section>
      </div>
    );
  }

  const liveStatus = activeRun && status && status.run_id === activeRun.id ? status : null;
  const index = liveStatus?.index ?? activeRun?.index ?? null;
  const total = liveStatus?.total ?? activeRun?.total ?? null;
  const currentCp = liveStatus?.checkpoint_id ?? activeRun?.checkpoint_id ?? null;
  const progress = index !== null && total ? Math.min(1, (index + (activeRun?.state === 'observing' ? 0.5 : 0)) / total) : 0;

  return (
    <div className="patrol-page">
      <div className="col">
        {error && (
          <div className="banner banner-error" role="alert">
            <span>{error}</span>
            <button type="button" className="link" onClick={() => setError(null)} aria-label="關閉">
              ×
            </button>
          </div>
        )}

        <section className="card">
          <h3>開始</h3>
          <div className="row wrap">
            <button type="button" className="primary" disabled={!!disabledReason || busy} onClick={() => start('patrol')}>
              開始巡邏
            </button>
            <button type="button" disabled={!!disabledReason || busy} onClick={() => start('setup')}>
              Setup 巡邏（拍參考照片）
            </button>
          </div>
          {disabledReason ? (
            <p className="muted small">{disabledReason}</p>
          ) : (
            <p className="muted small">
              {usable} 個觀察點。Setup 巡邏請在所有安全區都淨空時跑，拍下的照片會在警報時拿來對照。
            </p>
          )}
        </section>

        <section className="card">
          <div className="card-head">
            <h3>目前的巡邏</h3>
            {activeRun && (
              <button type="button" className="danger small" onClick={cancel} disabled={busy}>
                取消並返航
              </button>
            )}
          </div>
          {!activeRun ? (
            <p className="muted">現在沒有巡邏在跑。</p>
          ) : (
            <div className="stack">
              <div className="row wrap">
                <span className="badge badge-accent">#{activeRun.id}</span>
                <span>{MODE_LABEL[activeRun.mode] ?? activeRun.mode}</span>
                <strong>{RUN_STATE_LABEL[activeRun.state] ?? activeRun.state}</strong>
              </div>
              <div className="progress" aria-label="巡邏進度">
                <div className="progress-bar" style={{ width: `${progress * 100}%` }} />
              </div>
              <p className="small">
                {total ? `觀察點 ${index !== null ? index + 1 : '—'} / ${total}` : '等待機器人回報…'}
                {currentCp !== null && cpAreaName.has(currentCp) && ` · ${cpAreaName.get(currentCp)}`}
              </p>
              {(liveStatus?.message || activeRun.message) && (
                <p className="muted small">{liveStatus?.message || activeRun.message}</p>
              )}
            </div>
          )}
        </section>

        <MetricsPanel mapId={map.id} refreshKey={metricsKey} />
      </div>

      <div className="col">
        <section className="card">
          <h3>巡邏紀錄</h3>
          {runs.length === 0 ? (
            <p className="muted">還沒有紀錄。</p>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>模式</th>
                    <th>狀態</th>
                    <th>開始</th>
                    <th>停靠</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr
                      key={r.id}
                      className={r.id === selectedRunId ? 'selected' : ''}
                      onClick={() => setSelectedRunId(r.id === selectedRunId ? null : r.id)}
                    >
                      <td>{r.id}</td>
                      <td>{r.mode === 'setup' ? 'Setup' : '巡邏'}</td>
                      <td>{RUN_STATE_LABEL[r.state] ?? r.state}</td>
                      <td>{formatTime(r.started_at)}</td>
                      <td>{r.docked === null || r.docked === undefined ? '—' : r.docked ? '成功' : '失敗'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {detail && (
          <section className="card">
            <div className="card-head">
              <h3>
                巡邏 #{detail.id} · {MODE_LABEL[detail.mode] ?? detail.mode}
              </h3>
              <button type="button" className="small" onClick={() => void loadDetail(detail.id)}>
                重新整理
              </button>
            </div>
            <p className="muted small">
              {RUN_STATE_LABEL[detail.state] ?? detail.state} · {formatTime(detail.started_at)} → {formatTime(detail.ended_at)}
              {detail.message ? ` · ${detail.message}` : ''}
            </p>
            {!detail.results || detail.results.length === 0 ? (
              <p className="muted">還沒有觀察點結果。</p>
            ) : (
              <ul className="result-list">
                {detail.results.map((res) => (
                  <li key={res.id}>
                    <ResultRow result={res} />
                    {detail.mode === 'patrol' && <GroundTruthForm key={res.id} result={res} onSaved={onResultSaved} />}
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
      </div>
    </div>
  );
}

function ResultRow({ result }: { result: CheckpointResult }) {
  const d = result.detail ?? {};
  const parts: string[] = [];
  if (d.detected_by) parts.push(`偵測：${DETECTED_BY_LABEL[d.detected_by] ?? d.detected_by}`);
  if (d.location) parts.push(`位置 (${fmt(d.location.x)}, ${fmt(d.location.y)})`);
  if (d.lidar_points !== undefined) parts.push(`LiDAR ${d.lidar_points} 點${d.lidar_ratio !== undefined ? `／${pct(d.lidar_ratio)}` : ''}`);
  if (d.depth_voxels !== undefined) parts.push(`深度 ${d.depth_voxels} voxel${d.depth_ratio !== undefined ? `／${pct(d.depth_ratio)}` : ''}`);
  if (d.observe_s !== undefined) parts.push(`觀察 ${fmt(d.observe_s, 1)} s`);
  if (d.floor_fit) parts.push(`地板：${d.floor_fit}`);
  return (
    <div className="result-row">
      <div className="row wrap">
        <strong>{result.area_name}</strong>
        <span className={`badge ${resultClass(result.result)}`}>{RESULT_LABEL[result.result] ?? result.result}</span>
        <span className="muted small">{formatTime(result.created_at)}</span>
      </div>
      {parts.length > 0 && <p className="muted small">{parts.join(' · ')}</p>}
    </div>
  );
}

function GroundTruthForm({ result, onSaved }: { result: CheckpointResult; onSaved(r: CheckpointResult): void }) {
  const gt = result.ground_truth;
  const [obstructed, setObstructed] = useState<'' | 'yes' | 'no'>(gt ? (gt.obstructed ? 'yes' : 'no') : '');
  const [x, setX] = useState(gt?.x !== null && gt?.x !== undefined ? String(gt.x) : '');
  const [y, setY] = useState(gt?.y !== null && gt?.y !== undefined ? String(gt.y) : '');
  const [walking, setWalking] = useState(!!gt?.person_walking);
  const [note, setNote] = useState(gt?.note ?? '');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const loc = result.detail?.location ?? null;

  const save = async () => {
    if (!obstructed) {
      setMsg({ ok: false, text: '先選實際上有沒有障礙物' });
      return;
    }
    const nx = x.trim() === '' ? null : Number(x);
    const ny = y.trim() === '' ? null : Number(y);
    if ((nx !== null && !Number.isFinite(nx)) || (ny !== null && !Number.isFinite(ny))) {
      setMsg({ ok: false, text: 'x、y 要是數字（公尺）' });
      return;
    }
    if (obstructed === 'yes' && (nx === null) !== (ny === null)) {
      setMsg({ ok: false, text: 'x 和 y 要一起填，或都留空' });
      return;
    }
    setBusy(true);
    setMsg(null);
    try {
      const saved = await api.setGroundTruth(result.id, {
        obstructed: obstructed === 'yes',
        x: obstructed === 'yes' ? nx : null,
        y: obstructed === 'yes' ? ny : null,
        person_walking: walking,
        note: note.trim() || null,
      });
      onSaved(saved);
      setMsg({ ok: true, text: '已儲存' });
    } catch (e) {
      setMsg({ ok: false, text: api.errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="gt">
      <summary>
        實際情況（評估用）{gt ? `：${gt.obstructed ? '有障礙' : '淨空'}` : '：未填'}
      </summary>
      <div className="gt-body">
        <div className="row wrap">
          <label className="inline">
            <input type="radio" name={`gt-${result.id}`} checked={obstructed === 'yes'} onChange={() => setObstructed('yes')} />
            有障礙物
          </label>
          <label className="inline">
            <input type="radio" name={`gt-${result.id}`} checked={obstructed === 'no'} onChange={() => setObstructed('no')} />
            淨空
          </label>
          <label className="inline">
            <input type="checkbox" checked={walking} onChange={(e) => setWalking(e.target.checked)} />
            有人走過
          </label>
        </div>
        {obstructed === 'yes' && (
          <div className="row wrap">
            <label className="field compact">
              <span>實測 x (m)</span>
              <input value={x} onChange={(e) => setX(e.target.value)} inputMode="decimal" />
            </label>
            <label className="field compact">
              <span>實測 y (m)</span>
              <input value={y} onChange={(e) => setY(e.target.value)} inputMode="decimal" />
            </label>
            {loc && (
              <button
                type="button"
                className="small"
                onClick={() => {
                  setX(loc.x.toFixed(2));
                  setY(loc.y.toFixed(2));
                }}
              >
                帶入偵測位置
              </button>
            )}
          </div>
        )}
        <label className="field">
          <span>備註</span>
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="例如：紙箱 30 cm" />
        </label>
        <div className="row">
          <button type="button" className="small primary" onClick={save} disabled={busy}>
            {busy ? '儲存中…' : '儲存'}
          </button>
          {msg && <span className={msg.ok ? 'ok-text small' : 'error-text small'}>{msg.text}</span>}
        </div>
      </div>
    </details>
  );
}

function MetricsPanel({ mapId, refreshKey }: { mapId: number; refreshKey: number }) {
  const [m, setM] = useState<Metrics | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    api
      .getMetrics(mapId)
      .then((v) => {
        if (alive) {
          setM(v);
          setErr(null);
        }
      })
      .catch((e) => alive && setErr(api.errorMessage(e)));
    return () => {
      alive = false;
    };
  }, [mapId, refreshKey, tick]);

  type Row = { label: string; value: string; counts: string; target: string; pass: boolean | null };
  const rows: Row[] = [];
  if (m) {
    const rate = (
      label: string,
      metric: api.RateMetric | undefined,
      num: string,
      den: string,
      higherIsBetter: boolean,
    ): Row => {
      const v = metric?.value ?? null;
      const target = metric?.target ?? null;
      return {
        label,
        value: pct(v, 1),
        counts: metric && metric[num] !== undefined ? `${metric[num] ?? 0}/${metric[den] ?? 0}` : '',
        target: target === null ? '—' : `${higherIsBetter ? '≥' : '≤'} ${pct(target)}`,
        pass: v === null || target === null ? null : higherIsBetter ? v >= target : v <= target,
      };
    };
    rows.push(rate('偵測率', m.detection_rate, 'hits', 'trials', true));
    rows.push(rate('誤報率', m.false_alarm_rate, 'false_alarms', 'trials', false));
    const le = m.location_error_m;
    rows.push({
      label: '位置誤差',
      value: le?.mean === null || le?.mean === undefined ? '—' : `${fmt(le.mean, 2)} m（最大 ${fmt(le.max, 2)}）`,
      counts: le ? `n=${le.n}` : '',
      target: le ? `< ${fmt(le.target, 1)} m` : '—',
      pass: le?.mean === null || le?.mean === undefined ? null : le.mean < le.target,
    });
    rows.push(rate('觀察點到達率', m.checkpoint_reach_rate, 'reached', 'total', true));
    rows.push(rate('停靠成功率', m.dock_success_rate, 'docked', 'runs', true));
  }

  return (
    <section className="card">
      <div className="card-head">
        <h3>評估指標</h3>
        <button type="button" className="small" onClick={() => setTick((t) => t + 1)}>
          重新整理
        </button>
      </div>
      {err && <p className="error-text small">{err}</p>}
      {!m && !err && <p className="muted">載入中…</p>}
      {m && (
        <table className="table metrics">
          <thead>
            <tr>
              <th>指標</th>
              <th>目前</th>
              <th>次數</th>
              <th>目標</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.label}>
                <td>{r.label}</td>
                <td>
                  <span className={r.pass === null ? '' : r.pass ? 'ok-text' : 'error-text'}>{r.value}</span>
                </td>
                <td className="muted">{r.counts}</td>
                <td className="muted">{r.target}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="muted small">只有填了「實際情況」的巡邏結果會算進偵測率、誤報率和位置誤差。</p>
    </section>
  );
}
