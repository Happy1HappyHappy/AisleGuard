// localStorage can be unavailable (private windows, blocked site data); never let it throw.

export function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStored(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    /* ignore */
  }
}

// ---------------------------------------------------------------- formatting
// The backend sends naive local ISO timestamps ("2026-12-01T22:17:03"), which Date parses as local time.

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "Nov 30, 22:17" */
export function formatTime(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return iso ? iso : '—';
  return `${d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}, ${formatClockDate(d)}`;
}

/** "22:17" */
export function formatClock(iso: string | null | undefined): string {
  const d = parse(iso);
  return d ? formatClockDate(d) : '—';
}

function formatClockDate(d: Date): string {
  return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false });
}

/** "Nov 30, 2026" */
export function formatDay(iso: string | null | undefined): string {
  const d = parse(iso);
  return d ? d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }) : '—';
}

/** "Mon, Nov 30, 2026, 22:46" */
export function formatNow(d: Date): string {
  const day = d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' });
  return `${day}, ${formatClockDate(d)}`;
}

/** Milliseconds between two ISO timestamps (end defaults to now), or null. */
export function elapsedMs(startIso: string | null | undefined, endIso?: string | null): number | null {
  const a = parse(startIso);
  if (!a) return null;
  const b = endIso ? parse(endIso) : new Date();
  return b ? Math.max(0, b.getTime() - a.getTime()) : null;
}

/** "45 s", "12 min", "1 h 5 min" */
export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  return rest ? `${h} h ${rest} min` : `${h} h`;
}

export function fmt(n: number | null | undefined, digits = 2, unit = ''): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  return `${n.toFixed(digits)}${unit}`;
}

export function pct(n: number | null | undefined, digits = 0): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  return `${(n * 100).toFixed(digits)}%`;
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}
