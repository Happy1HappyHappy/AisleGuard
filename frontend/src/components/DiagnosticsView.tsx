import type { PoseDiagnostics } from '../lib/api';
import { fmt, pct } from '../lib/storage';

export function DiagnosticsView({ diag, live }: { diag: PoseDiagnostics | null; live?: boolean }) {
  if (!diag) return <p className="muted">還沒有檢查結果。</p>;
  return (
    <div className={`diag ${diag.ok ? 'diag-ok' : 'diag-bad'}`}>
      <div className="diag-head">
        <span className={`badge ${diag.ok ? 'badge-ok' : 'badge-bad'}`}>{diag.ok ? '可用' : '有問題'}</span>
        {live && <span className="badge badge-muted">即時</span>}
        {diag.score !== null && diag.score !== undefined && <span className="muted">分數 {fmt(diag.score, 2)}</span>}
      </div>
      <dl className="kv">
        <dt>可見比例</dt>
        <dd>{pct(diag.visible_fraction)}</dd>
        <dt>距離</dt>
        <dd>
          {fmt(diag.near_dist, 2)} – {fmt(diag.far_dist, 2)} m
        </dd>
        <dt>離障礙物</dt>
        <dd>{fmt(diag.clearance, 2, ' m')}</dd>
        <dt>佔用視角</dt>
        <dd>{fmt(diag.fov_used_deg, 0, '°')}</dd>
        <dt>到得了</dt>
        <dd>{diag.reachable === null || diag.reachable === undefined ? '—' : diag.reachable ? '是' : '否'}</dd>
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
