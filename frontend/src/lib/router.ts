import { useEffect, useState } from 'react';

/**
 * Tiny hash router, so pages can link to each other and the back button works.
 *
 *   #/overview
 *   #/maps            #/maps/3            #/maps/3?area=5
 *   #/maps/3/areas/5  (checkpoint settings)
 *   #/patrols         #/patrols/3
 *   #/incidents       #/incidents/7
 */
export type Route =
  | { page: 'overview' }
  | { page: 'maps'; mapId: number | null; areaId: number | null }
  | { page: 'checkpoint'; mapId: number; areaId: number }
  | { page: 'patrols'; mapId: number | null }
  | { page: 'incidents' }
  | { page: 'incident'; id: number };

export type Section = 'overview' | 'maps' | 'patrols' | 'incidents';

const int = (s: string | undefined): number | null => {
  if (s === undefined || !/^\d+$/.test(s)) return null;
  return Number(s);
};

export function parseRoute(hash: string): Route {
  const [path, queryString = ''] = hash.replace(/^#/, '').split('?');
  const parts = path.split('/').filter(Boolean);
  const q = new URLSearchParams(queryString);
  switch (parts[0]) {
    case 'maps': {
      const mapId = int(parts[1]);
      const areaId = int(parts[3]);
      if (mapId !== null && parts[2] === 'areas' && areaId !== null) return { page: 'checkpoint', mapId, areaId };
      return { page: 'maps', mapId, areaId: int(q.get('area') ?? undefined) };
    }
    case 'patrols':
      return { page: 'patrols', mapId: int(parts[1]) };
    case 'incidents': {
      const id = int(parts[1]);
      return id !== null ? { page: 'incident', id } : { page: 'incidents' };
    }
    default:
      return { page: 'overview' };
  }
}

export function sectionOf(r: Route): Section {
  if (r.page === 'checkpoint' || r.page === 'maps') return 'maps';
  if (r.page === 'incident' || r.page === 'incidents') return 'incidents';
  return r.page;
}

export const paths = {
  overview: () => '#/overview',
  maps: (mapId?: number | null, areaId?: number | null) =>
    mapId === undefined || mapId === null ? '#/maps' : `#/maps/${mapId}${areaId ? `?area=${areaId}` : ''}`,
  checkpoint: (mapId: number, areaId: number) => `#/maps/${mapId}/areas/${areaId}`,
  patrols: (mapId?: number | null) => (mapId === undefined || mapId === null ? '#/patrols' : `#/patrols/${mapId}`),
  incidents: () => '#/incidents',
  incident: (id: number) => `#/incidents/${id}`,
};

export function navigate(hash: string): void {
  if (window.location.hash === hash) return;
  window.location.hash = hash;
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onChange = () => {
      setRoute(parseRoute(window.location.hash));
      window.scrollTo(0, 0);
    };
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);
  return route;
}
