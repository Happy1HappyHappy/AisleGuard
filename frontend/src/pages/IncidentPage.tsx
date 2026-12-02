import { useCallback, useEffect, useState } from 'react';
import * as api from '../lib/api';
import type { AlertEvent, MapMeta, Run, SafeArea } from '../lib/api';
import { DETECTED_BY_LABEL, TERMINAL_STATES } from '../lib/constants';
import { elapsedMs, fmt, formatClock, formatDuration, formatTime, plural } from '../lib/storage';
import { paths } from '../lib/router';
import { checkpointsOf, lastResults } from '../lib/summary';
import { useWsMessages } from '../lib/ws';
import { BuildingMap } from '../components/BuildingMap';
import { Banner, Empty, PageHeader, Photo, Tag } from '../components/ui';
import { zoneSize } from './MapPage';

interface Props {
  id: number;
  maps: MapMeta[];
  onChanged(): void;
}

export function IncidentPage({ id, maps, onChanged }: Props) {
  const [ev, setEv] = useState<AlertEvent | null>(null);
  const [missing, setMissing] = useState(false);
  const [areas, setAreas] = useState<SafeArea[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [restarted, setRestarted] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const found = (await api.listEvents()).find((e) => e.id === id) ?? null;
      setEv(found);
      setMissing(!found);
      if (!found) return;
      const [a, r] = await Promise.all([api.listAreas(found.map_id), api.getRun(found.run_id)]);
      setAreas(a);
      setRun(r);
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  useWsMessages((m) => {
    if (m.type === 'run' && ev && m.data.id === ev.run_id) setRun((r) => ({ ...(r ?? m.data), ...m.data, results: m.data.results ?? r?.results }));
  });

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

  if (!ev) {
    return (
      <div className="page">
        <PageHeader crumbs={[{ label: 'Incidents', href: paths.incidents() }]} title="Incident" />
        <div className="card">
          <Empty>{missing ? 'This incident no longer exists.' : error ?? 'Loading…'}</Empty>
        </div>
      </div>
    );
  }

  const map = maps.find((m) => m.id === ev.map_id) ?? null;
  const area = areas.find((a) => a.id === ev.area_id) ?? null;
  const by = ev.detected_by ? DETECTED_BY_LABEL[ev.detected_by] ?? ev.detected_by : 'the robot';
  const results = lastResults(run?.results);
  const cps = checkpointsOf(areas);
  const runClear = [...results.values()].filter((r) => r.result === 'clear').length;
  const runBlocked = [...results.values()].filter((r) => r.result === 'obstructed').length;
  const areaByCp = new Map(areas.filter((a) => a.checkpoint).map((a) => [a.checkpoint!.id, a]));

  const resolve = () =>
    act(async () => {
      setEv(await api.ackEvent(ev.id));
      onChanged();
    });

  const patrolAgain = () =>
    act(async () => {
      const r = await api.startRun(ev.map_id, 'patrol');
      setRestarted(r.id);
    });

  return (
    <div className="page">
      <PageHeader
        crumbs={[{ label: 'Incidents', href: paths.incidents() }, { label: formatTime(ev.created_at) }]}
        eyebrow={ev.acknowledged ? <Tag tone="clear">Resolved</Tag> : <Tag tone="open">Open</Tag>}
        title={`${ev.area_name} ${ev.acknowledged ? 'was blocked' : 'is blocked'}`}
        subtitle={`The robot found it at ${formatClock(ev.created_at)} during patrol run ${ev.run_id}${map ? ` on ${map.name}` : ''}. Detected by ${by}.`}
        actions={
          !ev.acknowledged && (
            <button type="button" className="primary" onClick={resolve} disabled={busy}>
              Mark resolved
            </button>
          )
        }
      />
      {error && <Banner onClose={() => setError(null)}>{error}</Banner>}
      {restarted !== null && (
        <Banner kind="info" onClose={() => setRestarted(null)}>
          Patrol run {restarted} started. <a href={paths.patrols(ev.map_id)}>Follow it on Patrols</a>.
        </Banner>
      )}

      <div className="split split-main">
        <div className="grow col-stack">
          <section className="card">
            <h2 className="card-title">Photo comparison</h2>
            <div className="photos">
              <Photo
                url={api.apiUrl(ev.reference_photo_url)}
                label="Reference photo"
                caption={
                  <>
                    <strong>Reference photo</strong> taken on a setup run, zone clear
                  </>
                }
              />
              <Photo
                url={api.apiUrl(ev.photo_url)}
                label="Photo from this patrol"
                caption={
                  <>
                    <strong>This patrol</strong> {formatTime(ev.created_at)}, from the viewing pose
                  </>
                }
              />
            </div>
          </section>

          <section className="card sensor-card">
            <div className="navy-frame">
              {map && area ? (
                <BuildingMap
                  map={map}
                  areas={[area]}
                  checkpoints={area.checkpoint ? [area.checkpoint] : []}
                  status={area.checkpoint ? new Map([[area.checkpoint.id, 'target']]) : undefined}
                  robot={area.checkpoint?.pose ? { pose: area.checkpoint.pose, label: 'Scan position' } : null}
                  showFov
                  highlightAreaId={area.id}
                  hit={ev.location}
                  focusAreaIds={[area.id]}
                  aspect={16 / 10}
                  ariaLabel={`Top view of ${ev.area_name}: the zone, the viewing pose, and where the obstacle was found`}
                />
              ) : (
                <div className="navy-empty">{map ? 'Loading the map…' : 'The map was deleted.'}</div>
              )}
            </div>
            <div className="sensor-text">
              <h2 className="card-title">{ev.detected_by === 'depth' ? 'Depth camera check' : 'LiDAR scan'}</h2>
              <p>
                {[
                  ev.lidar_points ? plural(ev.lidar_points, 'LiDAR point') : null,
                  ev.depth_voxels ? plural(ev.depth_voxels, 'depth voxel') : null,
                ]
                  .filter(Boolean)
                  .join(' and ') || 'Sensor readings'}{' '}
                landed inside the clear zone
                {ev.location ? `, centered at x ${fmt(ev.location.x)} m, y ${fmt(ev.location.y)} m` : ''}.
              </p>
              <p className="muted small">
                The orange dot is where the obstacle was found. The dashed box is the zone that must stay clear and the cone is what the
                camera saw from the viewing pose.
              </p>
            </div>
          </section>
        </div>

        <aside className="side side-wide">
          <section className="card">
            <h2 className="card-title">Detection details</h2>
            <dl className="kv kv-roomy">
              <dt>Found by</dt>
              <dd className="strong">{by}</dd>
              <dt>LiDAR points</dt>
              <dd>{ev.lidar_points ?? '—'}</dd>
              <dt>Depth voxels</dt>
              <dd>{ev.depth_voxels ?? '—'}</dd>
              <dt>Position</dt>
              <dd>{ev.location ? `x ${fmt(ev.location.x)} m, y ${fmt(ev.location.y)} m` : '—'}</dd>
              <dt>Zone size</dt>
              <dd>{area ? zoneSize(area.polygon) : '—'}</dd>
              <dt>Checked for</dt>
              <dd>{fmt(ev.duration_s, 1, ' s')}</dd>
            </dl>
            <p className="note">These numbers come straight from the robot's sensors. Someone should confirm on site.</p>
          </section>

          <section className="card">
            <h2 className="card-title">Progress</h2>
            <ol className="timeline">
              <li className="done">
                <strong>{formatClock(ev.created_at)}</strong>
                <span>The robot marked the zone blocked and saved the photo.</span>
              </li>
              <li className="done">
                <strong>{formatClock(ev.created_at)}</strong>
                <span>Alert shown on every open dashboard, and as a browser alert where turned on.</span>
              </li>
              <li className={ev.acknowledged ? 'done' : ''}>
                <strong>{ev.acknowledged ? 'Resolved' : 'Waiting'}</strong>
                <span>
                  {ev.acknowledged
                    ? 'Someone marked the incident resolved.'
                    : `Open for ${formatDuration(elapsedMs(ev.created_at))}. Clear the zone, then mark it resolved.`}
                </span>
              </li>
            </ol>
            <button type="button" className="btn-block" onClick={patrolAgain} disabled={busy}>
              Patrol {map?.name ?? 'this map'} again
            </button>
          </section>

          <section className="card">
            <div className="card-head">
              <h2 className="card-title">
                Run {ev.run_id}
                {map ? `, ${map.name}` : ''}
              </h2>
              <span className="muted small">
                {runClear} clear, {runBlocked} blocked
              </span>
            </div>
            {run && !TERMINAL_STATES.has(run.state) && <p className="muted small">This run is still going.</p>}
            <div className="cp-chips">
              {cps.map((c) => {
                const r = results.get(c.id);
                const tone = !r ? 'muted' : r.result === 'obstructed' ? 'blocked' : r.result === 'clear' ? 'clear' : 'warn';
                const a = areaByCp.get(c.id);
                return (
                  <a key={c.id} className={`cp-chip cp-chip-${tone}`} href={a ? paths.checkpoint(ev.map_id, a.id) : undefined}>
                    {tone === 'blocked' ? '× ' : tone === 'clear' ? '✓ ' : tone === 'warn' ? '! ' : ''}
                    {a?.name ?? `#${c.id}`}
                  </a>
                );
              })}
            </div>
            <p className="muted small">
              Photos are kept only for blocked points. <a href={paths.overview()}>Back to overview</a>
            </p>
          </section>
        </aside>
      </div>
    </div>
  );
}
