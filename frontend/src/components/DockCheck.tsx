import type { DockCheck, MapMeta, Pose2D, Run } from '../lib/api';
import { radToDeg } from '../lib/geometry';
import { fmt, formatTime, pct } from '../lib/storage';
import { BangGlyph, CrossGlyph } from './Icons';

const heading = (yaw: number) => ((radToDeg(yaw) % 360) + 360) % 360;
const poseLine = (p: Pose2D) => `x ${fmt(p.x)} m, y ${fmt(p.y)} m, facing ${fmt(heading(p.yaw), 0)}°`;

export function samePose(a: Pose2D | null | undefined, b: Pose2D | null | undefined, xy = 0.01, deg = 0.5): boolean {
  if (!a || !b) return false;
  const dyaw = Math.abs(((radToDeg(a.yaw - b.yaw) % 360) + 540) % 360 - 180);
  return Math.hypot(a.x - b.x, a.y - b.y) <= xy && dyaw <= deg;
}

/** What the dashboard should say about the newest dock check of a map, if anything. */
export function dockCheckState(map: MapMeta, run: Run | null, dismissedRunId: number | null): 'confirmed' | 'suggest' | 'failed' | null {
  const check = run?.dock_check;
  if (!run || !check) return null;
  // Once someone moved the dock, the check was about an old pose.
  if (!samePose(check.marked, map.dock_pose)) {
    return check.status === 'corrected' && samePose(check.measured, map.dock_pose, 0.02, 1) ? 'confirmed' : null;
  }
  if (check.status === 'ok') return 'confirmed';
  if (check.status === 'failed') return 'failed';
  return dismissedRunId === run.id ? null : 'suggest';
}

export function DockCheckCard({
  run,
  state,
  busy,
  onUseMeasured,
  onKeep,
  onRemark,
}: {
  run: Run;
  state: 'suggest' | 'failed';
  busy: boolean;
  onUseMeasured(pose: Pose2D): void;
  onKeep(): void;
  onRemark(): void;
}) {
  const c = run.dock_check as DockCheck;
  if (state === 'failed') {
    return (
      <section className="card dock-card dock-bad" role="alert">
        <div className="alert-head">
          <span className="round round-blocked">
            <CrossGlyph size={12} />
          </span>
          <strong>The robot did not leave the dock</strong>
        </div>
        <p>
          Before patrol run {run.id} ({formatTime(run.started_at)}), its LiDAR scan did not fit the map anywhere near the marked dock
          (best fit {pct(c.match)}). The dock is probably marked too far from where it really is, or the map is out of date.
        </p>
        <p className="small">Mark the dock again (a floor plan layer helps), then start the patrol again.</p>
        <button type="button" className="primary" onClick={onRemark} disabled={busy}>
          Mark the dock again
        </button>
      </section>
    );
  }
  const measured = c.measured as Pose2D;
  return (
    <section className="card dock-card dock-warn">
      <div className="alert-head">
        <span className="round round-warn">
          <BangGlyph size={12} />
        </span>
        <strong>
          The dock is marked {fmt(c.offset_m, 2)} m and {fmt(c.offset_deg, 1)}° off
        </strong>
      </div>
      <p>
        Before patrol run {run.id} ({formatTime(run.started_at)}), the robot matched its LiDAR scan against the map from the dock. It
        patrolled from the pose it measured, shown dashed on the map.
      </p>
      <dl className="kv">
        <dt>Marked</dt>
        <dd>{poseLine(c.marked)}</dd>
        <dt>Measured</dt>
        <dd>{poseLine(measured)}</dd>
        <dt>LiDAR fit</dt>
        <dd>
          {pct(c.match_at_marked)} at the marked pose, {pct(c.match)} at the measured one
        </dd>
      </dl>
      <div className="row wrap">
        <button type="button" className="primary" onClick={() => onUseMeasured(measured)} disabled={busy}>
          Use the measured pose
        </button>
        <button type="button" onClick={onKeep} disabled={busy}>
          Keep the marked pose
        </button>
      </div>
    </section>
  );
}

/** One line for run details and the robot card. */
export function dockCheckLine(c: DockCheck | null | undefined): string | null {
  if (!c) return null;
  if (c.status === 'ok') return `Dock pose confirmed by LiDAR (off by ${fmt(c.offset_m, 2)} m, fit ${pct(c.match)}).`;
  if (c.status === 'corrected')
    return `Dock marked ${fmt(c.offset_m, 2)} m / ${fmt(c.offset_deg, 1)}° off; the robot used the measured pose (fit ${pct(c.match)}).`;
  return `Stayed on the dock: the LiDAR did not fit the map near the marked dock (best ${pct(c.match)}).`;
}
