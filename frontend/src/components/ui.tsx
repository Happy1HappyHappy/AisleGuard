import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import type { MapMeta } from '../lib/api';

export function PageHeader({
  title,
  subtitle,
  actions,
  crumbs,
  eyebrow,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  crumbs?: { label: string; href?: string }[];
  eyebrow?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div className="page-title">
        {crumbs && crumbs.length > 0 && (
          <nav className="crumbs" aria-label="Breadcrumb">
            {crumbs.map((c, i) => (
              <span key={i}>
                {i > 0 && <span className="crumb-sep">/</span>}
                {c.href ? <a href={c.href}>{c.label}</a> : <span>{c.label}</span>}
              </span>
            ))}
          </nav>
        )}
        {eyebrow}
        <h1>{title}</h1>
        {subtitle && <p className="subtitle">{subtitle}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}

export function Banner({
  kind = 'error',
  children,
  onClose,
}: {
  kind?: 'error' | 'info';
  children: ReactNode;
  onClose?(): void;
}) {
  return (
    <div className={`banner banner-${kind}`} role={kind === 'error' ? 'alert' : 'status'}>
      <span>{children}</span>
      {onClose && (
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Dismiss">
          ×
        </button>
      )}
    </div>
  );
}

/** Row of map ("building") buttons, as links so the URL follows the selection. */
export function MapTabs({
  maps,
  mapId,
  hrefFor,
  countFor,
}: {
  maps: MapMeta[];
  mapId: number | null;
  hrefFor(id: number): string;
  countFor?(id: number): string | null;
}) {
  if (maps.length === 0) return null;
  return (
    <nav className="map-tabs" aria-label="Maps">
      {maps.map((m) => {
        const extra = countFor?.(m.id);
        return (
          <a key={m.id} href={hrefFor(m.id)} className={m.id === mapId ? 'map-tab active' : 'map-tab'} aria-current={m.id === mapId ? 'page' : undefined}>
            <strong>{m.name}</strong>
            {extra && <span>{extra}</span>}
          </a>
        );
      })}
    </nav>
  );
}

export function Photo({ url, label, caption }: { url: string | null; label: string; caption?: ReactNode }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [url]);
  return (
    <figure className="photo">
      {url && !failed ? (
        <a href={url} target="_blank" rel="noreferrer" className="photo-frame">
          <img src={url} alt={label} onError={() => setFailed(true)} />
        </a>
      ) : (
        <div className="photo-frame photo-missing">No photo yet</div>
      )}
      {caption && <figcaption>{caption}</figcaption>}
    </figure>
  );
}

export type Tone = 'clear' | 'blocked' | 'warn' | 'muted' | 'dark' | 'open';

export function Tag({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`tag tag-${tone}`}>{children}</span>;
}

export function resultTone(result: string): Tone {
  if (result === 'clear' || result === 'captured') return 'clear';
  if (result === 'obstructed') return 'blocked';
  return 'warn';
}

export function Chips<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: { id: T; label: string; count?: number }[];
  onChange(v: T): void;
  label: string;
}) {
  return (
    <div className="chips" role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          className={o.id === value ? 'chip active' : 'chip'}
          aria-pressed={o.id === value}
          onClick={() => onChange(o.id)}
        >
          {o.label}
          {o.count !== undefined && <span className="chip-count">{o.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}
