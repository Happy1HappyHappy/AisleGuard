import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../lib/api';
import type { CheckpointResult, MapMeta, Metrics, PatrolStatus, Run, RunMode, SafeArea } from '../lib/api';
import { DETECTED_BY_LABEL, MODE_LABEL, RESULT_LABEL, RUN_STATE_LABEL, TERMINAL_STATES } from '../lib/constants';
import { elapsedMs, fmt, formatDuration, formatTime, pct, plural } from '../lib/storage';
import { paths } from '../lib/router';
import { lastResults } from '../lib/summary';
import { useWsMessages } from '../lib/ws';
import { Banner, Empty, MapTabs, PageHeader, Photo, Tag, resultTone, type Tone } from '../components/ui';
import { BuildingMap } from '../components/BuildingMap';
import { dockCheckLine } from '../components/DockCheck';

interface Props {
  map: MapMeta | null;
  maps: MapMeta[];
  bridgeConnected: boolean;
}

const HISTORY_DETAILS = 15;

function upsertRun(list: Run[], r: Run): Run[] {
  const idx = list.findIndex((x) => x.id === r.id);
  const next = idx >= 0 ? list.map((x) => (x.id === r.id ? { ...x, ...r, results: r.results ?? x.results } : x)) : [r, ...list];
  return next.sort((a, b) => b.id - a.id);
}

/** One short verdict for a run, for the history table. */
function runVerdict(r: Run, detail: Run | undefined): { text: string; tone: Tone } {
  if (!TERMINAL_STATES.has(r.state)) {
    return { text: r.total ? `In progress ${(r.index ?? 0) + 1}/${r.total}` : 'In progress', tone: 'dark' };
  }
  if (r.state === 'failed') return { text: 'Failed', tone: 'warn' };
  const res = [...lastResults(detail?.results).values()];
  if (r.mode === 'setup') {
    const n = res.filter((x) => x.result === 'captured').length;
    return { text: detail ? `${plural(n, 'photo')} taken` : 'Setup done', tone: r.state === 'cancelled' ? 'muted' : 'clear' };
  }
  const blocked = res.filter((x) => x.result === 'obstructed').length;
  const missed = res.filter((x) => x.result !== 'obstructed' && x.result !== 'clear').length;
  if (r.state === 'cancelled') return { text: blocked ? `Cancelled, ${blocked} blocked` : 'Cancelled', tone: blocked ? 'blocked' : 'muted' };
  if (!detail) return { text: 'Done', tone: 'muted' };
  if (blocked) return { text: `${blocked} blocked`, tone: 'blocked' };
  if (missed) return { text: `${missed} not reached`, tone: 'warn' };
  return { text: 'All clear', tone: 'clear' };
}

