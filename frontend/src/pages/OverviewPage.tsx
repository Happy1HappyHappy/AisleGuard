import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../lib/api';
import type { AlertEvent, MapMeta } from '../lib/api';
import type { Bridge } from '../App';
import { DETECTED_BY_LABEL, RUN_STATE_LABEL, TERMINAL_STATES } from '../lib/constants';
import { elapsedMs, fmt, formatClock, formatDuration, formatNow, formatTime, plural } from '../lib/storage';
import { navigate, paths } from '../lib/router';
import { loadSummary, robotPose, type MapSummary } from '../lib/summary';
import { useWsMessages } from '../lib/ws';
import { BuildingMap } from '../components/BuildingMap';
import { CheckGlyph, CrossGlyph } from '../components/Icons';
import { Banner, Empty, PageHeader } from '../components/ui';

export function OverviewPage({ maps, bridge }: { maps: MapMeta[]; bridge: Bridge }) {
  const [summaries, setSummaries] = useState<Map<number, MapSummary>>(new Map());
  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(() => new Date());
  const [startMapId, setStartMapId] = useState<number | null>(null);
  const mapsRef = useRef(maps);
  mapsRef.current = maps;

  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 30000);
    return () => clearInterval(t);
  }, []);

  const loadOne = useCallback(async (mapId: number) => {
    const m = mapsRef.current.find((x) => x.id === mapId);
    if (!m) return;
    try {
      const s = await loadSummary(m);
      setSummaries((prev) => new Map(prev).set(mapId, s));
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, []);

  const loadEvents = useCallback(async () => {
    try {
      setEvents(await api.listEvents());
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, []);

  useEffect(() => {
    for (const m of maps) void loadOne(m.id);
    void loadEvents();
  }, [maps, loadOne, loadEvents]);

  useWsMessages((m) => {
    if (m.type === 'run') void loadOne(m.data.map_id);
    else if (m.type === 'alert') {
      setEvents((es) => [m.data, ...es.filter((e) => e.id !== m.data.id)]);
      void loadOne(m.data.map_id);
    } else if (m.type === 'status') {
      // Keep the moving parts (state, current checkpoint) fresh between run messages.
      setSummaries((prev) => {
        for (const [id, s] of prev) {
          if (s.active?.id === m.data.run_id) {
            const active = { ...s.active, state: m.data.state, checkpoint_id: m.data.checkpoint_id, index: m.data.index, total: m.data.total };
            return new Map(prev).set(id, { ...s, active });
          }
        }
        return prev;
      });
    }
  });

  const list = maps.map((m) => summaries.get(m.id)).filter((s): s is MapSummary => !!s);
  const active = list.find((s) => s.active) ?? null;
  // One robot: it is wherever it last ran.
  const robotMapId =
    active?.map.id ??
    [...list].sort((a, b) => (b.runs[0]?.id ?? 0) - (a.runs[0]?.id ?? 0)).find((s) => s.runs.length)?.map.id ??
    list[0]?.map.id ??
    null;
  const robotSummary = list.find((s) => s.map.id === robotMapId) ?? null;

  const totals = list.reduce(
    (t, s) => ({
      clear: t.clear + s.counts.clear,
      blocked: t.blocked + s.counts.blocked,
      unreachable: t.unreachable + s.counts.unreachable,
      pending: t.pending + s.counts.pending,
      total: t.total + s.counts.total,
    }),
    { clear: 0, blocked: 0, unreachable: 0, pending: 0, total: 0 },
  );
  const checked = totals.clear + totals.blocked + totals.unreachable;
  const pendingWhere = list
    .filter((s) => s.counts.pending > 0)
    .map((s) => `${s.counts.pending} in ${s.map.name}`)
    .join(', ');

  const open = useMemo(() => events.filter((e) => !e.acknowledged), [events]);
  const resolved = useMemo(() => events.filter((e) => e.acknowledged).slice(0, 3), [events]);
  const mapName = (id: number) => maps.find((m) => m.id === id)?.name ?? `Map ${id}`;

  const startTarget = startMapId ?? robotMapId ?? maps[0]?.id ?? null;
  const startSummary = list.find((s) => s.map.id === startTarget) ?? null;
  const startReason = !bridge.connected
    ? 'The robot link (rosbridge) is down, so the robot would not get the command.'
    : active
      ? 'A patrol is already running.'
      : !startSummary
        ? 'Upload a map first.'
        : !startSummary.map.dock_pose
          ? `Set the dock on ${startSummary.map.name} first.`
          : startSummary.checkpoints.length === 0
            ? `${startSummary.map.name} has no checkpoints yet.`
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

  const start = () =>
    act(async () => {
      if (startTarget === null) return;
      await api.startRun(startTarget, 'patrol');
      await loadOne(startTarget);
    });
  const stop = () =>
    act(async () => {
      if (!active?.active) return;
      await api.cancelRun(active.active.id);
      await loadOne(active.map.id);
    });

  return (
    <div className="page">
      <PageHeader
        title="Overview"
        subtitle={`${formatNow(now)}. Updates live.`}
        actions={
          <>
            {active ? (
              <button type="button" onClick={stop} disabled={busy}>
                Stop and return to dock
              </button>
            ) : (
              maps.length > 1 && (
                <label className="inline-select">
                  <span className="visually-hidden">Map to patrol</span>
                  <select value={startTarget ?? ''} onChange={(e) => setStartMapId(Number(e.target.value))}>
                    {maps.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                </label>
              )
            )}
            <button type="button" className="primary" onClick={start} disabled={busy || !!startReason} title={startReason ?? undefined}>
              Start patrol now
            </button>
          </>
        }
      />
      {error && <Banner onClose={() => setError(null)}>{error}</Banner>}
      {startReason && !active && maps.length > 0 && <p className="muted small action-note">{startReason}</p>}

      <section className="split" aria-label="Patrol progress">
        <div className="card progress-card">
          <p className="progress-title">
            {active ? 'This patrol: ' : 'Latest patrols: '}
            <strong>{checked}</strong> of {plural(totals.total, 'checkpoint')} checked
          </p>
          <div className="stack-bar" aria-hidden="true">
            <div className="seg-clear" style={{ width: `${totals.total ? (totals.clear / totals.total) * 100 : 0}%` }} />
            {totals.blocked > 0 && <div className="seg-blocked" style={{ width: `${(totals.blocked / totals.total) * 100}%` }} />}
            {totals.unreachable > 0 && <div className="seg-warn" style={{ width: `${(totals.unreachable / totals.total) * 100}%` }} />}
          </div>
          <ul className="legend-row">
            <li>
              <span className="sw sw-clear" />
              Clear {totals.clear}
            </li>
            <li>
              <span className="sw sw-blocked" />
              Blocked {totals.blocked}
            </li>
            {totals.unreachable > 0 && (
              <li>
                <span className="sw sw-warn" />
                Couldn't reach {totals.unreachable}
              </li>
            )}
            <li>
              <span className="sw sw-pending" />
              Not checked yet {totals.pending}
              {pendingWhere && ` (${pendingWhere})`}
            </li>
          </ul>
        </div>

        {open.length > 0 ? (
          <AlertCard ev={open[0]} more={open.length - 1} mapName={mapName(open[0].map_id)} />
        ) : (
          <div className="card calm-card">
            <div className="calm-head">
              <span className="round round-clear">
                <CheckGlyph size={12} />
              </span>
              <strong>No open incidents</strong>
            </div>
            <p className="muted">
              {events.length
                ? `Every incident so far has been resolved. The last one was found ${formatTime(events[0].created_at)}.`
                : 'The robot has not flagged anything yet.'}
            </p>
            <a className="text-link" href={paths.incidents()}>
              See all incidents
            </a>
          </div>
        )}
      </section>

      <div className="split split-main">
        <section className="grow" aria-labelledby="bld-title">
          <div className="section-head">
            <h2 id="bld-title">Live status by map</h2>
            <ul className="map-legend" aria-label="Legend">
              <li>
                <span className="lg lg-clear" />
                Clear
              </li>
              <li>
                <span className="lg lg-blocked" />
                Blocked
              </li>
              <li>
                <span className="lg lg-pending" />
                Not checked yet
              </li>
              <li>
                <span className="lg lg-robot" />
                Robot
              </li>
              <li>
                <span className="lg lg-route" />
                Patrol path
              </li>
            </ul>
          </div>
          {maps.length === 0 ? (
            <div className="card">
              <Empty>
                No maps yet. <a href={paths.maps()}>Upload a map</a> to start.
              </Empty>
            </div>
          ) : (
            <div className="building-grid">
              {maps.map((m) => {
                const s = summaries.get(m.id);
                return s ? (
                  <BuildingCard key={m.id} s={s} withRobot={m.id === robotMapId} />
                ) : (
                  <article key={m.id} className="building-card loading">
                    <h3>{m.name}</h3>
                    <p>Loading…</p>
                  </article>
                );
              })}
            </div>
          )}
        </section>

        <aside className="side">
          <RobotCard summary={robotSummary} bridge={bridge} />
          <LastPatrolCard list={list} />
          <section className="card">
            <h2 className="card-title">Resolved recently</h2>
            {resolved.length === 0 ? (
              <p className="muted small">Nothing resolved yet.</p>
            ) : (
              <ul className="resolved-list">
                {resolved.map((e) => (
                  <li key={e.id}>
                    <span className="round round-clear-soft">
                      <CheckGlyph size={10} />
                    </span>
                    <div>
                      <a href={paths.incident(e.id)} className="strong-link">
                        {mapName(e.map_id)}: {e.area_name}
                      </a>
                      <p className="muted small">
                        Found {formatTime(e.created_at)} by {DETECTED_BY_LABEL[e.detected_by ?? ''] ?? 'the robot'}. Marked resolved.
                      </p>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}

function AlertCard({ ev, more, mapName }: { ev: AlertEvent; more: number; mapName: string }) {
  const by = DETECTED_BY_LABEL[ev.detected_by ?? ''] ?? 'the sensors';
  const amount = [
    ev.lidar_points ? `${ev.lidar_points} LiDAR points` : null,
    ev.depth_voxels ? `${ev.depth_voxels} depth voxels` : null,
  ]
    .filter(Boolean)
    .join(' and ');
  return (
    <div className="card alert-card" role="alert">
      <div className="alert-head">
        <span className="round round-blocked">
          <CrossGlyph size={12} />
        </span>
        <strong>
          {ev.area_name} in {mapName} is blocked
        </strong>
      </div>
      <p>
        {by} found something inside the zone{amount ? ` (${amount})` : ''} at {formatClock(ev.created_at)}.
        {more > 0 && ` ${plural(more, 'more incident')} ${more === 1 ? 'is' : 'are'} also open.`}
      </p>
      <button type="button" className="primary" onClick={() => navigate(paths.incident(ev.id))}>
        Review and resolve
      </button>
    </div>
  );
}

function BuildingCard({ s, withRobot }: { s: MapSummary; withRobot: boolean }) {
  const { map, counts, active, latest } = s;
  const checked = counts.clear + counts.blocked + counts.unreachable;
  const running = active?.mode === 'patrol' ? active : null;
  let badge: { text: string; tone: string };
  if (active) badge = { text: active.mode === 'setup' ? 'Setup run' : 'Patrolling', tone: 'light' };
  else if (counts.blocked > 0) badge = { text: `${counts.blocked} blocked`, tone: 'orange' };
  else if (!latest) badge = { text: 'Not patrolled yet', tone: 'muted' };
  else if (counts.unreachable > 0) badge = { text: `${counts.unreachable} not reached`, tone: 'amber' };
  else if (counts.pending > 0) badge = { text: 'Standby', tone: 'muted' };
  else badge = { text: 'All clear', tone: 'sky' };

  const nextCp = running?.checkpoint_id ? s.areas.find((a) => a.checkpoint?.id === running.checkpoint_id) : null;
  let meta: string;
  if (running) meta = `Started ${formatClock(running.started_at)}${nextCp ? `, ${running.state === 'observing' ? 'checking' : 'next stop'} ${nextCp.name}` : ''}`;
  else if (active) meta = `${RUN_STATE_LABEL[active.state] ?? active.state}`;
  else if (latest) meta = `Ran ${formatClock(latest.started_at)} to ${formatClock(latest.ended_at)}`;
  else meta = s.checkpoints.length ? 'Run a patrol to check it' : 'No checkpoints yet';

  const pose = withRobot ? robotPose(s) : null;
  return (
    <article className="building-card">
      <div className="bc-head">
        <div className="bc-title">
          <h3>
            <a href={paths.maps(map.id)}>{map.name}</a>
          </h3>
          <span>{plural(s.checkpoints.length, 'checkpoint')}</span>
        </div>
        <span className={`bc-badge bc-${badge.tone}`}>{badge.text}</span>
      </div>
      <div className="bc-map">
        <BuildingMap
          map={map}
          areas={s.areas}
          checkpoints={s.checkpoints}
          status={s.status}
          showRoute={!!running}
          route={s.route}
          robot={pose ? { pose, label: 'Robot' } : null}
          ariaLabel={`${map.name} floor plan with checkpoint status${pose ? ' and robot position' : ''}`}
        />
      </div>
      <div className="bc-foot">
        <div className="bc-bar" aria-hidden="true">
          <div style={{ width: `${counts.total ? (checked / counts.total) * 100 : 0}%` }} />
        </div>
        <div className="bc-meta">
          <strong>
            {checked} of {counts.total} checked
          </strong>
          <span>{meta}</span>
        </div>
      </div>
    </article>
  );
}

function RobotCard({ summary, bridge }: { summary: MapSummary | null; bridge: Bridge }) {
  const run = summary?.active ?? null;
  let state: string;
  let detail: string;
  if (!bridge.connected) {
    state = 'Offline';
    detail = 'The robot link (rosbridge) is not connected.';
  } else if (run && summary) {
    state = run.mode === 'setup' ? 'Setup run' : 'Patrolling';
    const cp = summary.areas.find((a) => a.checkpoint?.id === run.checkpoint_id);
    const step = run.total ? `checkpoint ${(run.index ?? 0) + 1} of ${run.total}` : '';
    detail = `${summary.map.name}: ${RUN_STATE_LABEL[run.state] ?? run.state}${cp ? `, ${cp.name}` : ''}${step ? ` (${step})` : ''}`;
  } else {
    const last = summary?.runs[0];
    state = last && last.docked === false ? 'Not docked' : 'Docked';
    detail = summary ? `At the dock on ${summary.map.name}.` : 'Waiting for a map.';
    if (last && last.docked === false) detail = `The last run on ${summary?.map.name} ended without docking.`;
    if (last?.dock_check?.status === 'failed') {
      state = 'Stayed docked';
      detail = `The last patrol on ${summary?.map.name} did not start: the marked dock does not match the LiDAR. Fix it on Maps and checkpoints.`;
    } else if (last?.dock_check?.status === 'corrected') {
      detail += ` The dock is marked ${fmt(last.dock_check.offset_m, 2)} m off; review it on Maps and checkpoints.`;
    }
  }
  const progress = run?.total ? Math.min(1, ((run.index ?? 0) + (run.state === 'observing' ? 0.5 : 0)) / run.total) : run ? 0 : null;
  return (
    <section className="card">
      <h2 className="card-title">Robot</h2>
      <div className="robot-row">
        <div className="robot-line">
          <strong>TurtleBot 4</strong>
          <span>{state}</span>
        </div>
        <p className="muted small">{detail}</p>
        {progress !== null && (
          <div className="mini-bar" aria-label="Patrol progress">
            <div style={{ width: `${progress * 100}%` }} />
          </div>
        )}
        {bridge.url && <p className="faint small mono">{bridge.url}</p>}
      </div>
    </section>
  );
}

function LastPatrolCard({ list }: { list: MapSummary[] }) {
  const runs = list.flatMap((s) => s.runs.filter((r) => r.mode === 'patrol' && TERMINAL_STATES.has(r.state)).map((r) => ({ r, s })));
  runs.sort((a, b) => b.r.id - a.r.id);
  const last = runs[0];
  return (
    <section className="card">
      <h2 className="card-title">Last finished patrol</h2>
      {!last ? (
        <p className="muted small">No patrol has finished yet.</p>
      ) : (
        <>
          <p className="big-line">
            <strong>{formatClock(last.r.started_at)}</strong> {last.s.map.name}
          </p>
          <p className="muted small">
            {last.r.dock_check?.status === 'failed'
              ? 'Did not leave the dock: the marked dock pose did not match the LiDAR.'
              : `${RUN_STATE_LABEL[last.r.state] ?? last.r.state} after ${formatDuration(elapsedMs(last.r.started_at, last.r.ended_at))}${
                  last.r.docked === true ? ', docked again.' : last.r.docked === false ? ', but docking failed.' : '.'
                }`}
          </p>
        </>
      )}
      <a className="text-link" href={paths.patrols(last?.s.map.id ?? null)}>
        Manage patrols
      </a>
    </section>
  );
}
