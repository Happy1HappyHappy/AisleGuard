import { useCallback, useEffect, useMemo, useState } from 'react';
import * as api from '../lib/api';
import type { AlertEvent, MapMeta, SafeArea } from '../lib/api';
import { mapToImage } from '../lib/coords';
import { DETECTED_BY_LABEL } from '../lib/constants';
import { fmt, formatTime } from '../lib/storage';
import { useWsMessages } from '../lib/ws';

export function AlertsPage({ map }: { map: MapMeta | null }) {
  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [areas, setAreas] = useState<SafeArea[]>([]);
  const [onlyUnacked, setOnlyUnacked] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const mapId = map?.id;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [ev, ar] = await Promise.all([
        api.listEvents({ mapId }),
        mapId !== undefined ? api.listAreas(mapId) : Promise.resolve([] as SafeArea[]),
      ]);
      setEvents(ev);
      setAreas(ar);
      setError(null);
    } catch (e) {
      setError(api.errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [mapId]);

  useEffect(() => {
    void load();
  }, [load]);

  useWsMessages((m) => {
    if (m.type !== 'alert') return;
    if (mapId !== undefined && m.data.map_id !== mapId) return;
    setEvents((es) => [m.data, ...es.filter((e) => e.id !== m.data.id)]);
  });

  const sorted = useMemo(
    () =>
      events
        .filter((e) => !onlyUnacked || !e.acknowledged)
        .sort(
          (a, b) =>
            Number(a.acknowledged) - Number(b.acknowledged) || b.created_at.localeCompare(a.created_at) || b.id - a.id,
        ),
    [events, onlyUnacked],
  );
  const unacked = events.filter((e) => !e.acknowledged).length;

  const ack = async (id: number) => {
    try {
      const updated = await api.ackEvent(id);
      setEvents((es) => es.map((e) => (e.id === id ? updated : e)));
    } catch (e) {
      setError(api.errorMessage(e));
    }
  };

  return (
    <div className="alerts-page">
      <div className="card-head page-head">
        <h2>
          警報{map ? ` · ${map.name}` : ''} <span className="muted small">（{unacked} 筆未處理）</span>
        </h2>
        <div className="row">
          <label className="inline">
            <input type="checkbox" checked={onlyUnacked} onChange={(e) => setOnlyUnacked(e.target.checked)} />
            只看未處理
          </label>
          <button type="button" className="small" onClick={() => void load()} disabled={loading}>
            重新整理
          </button>
        </div>
      </div>
      {error && (
        <div className="banner banner-error" role="alert">
          <span>{error}</span>
          <button type="button" className="link" onClick={() => setError(null)} aria-label="關閉">
            ×
          </button>
        </div>
      )}
      {sorted.length === 0 ? (
        <section className="card">
          <p className="muted">{loading ? '載入中…' : '沒有警報。'}</p>
        </section>
      ) : (
        <div className="event-list">
          {sorted.map((ev) => (
            <EventCard
              key={ev.id}
              ev={ev}
              map={map && map.id === ev.map_id ? map : null}
              area={areas.find((a) => a.id === ev.area_id) ?? null}
              onAck={() => void ack(ev.id)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function Photo({ url, label }: { url: string | null; label: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [url]);
  return (
    <figure className="photo">
      {url && !failed ? (
        <a href={url} target="_blank" rel="noreferrer">
          <img src={url} alt={label} onError={() => setFailed(true)} />
        </a>
      ) : (
        <div className="photo-missing">沒有照片</div>
      )}
      <figcaption>{label}</figcaption>
    </figure>
  );
}

function EventCard({
  ev,
  map,
  area,
  onAck,
}: {
  ev: AlertEvent;
  map: MapMeta | null;
  area: SafeArea | null;
  onAck(): void;
}) {
  return (
    <article className={`card event${ev.acknowledged ? ' acked' : ' fresh'}`}>
      <header className="card-head">
        <div className="row wrap">
          <h3>{ev.area_name}</h3>
          {ev.detected_by && <span className="badge badge-bad">{DETECTED_BY_LABEL[ev.detected_by] ?? ev.detected_by}</span>}
          {ev.acknowledged && <span className="badge badge-muted">已處理</span>}
        </div>
        <time className="muted small">{formatTime(ev.created_at)}</time>
      </header>
      <div className="photos">
        <Photo url={api.apiUrl(ev.photo_url)} label="這次拍到的" />
        <Photo url={api.apiUrl(ev.reference_photo_url)} label="參考照片（淨空時）" />
      </div>
      <div className="event-info">
        <dl className="kv">
          <dt>位置</dt>
          <dd className="mono">{ev.location ? `(${fmt(ev.location.x)}, ${fmt(ev.location.y)}) m` : '—'}</dd>
          <dt>巡邏</dt>
          <dd>#{ev.run_id}</dd>
          <dt>LiDAR 點數</dt>
          <dd>{ev.lidar_points ?? '—'}</dd>
          <dt>深度 voxel</dt>
          <dd>{ev.depth_voxels ?? '—'}</dd>
          <dt>持續</dt>
          <dd>{fmt(ev.duration_s, 1, ' s')}</dd>
        </dl>
        {map && ev.location && <MiniMap map={map} area={area} location={ev.location} />}
      </div>
      {!ev.acknowledged && (
        <footer className="row">
          <button type="button" className="primary small" onClick={onAck}>
            標記為已處理
          </button>
        </footer>
      )}
    </article>
  );
}

/** 5 m × 5 m crop of the map around the event location. */
function MiniMap({ map, area, location }: { map: MapMeta; area: SafeArea | null; location: { x: number; y: number } }) {
  const [cu, cv] = mapToImage(map, location.x, location.y);
  const half = 2.5 / map.resolution;
  const pts = area
    ? area.polygon
        .map(([x, y]) => {
          const [u, v] = mapToImage(map, x, y);
          return `${u},${v}`;
        })
        .join(' ')
    : '';
  return (
    <svg
      className="minimap"
      viewBox={`${cu - half} ${cv - half} ${2 * half} ${2 * half}`}
      preserveAspectRatio="xMidYMid slice"
      role="img"
      aria-label="阻擋位置"
    >
      <rect x={cu - half} y={cv - half} width={2 * half} height={2 * half} className="map-backdrop" />
      <image
        href={api.apiUrl(map.image_url) ?? undefined}
        x={0}
        y={0}
        width={map.width}
        height={map.height}
        preserveAspectRatio="none"
        style={{ imageRendering: 'pixelated' }}
      />
      {area && (
        <g className="area selected">
          <polygon points={pts} vectorEffect="non-scaling-stroke" />
        </g>
      )}
      <circle className="event-dot" cx={cu} cy={cv} r={half * 0.06} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