export function PatrolPage({ map, maps, bridgeConnected }: Props) {
  const [runs, setRuns] = useState<Run[]>([]);
  const [details, setDetails] = useState<Map<number, Run>>(new Map());
  const [areas, setAreas] = useState<SafeArea[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [status, setStatus] = useState<PatrolStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [metricsKey, setMetricsKey] = useState(0);

  const mapId = map?.id ?? null;
  const selectedRef = useRef(selectedRunId);
  selectedRef.current = selectedRunId;

  const loadDetail = useCallback(async (runId: number) => {
    try {
      const r = await api.getRun(runId);
      setDetails((d) => new Map(d).set(runId, r));
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, []);

  const load = useCallback(async () => {
    if (mapId === null) return;
    try {
      const [r, a] = await Promise.all([api.listRuns(mapId), api.listAreas(mapId)]);
      const sorted = r.sort((x, y) => y.id - x.id);
      setRuns(sorted);
      setAreas(a);
      setError(null);
      const full = await Promise.all(sorted.slice(0, HISTORY_DETAILS).map((x) => api.getRun(x.id)));
      setDetails(new Map(full.map((x) => [x.id, x])));
      setSelectedRunId((cur) => cur ?? sorted[0]?.id ?? null);
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, [mapId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (selectedRunId !== null && !details.has(selectedRunId)) void loadDetail(selectedRunId);
  }, [selectedRunId, details, loadDetail]);

  useWsMessages((m) => {
    if (m.type === 'run') {
      const r = m.data;
      if (mapId === null || r.map_id !== mapId) return;
      setRuns((rs) => upsertRun(rs, r));
      if (r.results) setDetails((d) => new Map(d).set(r.id, { ...(d.get(r.id) ?? r), ...r }));
      else void loadDetail(r.id);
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
  const usable = areas
    .filter((a) => a.checkpoint?.pose)
    .sort((a, b) => a.checkpoint!.order - b.checkpoint!.order || a.checkpoint!.id - b.checkpoint!.id);

  const disabledReason = !map
    ? 'Pick a map first.'
    : !bridgeConnected
      ? 'The robot link (rosbridge) is down, so the robot would not get the command.'
      : !map.dock_pose
        ? 'Set the dock on the map first (Maps and checkpoints, Set dock).'
        : usable.length === 0
          ? 'This map has no usable checkpoints yet.'
          : activeRun
            ? 'A patrol is already running.'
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
      setDetails((d) => new Map(d).set(r.id, r));
      setStatus(null);
      setSelectedRunId(r.id);
    });

  const cancel = () =>
    act(async () => {
      if (!activeRun) return;
      const r = await api.cancelRun(activeRun.id);
      setRuns((rs) => upsertRun(rs, r));
    });

  const onResultSaved = (res: CheckpointResult) => {
    setDetails((ds) => {
      const d = ds.get(res.run_id);
      if (!d) return ds;
      return new Map(ds).set(res.run_id, { ...d, results: (d.results ?? []).map((x) => (x.id === res.id ? res : x)) });
    });
    setMetricsKey((k) => k + 1);
  };

  const header = (
    <PageHeader
      title="Patrols"
      subtitle="Start a patrol, follow it live, and record what was really there so the evaluation numbers are right."
      actions={
        <>
          <button type="button" disabled={!!disabledReason || busy} onClick={() => start('setup')} title={disabledReason ?? undefined}>
            Setup run
          </button>
          <button type="button" className="primary" disabled={!!disabledReason || busy} onClick={() => start('patrol')} title={disabledReason ?? undefined}>
            Start patrol
          </button>
        </>
      }
    />
  );

  if (!map) {
    return (
      <div className="page">
        {header}
        <div className="card">
          <Empty>
            {maps.length ? 'Pick a map above.' : 'No maps yet.'} <a href={paths.maps()}>Go to Maps and checkpoints</a>.
          </Empty>
        </div>
      </div>
    );
  }

  const liveStatus = activeRun && status && status.run_id === activeRun.id ? status : null;
  const index = liveStatus?.index ?? activeRun?.index ?? null;
  const total = liveStatus?.total ?? activeRun?.total ?? null;
  const currentCp = liveStatus?.checkpoint_id ?? activeRun?.checkpoint_id ?? null;
  const state = liveStatus?.state ?? activeRun?.state ?? '';
  const progress = index !== null && total ? Math.min(1, (index + (state === 'observing' ? 0.5 : 0)) / total) : 0;
  const activeResults = activeRun ? lastResults(details.get(activeRun.id)?.results) : new Map<number, CheckpointResult>();
  const detail = selectedRunId !== null ? details.get(selectedRunId) ?? runs.find((r) => r.id === selectedRunId) ?? null : null;

  return (
    <div className="page">
      {header}
      <MapTabs maps={maps} mapId={map.id} hrefFor={(id) => paths.patrols(id)} />
      {disabledReason && !activeRun && <p className="muted small action-note">{disabledReason}</p>}
      {error && <Banner onClose={() => setError(null)}>{error}</Banner>}

      <section className="card">
        <div className="card-head">
          <h2 className="card-title">Current patrol</h2>
          {activeRun && (
            <button type="button" className="danger" onClick={cancel} disabled={busy}>
              Stop and return to dock
            </button>
          )}
        </div>
        {!activeRun ? (
          <Empty>
            No patrol is running. {plural(usable.length, 'checkpoint')} ready on {map.name}. Run a setup run while every zone is clear, so
            alerts have a reference photo to compare with.
          </Empty>
        ) : (
          <div className="stack">
            <div className="row wrap">
              <Tag tone="dark">Run {activeRun.id}</Tag>
              <strong>{MODE_LABEL[activeRun.mode] ?? activeRun.mode}</strong>
              <span className="muted">
                {RUN_STATE_LABEL[state] ?? state}
                {currentCp !== null && cpAreaName.has(currentCp) && `: ${cpAreaName.get(currentCp)}`}
              </span>
            </div>
            <div className="mini-bar big" aria-label="Patrol progress">
              <div style={{ width: `${progress * 100}%` }} />
            </div>
            <p className="small muted">
              {total ? `Checkpoint ${index !== null ? index + 1 : '—'} of ${total}` : 'Waiting for the robot to answer…'} · started{' '}
              {formatTime(activeRun.started_at)}
              {(liveStatus?.message || activeRun.message) && ` · ${liveStatus?.message || activeRun.message}`}
            </p>
            <div className="cp-chips">
              {usable.map((a) => {
                const r = activeResults.get(a.checkpoint!.id);
                const tone = r ? resultTone(r.result) : a.checkpoint!.id === currentCp ? 'dark' : 'muted';
                return (
                  <span key={a.id} className={`cp-chip cp-chip-${tone}`}>
                    {r ? (r.result === 'obstructed' ? '× ' : r.result === 'clear' || r.result === 'captured' ? '✓ ' : '! ') : ''}
                    {a.name}
                  </span>
                );
              })}
            </div>
          </div>
        )}
      </section>

      <div className="split split-main">
        <section className="card grow">
          <div className="card-head">
            <h2 className="card-title">Run history</h2>
            <span className="muted small">{plural(runs.length, 'run')}</span>
          </div>
          {runs.length === 0 ? (
            <Empty>No runs yet.</Empty>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Run</th>
                    <th>Type</th>
                    <th>Started</th>
                    <th>Took</th>
                    <th>Result</th>
                    <th>Dock</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => {
                    const v = runVerdict(r, details.get(r.id));
                    return (
                      <tr
                        key={r.id}
                        className={r.id === selectedRunId ? 'selected' : ''}
                        onClick={() => setSelectedRunId(r.id)}
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            setSelectedRunId(r.id);
                          }
                        }}
                        aria-selected={r.id === selectedRunId}
                      >
                        <td className="strong">#{r.id}</td>
                        <td>{MODE_LABEL[r.mode] ?? r.mode}</td>
                        <td>{formatTime(r.started_at)}</td>
                        <td>{TERMINAL_STATES.has(r.state) ? formatDuration(elapsedMs(r.started_at, r.ended_at)) : '—'}</td>
                        <td>
                          <Tag tone={v.tone}>{v.text}</Tag>
                        </td>
                        <td>{r.docked === null || r.docked === undefined ? '—' : r.docked ? 'Docked' : 'Failed'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <aside className="side side-wide">
          {detail ? (
            <section className="card">
              <div className="card-head">
                <h2 className="card-title">
                  Run {detail.id}: {MODE_LABEL[detail.mode] ?? detail.mode}
                </h2>
                <button type="button" className="small" onClick={() => void loadDetail(detail.id)}>
                  Refresh
                </button>
              </div>
              <p className="muted small">
                {RUN_STATE_LABEL[detail.state] ?? detail.state} · {formatTime(detail.started_at)} to {formatTime(detail.ended_at)}
                {detail.message ? ` · ${detail.message}` : ''}
              </p>
              {detail.dock_check && (
                <p className={`small dock-line dock-line-${detail.dock_check.status}`}>{dockCheckLine(detail.dock_check)}</p>
              )}
              {!detail.results || detail.results.length === 0 ? (
                <Empty>No checkpoint results yet.</Empty>
              ) : (
                <ul className="result-list">
                  {detail.results.map((res) => (
                    <li key={res.id}>
                      <ResultRow result={res} />
                      {res.result !== 'unreachable' && <WhatRobotSaw result={res} map={map} areas={areas} />}
                      {detail.mode === 'patrol' && <GroundTruthForm key={res.id} result={res} onSaved={onResultSaved} />}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          ) : (
            <section className="card">
              <Empty>Select a run to see its results.</Empty>
            </section>
          )}
        </aside>
      </div>

      <MetricsPanel mapId={map.id} refreshKey={metricsKey} />
    </div>
  );
}

function ResultRow({ result }: { result: CheckpointResult }) {
  const d = result.detail ?? {};
  const parts: string[] = [];
  const where = d.location ? ` at (${fmt(d.location.x)}, ${fmt(d.location.y)})` : '';
  if (d.detected_by) parts.push(`Found by ${DETECTED_BY_LABEL[d.detected_by] ?? d.detected_by}${where}`);
  else if (where) parts.push(`Found${where}`);
  if (d.lidar_points !== undefined) parts.push(`LiDAR ${d.lidar_points} points${d.lidar_ratio !== undefined ? ` (${pct(d.lidar_ratio)})` : ''}`);
  if (d.depth_voxels !== undefined) parts.push(`depth ${d.depth_voxels} voxels${d.depth_ratio !== undefined ? ` (${pct(d.depth_ratio)})` : ''}`);
  if (d.observe_s !== undefined) parts.push(`checked for ${fmt(d.observe_s, 1)} s`);
  if (d.floor_fit) parts.push(`floor fit: ${d.floor_fit}`);
  return (
    <div className="result-row">
      <div className="row wrap">
        <strong>{result.area_name}</strong>
        <Tag tone={resultTone(result.result)}>{RESULT_LABEL[result.result] ?? result.result}</Tag>
        <span className="muted small">{formatTime(result.created_at)}</span>
      </div>
      {parts.length > 0 && <p className="muted small">{parts.join(' · ')}</p>}
    </div>
  );
}

/** The camera photo and the LiDAR points the robot judged this checkpoint by. */
function WhatRobotSaw({ result, map, areas }: { result: CheckpointResult; map: MapMeta | null; areas: SafeArea[] }) {
  const d = result.detail ?? {};
  const area = areas.find((a) => a.id === result.area_id) ?? null;
  const scan = d.scan ?? [];
  const inside = d.scan_inside ?? [];
  const pose = d.robot_pose ?? area?.checkpoint?.pose ?? null;
  if (!result.photo_url && scan.length === 0) return null;
  return (
    <details className="result-seen">
      <summary>What the robot saw</summary>
      <div className="result-seen-body">
        <Photo
          url={api.apiUrl(result.photo_url ?? null)}
          label={`Camera photo at ${result.area_name}`}
          caption={<>Camera, with the zone drawn in</>}
        />
        {map && area && map.id === area.map_id ? (
          <figure className="photo">
            <div className="navy-frame">
              <BuildingMap
                map={map}
                areas={[area]}
                checkpoints={area.checkpoint ? [area.checkpoint] : []}
                status={area.checkpoint ? new Map([[area.checkpoint.id, 'target']]) : undefined}
                robot={pose ? { pose } : null}
                highlightAreaId={area.id}
                hit={d.location ?? null}
                scan={scan}
                scanInside={inside}
                focusAreaIds={[area.id]}
                aspect={4 / 3}
                ariaLabel={`Top view of ${result.area_name}: LiDAR points from the checkpoint, the zone and the robot`}
              />
            </div>
            <figcaption>
              LiDAR: {scan.length ? `${scan.length} points of the last scan (blue)` : 'no scan recorded'}
              {inside.length ? `, ${inside.length} inside the zone (orange)` : ', none inside the zone'}
            </figcaption>
          </figure>
        ) : (
          <p className="muted small">The zone of this result is no longer on the map.</p>
        )}
      </div>
    </details>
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
      setMsg({ ok: false, text: 'Choose whether something was really there.' });
      return;
    }
    const nx = x.trim() === '' ? null : Number(x);
    const ny = y.trim() === '' ? null : Number(y);
    if ((nx !== null && !Number.isFinite(nx)) || (ny !== null && !Number.isFinite(ny))) {
      setMsg({ ok: false, text: 'x and y must be numbers in meters.' });
      return;
    }
    if (obstructed === 'yes' && (nx === null) !== (ny === null)) {
      setMsg({ ok: false, text: 'Fill in both x and y, or leave both empty.' });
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
      setMsg({ ok: true, text: 'Saved' });
    } catch (e) {
      setMsg({ ok: false, text: api.errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="gt">
      <summary>
        What was really there (for evaluation): {gt ? (gt.obstructed ? 'an obstacle' : 'nothing') : 'not recorded'}
      </summary>
      <div className="gt-body">
        <div className="row wrap">
          <label className="check">
            <input type="radio" name={`gt-${result.id}`} checked={obstructed === 'yes'} onChange={() => setObstructed('yes')} />
            Obstacle
          </label>
          <label className="check">
            <input type="radio" name={`gt-${result.id}`} checked={obstructed === 'no'} onChange={() => setObstructed('no')} />
            Clear
          </label>
          <label className="check">
            <input type="checkbox" checked={walking} onChange={(e) => setWalking(e.target.checked)} />
            Someone walked by
          </label>
        </div>
        {obstructed === 'yes' && (
          <div className="row wrap">
            <label className="field compact">
              <span>Measured x (m)</span>
              <input value={x} onChange={(e) => setX(e.target.value)} inputMode="decimal" />
            </label>
            <label className="field compact">
              <span>Measured y (m)</span>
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
                Use detected position
              </button>
            )}
          </div>
        )}
        <label className="field">
          <span>Note</span>
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="For example: 30 cm box" />
        </label>
        <div className="row">
          <button type="button" className="small primary" onClick={save} disabled={busy}>
            {busy ? 'Saving…' : 'Save'}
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
        counts: metric && metric[num] !== undefined ? `${metric[num] ?? 0} of ${metric[den] ?? 0}` : '',
        target: target === null ? '—' : `${higherIsBetter ? '≥' : '≤'} ${pct(target)}`,
        pass: v === null || target === null ? null : higherIsBetter ? v >= target : v <= target,
      };
    };
    rows.push(rate('Detection rate', m.detection_rate, 'hits', 'trials', true));
    rows.push(rate('False alarm rate', m.false_alarm_rate, 'false_alarms', 'trials', false));
    const le = m.location_error_m;
    rows.push({
      label: 'Location error',
      value: le?.mean === null || le?.mean === undefined ? '—' : `${fmt(le.mean, 2)} m (max ${fmt(le.max, 2)})`,
      counts: le ? `n = ${le.n}` : '',
      target: le ? `< ${fmt(le.target, 1)} m` : '—',
      pass: le?.mean === null || le?.mean === undefined ? null : le.mean < le.target,
    });
    rows.push(rate('Checkpoint reach rate', m.checkpoint_reach_rate, 'reached', 'total', true));
    rows.push(rate('Docking success', m.dock_success_rate, 'docked', 'runs', true));
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2 className="card-title">Evaluation</h2>
        <button type="button" className="small" onClick={() => setTick((t) => t + 1)}>
          Refresh
        </button>
      </div>
      {err && <p className="error-text small">{err}</p>}
      {!m && !err && <p className="muted">Loading…</p>}
      {m && (
        <div className="table-wrap">
          <table className="table metrics">
            <thead>
              <tr>
                <th>Metric</th>
                <th>Now</th>
                <th>Count</th>
                <th>Target</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.label}>
                  <td className="strong">{r.label}</td>
                  <td>
                    <span className={r.pass === null ? '' : r.pass ? 'ok-text' : 'error-text'}>{r.value}</span>
                  </td>
                  <td className="muted">{r.counts}</td>
                  <td className="muted">{r.target}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small">Only results with "What was really there" filled in count toward detection rate, false alarms and location error.</p>
    </section>
  );
}
