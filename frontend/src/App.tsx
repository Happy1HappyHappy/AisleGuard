import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import * as api from './lib/api';
import type { AlertEvent, MapMeta } from './lib/api';
import { HEALTH_POLL_MS, TERMINAL_STATES } from './lib/constants';
import { readStored, writeStored } from './lib/storage';
import { navigate, paths, sectionOf, useRoute, type Section } from './lib/router';
import { BusContext, MessageBus, useAisleSocket } from './lib/ws';
import { BellIcon, IncidentIcon, LogoIcon, MapIcon, OverviewIcon, PatrolIcon } from './components/Icons';
import { MapDefs } from './components/BuildingMap';
import { Banner } from './components/ui';
import { OverviewPage } from './pages/OverviewPage';
import { MapPage } from './pages/MapPage';
import { CheckpointPage } from './pages/CheckpointPage';
import { PatrolPage } from './pages/PatrolPage';
import { IncidentsPage } from './pages/IncidentsPage';
import { IncidentPage } from './pages/IncidentPage';

type NotifState = NotificationPermission | 'unsupported';

export interface Bridge {
  connected: boolean;
  url?: string | null;
}

const NAV: { id: Section; label: string; href: string; icon: ReactNode }[] = [
  { id: 'overview', label: 'Overview', href: paths.overview(), icon: <OverviewIcon /> },
  { id: 'maps', label: 'Maps and checkpoints', href: paths.maps(), icon: <MapIcon /> },
  { id: 'patrols', label: 'Patrols', href: paths.patrols(), icon: <PatrolIcon /> },
  { id: 'incidents', label: 'Incidents', href: paths.incidents(), icon: <IncidentIcon /> },
];

function storedMapId(): number | null {
  const v = readStored('aisle-guard.map');
  const n = v ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
}

function StatusLine({ ok, label, title }: { ok: boolean | null; label: string; title?: string }) {
  const text = ok === null ? 'Checking' : ok ? 'Connected' : 'Not connected';
  return (
    <li className={`sys-line ${ok === null ? 'unknown' : ok ? 'ok' : 'bad'}`} title={title}>
      <span className="sys-dot" aria-hidden="true" />
      <span className="sys-label">{label}</span>
      <span className="sys-value">{text}</span>
    </li>
  );
}

