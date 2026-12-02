import { useCallback, useEffect, useMemo, useState } from 'react';
import * as api from '../lib/api';
import type { AlertEvent, MapMeta } from '../lib/api';
import { DETECTED_BY_LABEL } from '../lib/constants';
import { elapsedMs, fmt, formatDay, formatDuration, formatTime, plural } from '../lib/storage';
import { navigate, paths } from '../lib/router';
import { useWsMessages } from '../lib/ws';
import { DownloadIcon } from '../components/Icons';
import { Banner, Chips, Empty, PageHeader, Tag } from '../components/ui';

type StatusFilter = 'all' | 'open' | 'resolved';
type Period = '1' | '7' | '30' | 'all';

const PERIOD_LABEL: Record<Period, string> = { '1': 'Last 24 hours', '7': 'Last 7 days', '30': 'Last 30 days', all: 'All time' };

export function foundText(e: AlertEvent): string {
  const by = e.detected_by ? DETECTED_BY_LABEL[e.detected_by] ?? e.detected_by : 'the robot';
  const bits = [
    e.lidar_points ? plural(e.lidar_points, 'LiDAR point') : null,
    e.depth_voxels ? plural(e.depth_voxels, 'depth voxel') : null,
  ].filter(Boolean);
  const where = e.location ? ` at (${fmt(e.location.x)}, ${fmt(e.location.y)})` : '';
  return `Found by ${by}${bits.length ? `, ${bits.join(' and ')}` : ''}${where}`;
}

