import type { PoseDiagnostics } from '../lib/api';
import { fmt, pct } from '../lib/storage';

export function DiagnosticsView({ diag, live }: { diag: PoseDiagnostics | null; live?: boolean }) {
  if (!diag) return <p className="muted">No check result yet.</p>;
  return (
    <div className={`diag ${diag.ok ? 'diag-ok' : 'diag-bad'}`}>
      <div className="diag-head">
        <span className={`tag ${diag.ok ? 'tag-clear' : 'tag-blocked'}`}>{diag.ok ? 'Good viewing pose' : 'Needs attention'}</span>
        {live && <span className="tag tag-muted">Live</span>}
        {diag.score !== null && diag.score !== undefined && <span className="muted small">Score {fmt(diag.score, 2)}</span>}
      </div>
      <dl className="kv">
        <dt>Zone in view</dt>
        <dd>{pct(diag.visible_fraction)}</dd>
        <dt>Distance to zone</dt>
        <dd>
          {fmt(diag.near_dist, 2)} to {fmt(diag.far_dist, 2)} m
        </dd>
        <dt>Room to obstacles</dt>
        <dd>{fmt(diag.clearance, 2, ' m')}</dd>
        <dt>Camera angle used</dt>
        <dd>{fmt(diag.fov_used_deg, 0, '°')}</dd>
        <dt>Reachable</dt>
        <dd>{diag.reachable === null || diag.reachable === undefined ? '—' : diag.reachable ? 'Yes' : 'No'}</dd>
      </dl>
      {diag.reasons.length > 0 && (
        <ul className="reasons">
          {diag.reasons.map((r, i) => (
            <li key={i}>{r}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