export default function App() {
  const bus = useMemo(() => new MessageBus(), []);
  const route = useRoute();
  const section = sectionOf(route);
  const [backendUp, setBackendUp] = useState<boolean | null>(null);
  const [bridge, setBridge] = useState<Bridge>({ connected: false });
  const [maps, setMaps] = useState<MapMeta[]>([]);
  const [mapsLoaded, setMapsLoaded] = useState(false);
  const [preferredMapId, setPreferredMapId] = useState<number | null>(storedMapId);
  const [openIncidents, setOpenIncidents] = useState(0);
  const [notif, setNotif] = useState<NotifState>(() =>
    typeof Notification === 'undefined' ? 'unsupported' : Notification.permission,
  );

  // The map a page shows: the one in the URL, else the last one used, else the first.
  const routeMapId = route.page === 'maps' || route.page === 'patrols' || route.page === 'checkpoint' ? route.mapId : null;
  const mapId =
    routeMapId ?? (preferredMapId !== null && maps.some((m) => m.id === preferredMapId) ? preferredMapId : maps[0]?.id ?? null);
  const map = maps.find((m) => m.id === mapId) ?? null;

  useEffect(() => {
    if (routeMapId !== null && routeMapId !== preferredMapId) {
      setPreferredMapId(routeMapId);
      writeStored('aisle-guard.map', String(routeMapId));
    }
  }, [routeMapId, preferredMapId]);

  const refreshIncidents = useCallback(async () => {
    try {
      setOpenIncidents((await api.listEvents({ unacked: true })).length);
    } catch {
      /* the backend banner covers this */
    }
  }, []);

  const notify = (ev: AlertEvent) => {
    if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
    try {
      const where = ev.location ? ` at (${ev.location.x.toFixed(2)}, ${ev.location.y.toFixed(2)})` : '';
      new Notification('Aisle Guard: zone blocked', { body: `${ev.area_name}${where}`, tag: `aisle-guard-${ev.id}` });
    } catch {
      /* some browsers only allow notifications from a service worker */
    }
  };

  const loadMapsRef = useRef<() => Promise<void>>(async () => {});
  const { connected: wsConnected } = useAisleSocket((m) => {
    if (m.type === 'bridge') setBridge((b) => ({ ...b, connected: m.data.connected }));
    // Someone may have moved the dock from another tab: refresh maps when a run starts or ends.
    if (m.type === 'run' && (m.data.state === 'pending' || TERMINAL_STATES.has(m.data.state))) void loadMapsRef.current();
    if (m.type === 'alert') {
      void refreshIncidents();
      notify(m.data);
    }
    bus.emit(m);
  });

  const checkHealth = useCallback(async () => {
    try {
      const h = await api.health();
      setBackendUp(true);
      setBridge({ connected: !!h.rosbridge?.connected, url: h.rosbridge?.url ?? null });
    } catch {
      setBackendUp(false);
      setBridge((b) => ({ ...b, connected: false }));
    }
  }, []);

  useEffect(() => {
    void checkHealth();
    const t = setInterval(() => void checkHealth(), HEALTH_POLL_MS);
    return () => clearInterval(t);
  }, [checkHealth]);

  useEffect(() => {
    if (wsConnected) void checkHealth();
  }, [wsConnected, checkHealth]);

  const loadMaps = useCallback(async () => {
    try {
      setMaps(await api.listMaps());
      setMapsLoaded(true);
    } catch {
      /* the backend banner covers this */
    }
  }, []);
  loadMapsRef.current = loadMaps;

  useEffect(() => {
    if (backendUp) {
      void loadMaps();
      void refreshIncidents();
    }
  }, [backendUp, loadMaps, refreshIncidents]);

  // A link to a map this page hasn't seen (made in another tab, say): fetch the list once more.
  const refetchedFor = useRef<number | null>(null);
  useEffect(() => {
    if (!mapsLoaded || routeMapId === null || maps.some((m) => m.id === routeMapId)) return;
    if (refetchedFor.current === routeMapId) return;
    refetchedFor.current = routeMapId;
    void loadMaps();
  }, [mapsLoaded, routeMapId, maps, loadMaps]);

  const onMapUploaded = (m: MapMeta) => {
    setMaps((ms) => [...ms.filter((x) => x.id !== m.id), m]);
    navigate(paths.maps(m.id));
  };
  const onMapUpdated = (m: MapMeta) => setMaps((ms) => ms.map((x) => (x.id === m.id ? m : x)));
  const onMapDeleted = (id: number) => {
    const rest = maps.filter((x) => x.id !== id);
    setMaps(rest);
    navigate(paths.maps(rest[0]?.id ?? null));
    void refreshIncidents();
  };

  const askNotify = async () => {
    if (typeof Notification === 'undefined') return;
    try {
      setNotif(await Notification.requestPermission());
    } catch {
      setNotif(Notification.permission);
    }
  };

  let page: ReactNode;
  switch (route.page) {
    case 'overview':
      page = <OverviewPage maps={maps} bridge={bridge} />;
      break;
    case 'maps':
      page = (
        <MapPage
          key={mapId ?? 'none'}
          map={map}
          maps={maps}
          mapsLoaded={mapsLoaded}
          initialAreaId={route.areaId}
          onMapUploaded={onMapUploaded}
          onMapUpdated={onMapUpdated}
          onMapDeleted={onMapDeleted}
        />
      );
      break;
    case 'checkpoint':
      page = <CheckpointPage key={`${route.mapId}-${route.areaId}`} map={map} mapsLoaded={mapsLoaded} areaId={route.areaId} />;
      break;
    case 'patrols':
      page = <PatrolPage key={mapId ?? 'none'} map={map} maps={maps} bridgeConnected={bridge.connected} />;
      break;
    case 'incidents':
      page = <IncidentsPage maps={maps} />;
      break;
    case 'incident':
      page = <IncidentPage key={route.id} id={route.id} maps={maps} onChanged={() => void refreshIncidents()} />;
      break;
  }

  return (
    <BusContext.Provider value={bus}>
      <MapDefs />
      <div className="app">
        <nav className="sidebar" aria-label="Main menu">
          <a className="brand" href={paths.overview()}>
            <span className="brand-mark">
              <LogoIcon />
            </span>
            <span className="brand-text">
              <strong>Aisle Guard</strong>
              <span>Safety patrol system</span>
            </span>
          </a>
          <div className="nav-items">
            {NAV.map((n) => (
              <a
                key={n.id}
                href={n.id === 'maps' ? paths.maps(mapId) : n.id === 'patrols' ? paths.patrols(mapId) : n.href}
                className={section === n.id ? 'nav-item active' : 'nav-item'}
                aria-current={section === n.id ? 'page' : undefined}
              >
                {n.icon}
                <span>{n.label}</span>
                {n.id === 'incidents' && openIncidents > 0 && (
                  <span className="nav-count" aria-label={`${openIncidents} open`}>
                    {openIncidents}
                  </span>
                )}
              </a>
            ))}
          </div>
          <div className="sys-box">
            <span className="sys-title">System</span>
            <ul>
              <StatusLine ok={backendUp} label="Backend" />
              <StatusLine ok={backendUp === null ? null : bridge.connected} label="Robot link" title={bridge.url ?? undefined} />
              <StatusLine ok={wsConnected} label="Live updates" />
            </ul>
            {notif === 'default' && (
              <button type="button" className="sys-btn" onClick={() => void askNotify()}>
                <BellIcon />
                Turn on browser alerts
              </button>
            )}
          </div>
        </nav>

        <main className="main">
          {backendUp === false && (
            <Banner>
              Can't reach the backend server. Check that the backend is running at {api.API_TARGET_LABEL}.
            </Banner>
          )}
          {page}
        </main>
      </div>
    </BusContext.Provider>
  );
}