function csvCell(v: unknown): string {
  const s = v === null || v === undefined ? '' : String(v);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function IncidentsPage({ maps }: { maps: MapMeta[] }) {
  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<StatusFilter>('all');
  const [mapFilter, setMapFilter] = useState<string>('all');
  const [sensor, setSensor] = useState<string>('all');
  const [period, setPeriod] = useState<Period>('7');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setEvents(await api.listEvents());
      setError(null);
    } catch (e) {
      setError(api.errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useWsMessages((m) => {
    if (m.type === 'alert') setEvents((es) => [m.data, ...es.filter((e) => e.id !== m.data.id)]);
  });

  const mapName = (id: number) => maps.find((m) => m.id === id)?.name ?? `Map ${id}`;

  const inPeriod = useMemo(() => {
    if (period === 'all') return events;
    const since = Date.now() - Number(period) * 24 * 3600 * 1000;
    return events.filter((e) => new Date(e.created_at).getTime() >= since);
  }, [events, period]);

  const scoped = inPeriod.filter(
    (e) => (mapFilter === 'all' || String(e.map_id) === mapFilter) && (sensor === 'all' || e.detected_by === sensor),
  );
  const shown = scoped
    .filter((e) => status === 'all' || (status === 'open' ? !e.acknowledged : e.acknowledged))
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id - a.id);

  const openCount = inPeriod.filter((e) => !e.acknowledged).length;
  const resolvedCount = inPeriod.length - openCount;

  // The zone that was blocked most often in the period, if it happened more than once.
  const repeat = useMemo(() => {
    const byArea = new Map<number, AlertEvent[]>();
    for (const e of inPeriod) byArea.set(e.area_id, [...(byArea.get(e.area_id) ?? []), e]);
    const top = [...byArea.values()].sort((a, b) => b.length - a.length)[0];
    return top && top.length > 1 ? top.sort((a, b) => a.created_at.localeCompare(b.created_at)) : null;
  }, [inPeriod]);

  const exportCsv = () => {
    const head = ['id', 'status', 'map', 'zone', 'found_at', 'detected_by', 'lidar_points', 'depth_voxels', 'x', 'y', 'run'];
    const rows = shown.map((e) => [
      e.id,
      e.acknowledged ? 'resolved' : 'open',
      mapName(e.map_id),
      e.area_name,
      e.created_at,
      e.detected_by ?? '',
      e.lidar_points ?? '',
      e.depth_voxels ?? '',
      e.location?.x ?? '',
      e.location?.y ?? '',
      e.run_id,
    ]);
    const csv = [head, ...rows].map((r) => r.map(csvCell).join(',')).join('\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `aisle-guard-incidents-${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <div className="page">
      <PageHeader
        title="Incidents"
        subtitle="Everything the robot has flagged, newest first. Open ones stay highlighted until someone marks them resolved."
        actions={
          <button type="button" onClick={exportCsv} disabled={shown.length === 0}>
            <DownloadIcon />
            Export list
          </button>
        }
      />
      {error && <Banner onClose={() => setError(null)}>{error}</Banner>}

      <section className="split">
        <div className="card grow-2">
          <h2 className="card-title big">
            {PERIOD_LABEL[period]}: {plural(inPeriod.length, 'incident')}, {openCount} still open
          </h2>
          <p className="muted">
            {inPeriod.length === 0
              ? 'Nothing was flagged in this period.'
              : `${resolvedCount} ${resolvedCount === 1 ? 'was' : 'were'} marked resolved.`}
          </p>
        </div>
        <div className="card grow-1">
          {repeat ? (
            <>
              <h2 className="card-title">{repeat[0].area_name} keeps getting blocked</h2>
              <p className="muted">
                {plural(repeat.length, 'time')} in this period, on {repeat.map((e) => formatDay(e.created_at)).filter((d, i, a) => a.indexOf(d) === i).join(', ')}.
              </p>
              <a className="text-link" href={paths.checkpoint(repeat[0].map_id, repeat[0].area_id)}>
                Review this checkpoint
              </a>
            </>
          ) : (
            <>
              <h2 className="card-title">No repeat spots</h2>
              <p className="muted">No zone was blocked more than once in this period.</p>
            </>
          )}
        </div>
      </section>

      <section className="card flush">
        <div className="table-toolbar">
          <h2 className="card-title">All incidents</h2>
          <div className="filters">
            <label>
              <span>Map</span>
              <select value={mapFilter} onChange={(e) => setMapFilter(e.target.value)}>
                <option value="all">All maps</option>
                {maps.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>Found by</span>
              <select value={sensor} onChange={(e) => setSensor(e.target.value)}>
                <option value="all">Any sensor</option>
                <option value="lidar">LiDAR</option>
                <option value="depth">Depth camera</option>
                <option value="both">Both</option>
              </select>
            </label>
            <label>
              <span>Period</span>
              <select value={period} onChange={(e) => setPeriod(e.target.value as Period)}>
                {(Object.keys(PERIOD_LABEL) as Period[]).map((p) => (
                  <option key={p} value={p}>
                    {PERIOD_LABEL[p]}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </div>
        <div className="table-chips">
          <Chips<StatusFilter>
            label="Status"
            value={status}
            onChange={setStatus}
            options={[
              { id: 'all', label: 'All', count: scoped.length },
              { id: 'open', label: 'Open', count: scoped.filter((e) => !e.acknowledged).length },
              { id: 'resolved', label: 'Resolved', count: scoped.filter((e) => e.acknowledged).length },
            ]}
          />
        </div>
        {shown.length === 0 ? (
          <Empty>{loading ? 'Loading…' : 'No incidents match these filters.'}</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table incidents">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Checkpoint and what was found</th>
                  <th>Found</th>
                  <th>Outcome</th>
                  <th>Run</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((e) => (
                  <tr key={e.id} className={e.acknowledged ? '' : 'open'} onClick={() => navigate(paths.incident(e.id))}>
                    <td>{e.acknowledged ? <Tag tone="clear">Resolved</Tag> : <Tag tone="open">Open</Tag>}</td>
                    <td className="wrap-cell">
                      <a href={paths.incident(e.id)} className="strong-link" onClick={(ev) => ev.stopPropagation()}>
                        {e.area_name}
                      </a>{' '}
                      <span className="muted">{mapName(e.map_id)}</span>
                      <div className="muted small">{foundText(e)}</div>
                    </td>
                    <td>{formatTime(e.created_at)}</td>
                    <td className="muted">{e.acknowledged ? 'Marked resolved' : `Open for ${formatDuration(elapsedMs(e.created_at))}`}</td>
                    <td>#{e.run_id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
