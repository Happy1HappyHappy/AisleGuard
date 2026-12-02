import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import * as api from '../lib/api';
import type { AlertEvent, CheckpointResult, MapMeta, SafeArea } from '../lib/api';
import { RESULT_LABEL } from '../lib/constants';
import { fmt, formatClock, formatDay, plural } from '../lib/storage';
import { navigate, paths } from '../lib/router';
import { BuildingMap } from '../components/BuildingMap';
import { DiagnosticsView } from '../components/DiagnosticsView';
import { BangGlyph, CheckGlyph, CrossGlyph } from '../components/Icons';
import { Banner, Empty, PageHeader, Photo } from '../components/ui';
import { poseText, zoneSize } from './MapPage';

interface Props {
  map: MapMeta | null;
  mapsLoaded: boolean;
  areaId: number;
}

export function CheckpointPage({ map, mapsLoaded, areaId }: Props) {
  const [area, setArea] = useState<SafeArea | null>(null);
  const [missing, setMissing] = useState(false);
  const [results, setResults] = useState<CheckpointResult[]>([]);
  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [name, setName] = useState('');
  const [margin, setMargin] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const mapId = map?.id ?? null;

  const load = useCallback(async () => {
    if (mapId === null) return;
    try {
      const areas = await api.listAreas(mapId);
      const a = areas.find((x) => x.id === areaId) ?? null;
      setArea(a);
      setMissing(!a);
      if (!a) return;
      setName(a.name);
      setMargin(String(a.margin));
      const cpId = a.checkpoint?.id;
      const [runs, evs] = await Promise.all([api.listRuns(mapId), api.listEvents({ mapId })]);
      setEvents(evs.filter((e) => e.area_id === a.id));
      const recent = runs.filter((r) => r.mode === 'patrol').sort((x, y) => y.id - x.id).slice(0, 6);
      const details = await Promise.all(recent.map((r) => api.getRun(r.id)));
      setResults(
        details
          .flatMap((r) => r.results ?? [])
          .filter((r) => r.checkpoint_id === cpId)
          .sort((x, y) => y.id - x.id)
          .slice(0, 5),
      );
    } catch (e) {
      setError(api.errorMessage(e));
    }
  }, [mapId, areaId]);

  useEffect(() => {
    void load();
  }, [load]);

  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await fn();
    } catch (e) {
      setError(api.errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  if (!map) {
    return (
      <div className="page">
        <div className="card">
          <Empty>{mapsLoaded ? 'This map no longer exists.' : 'Loading…'}</Empty>
        </div>
      </div>
    );
  }

  const back = paths.maps(map.id, areaId);
  if (missing || !area) {
    return (
      <div className="page">
        <PageHeader crumbs={[{ label: 'Maps and checkpoints', href: paths.maps() }, { label: map.name, href: paths.maps(map.id) }]} title="Checkpoint" />
        <div className="card">
          <Empty>{missing ? 'This zone was deleted.' : 'Loading…'}</Empty>
        </div>
      </div>
    );
  }

  const cp = area.checkpoint;
  const marginNum = parseFloat(margin);
  const dirty = name.trim() !== area.name || marginNum !== area.margin;

  const save = (e?: FormEvent) => {
    e?.preventDefault();
    if (!Number.isFinite(marginNum) || marginNum < 0) {
      setError('The margin must be a number of meters, 0 or more.');
      return;
    }
    const patch: { name?: string; margin?: number } = {};
    if (name.trim() && name.trim() !== area.name) patch.name = name.trim();
    if (marginNum !== area.margin) patch.margin = marginNum;
    if (!Object.keys(patch).length) return;
    void act(async () => {
      setArea(await api.updateArea(area.id, patch));
      setSaved(true);
    });
  };

  const autoPose = () =>
    act(async () => {
      if (!cp) return;
      const updated = await api.autoCheckpoint(cp.id);
      setArea((a) => (a ? { ...a, checkpoint: updated } : a));
    });

  const remove = () => {
    if (!window.confirm(`Delete the zone "${area.name}"? Its checkpoint is deleted too.`)) return;
    void act(async () => {
      await api.deleteArea(area.id);
      navigate(paths.maps(map.id));
    });
  };

  const eventFor = (r: CheckpointResult) => events.find((e) => e.run_id === r.run_id && e.checkpoint_id === r.checkpoint_id);

  return (
    <div className="page">
      <PageHeader
        crumbs={[
          { label: 'Maps and checkpoints', href: paths.maps() },
          { label: map.name, href: paths.maps(map.id) },
          { label: area.name },
        ]}
        title={area.name}
        subtitle="Set the area the robot must confirm is clear, and where it looks from."
        actions={
          <>
            <a className="btn" href={back}>
              {dirty ? 'Cancel' : 'Back to map'}
            </a>
            <button type="button" className="primary" onClick={() => save()} disabled={busy || !dirty}>
              Save settings
            </button>
          </>
        }
      />
      {error && <Banner onClose={() => setError(null)}>{error}</Banner>}
      {saved && (
        <Banner kind="info" onClose={() => setSaved(false)}>
          Settings saved.
        </Banner>
      )}

      <div className="split split-main">
        <form className="grow col-stack" onSubmit={save}>
          <section className="card">
            <h2 className="card-title">Details</h2>
            <label className="field">
              <span>Name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} />
            </label>
            <div className="info-box">
              <span className="muted">Viewing pose</span>
              <span>{poseText(cp?.pose)}</span>
              <a className="text-link" href={back}>
                Adjust on map
              </a>
            </div>
          </section>

          <section className="card">
            <h2 className="card-title">Area that must stay clear</h2>
            <p className="muted small">Anything left inside this area could block someone escaping.</p>
            <div className="field-row">
              <div className="field">
                <span>Size</span>
                <div className="input-static">
                  {zoneSize(area.polygon)}
                  <span>{plural(area.polygon.length, 'corner')}</span>
                </div>
              </div>
              <label className="field">
                <span>Margin</span>
                <span className="input-unit">
                  <input value={margin} onChange={(e) => setMargin(e.target.value)} inputMode="decimal" />
                  <span>meters</span>
                </span>
              </label>
            </div>
            <p className="muted small">
              The robot shrinks the zone by the margin before checking, so small localization errors don't count the wall as an
              obstacle. To change the shape, delete the zone and draw it again on the map.
            </p>
          </section>

          <section className="card">
            <h2 className="card-title">Viewing pose</h2>
            <p className="muted small">
              The robot stops here, scans the zone with LiDAR and the depth camera, and takes a photo. A good pose sees all of the zone
              from a safe distance.
            </p>
            {cp ? <DiagnosticsView diag={cp.diagnostics} /> : <p className="muted">No checkpoint for this zone.</p>}
            {cp && (
              <div className="row wrap">
                <button type="button" onClick={autoPose} disabled={busy}>
                  Find best pose automatically
                </button>
                <a className="btn" href={back}>
                  Place it by hand
                </a>
              </div>
            )}
          </section>

          <div className="row">
            <button type="button" className="danger" onClick={remove} disabled={busy}>
              Delete this zone
            </button>
          </div>
        </form>

        <aside className="side side-wide">
          <section className="card">
            <h2 className="card-title">How the robot checks this point</h2>
            <div className="navy-frame">
              <BuildingMap
                map={map}
                areas={[area]}
                checkpoints={cp ? [cp] : []}
                status={cp ? new Map([[cp.id, 'target']]) : undefined}
                highlightAreaId={area.id}
                showFov
                focusAreaIds={[area.id]}
                aspect={4 / 3}
                ariaLabel={`Top view of ${area.name}: the zone and the viewing pose with the camera's field of view`}
              />
            </div>
            <ul className="key-row">
              <li>
                <span className="key key-zone" />
                Clear zone
              </li>
              <li>
                <span className="key key-fov" />
                Camera view
              </li>
              <li>
                <span className="key key-pose" />
                Viewing pose
              </li>
            </ul>
          </section>

          <section className="card">
            <h2 className="card-title">Reference photo</h2>
            <p className="muted small">Taken on a setup run while the zone was clear. Every alert shows the new photo next to this one.</p>
            <Photo url={cp?.reference_photo_url ? api.apiUrl(cp.reference_photo_url) : null} label={`Reference photo of ${area.name}`} />
            <a className="btn btn-block" href={paths.patrols(map.id)}>
              {cp?.reference_photo_url ? 'Retake with a setup run' : 'Take it with a setup run'}
            </a>
          </section>

          <section className="card">
            <h2 className="card-title">Recent results</h2>
            {results.length === 0 ? (
              <p className="muted small">No patrol has checked this point yet.</p>
            ) : (
              <ul className="result-feed">
                {results.map((r) => {
                  const ev = r.result === 'obstructed' ? eventFor(r) : undefined;
                  const tone = r.result === 'clear' ? 'clear' : r.result === 'obstructed' ? 'blocked' : 'warn';
                  return (
                    <li key={r.id} className={`feed-${tone}`}>
                      <span className={`round round-${tone === 'clear' ? 'clear-soft' : tone}`}>
                        {tone === 'clear' ? <CheckGlyph size={10} /> : tone === 'blocked' ? <CrossGlyph size={10} /> : <BangGlyph size={10} />}
                      </span>
                      <span className="feed-text">
                        {RESULT_LABEL[r.result] ?? r.result} on {formatDay(r.created_at)} at {formatClock(r.created_at)}
                        {r.detail?.lidar_points ? <span className="muted"> · {r.detail.lidar_points} LiDAR points</span> : null}
                        {r.detail?.observe_s !== undefined ? <span className="muted"> · {fmt(r.detail.observe_s, 1)} s</span> : null}
                      </span>
                      {ev && (
                        <a href={paths.incident(ev.id)} className="text-link">
                          View
                        </a>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}
