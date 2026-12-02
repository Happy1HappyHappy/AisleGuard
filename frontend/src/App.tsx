import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from './lib/api';
import type { AlertEvent, MapMeta } from './lib/api';
import { HEALTH_POLL_MS } from './lib/constants';
import { readStored, writeStored } from './lib/storage';
import { BusContext, MessageBus, useAisleSocket } from './lib/ws';
import { MapPage } from './pages/MapPage';
import { PatrolPage } from './pages/PatrolPage';
import { AlertsPage } from './pages/AlertsPage';

type Tab = 'map' | 'patrol' | 'alerts';
const TABS: { id: Tab; label: string }[] = [
  { id: 'map', label: '地圖與標註' },
  { id: 'patrol', label: '巡邏' },
  { id: 'alerts', label: '警報' },
];

type NotifState = NotificationPermission | 'unsupported';

function initialTab(): Tab {
  const t = readStored('aisle-guard.tab');
  return t === 'patrol' || t === 'alerts' ? t : 'map';
}

function initialMapId(): number | null {
  const v = readStored('aisle-guard.map');
  const n = v ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
}

function StatusPill({ ok, label, title }: { ok: boolean | null; label: string; title?: string }) {
  const cls = ok === null ? 'pill-unknown' : ok ? 'pill-ok' : 'pill-bad';
  const text = ok === null ? '檢查中' : ok ? '已連線' : '未連線';
  return (
    <span className={`pill ${cls}`} title={title}>
      <span className="pill-dot" aria-hidden="true" />
      {label}：{text}
    </span>
  );
}

export default function App() {
  const bus = useMemo(() => new MessageBus(), []);
  const [tab, setTabState] = useState<Tab>(initialTab);
  const [backendUp, setBackendUp] = useState<boolean | null>(null);
  const [bridge, setBridge] = useState<{ connected: boolean; url?: string | null }>({ connected: false });
  const [maps, setMaps] = useState<MapMeta[]>([]);
  const [mapId, setMapIdState] = useState<number | null>(initialMapId);
  const [newAlerts, setNewAlerts] = useState(0);
  const [notif, setNotif] = useState<NotifState>(() =>
    typeof Notification === 'undefined' ? 'unsupported' : Notification.permission,
  );
  const tabRef = useRef(tab);
  tabRef.current = tab;

  const setTab = (t: Tab) => {
    setTabState(t);
    writeStored('aisle-guard.tab', t);
    if (t === 'alerts') setNewAlerts(0);
  };

  const setMapId = (id: number | null) => {
    setMapIdState(id);
    writeStored('aisle-guard.map', id === null ? null : String(id));
  };

  const notify = (ev: AlertEvent) => {
    if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
    try {
      const where = ev.location ? `（${ev.location.x.toFixed(2)}, ${ev.location.y.toFixed(2)}）` : '';
      new Notification('Aisle Guard：發現阻擋', { body: `${ev.area_name}${where}`, tag: `aisle-guard-${ev.id}` });
    } catch {
      /* some browsers only allow notifications from a service worker */
    }
  };

  const { connected: wsConnected } = useAisleSocket((m) => {
    if (m.type === 'bridge') setBridge((b) => ({ ...b, connected: m.data.connected }));
    if (m.type === 'alert') {
      if (tabRef.current !== 'alerts') setNewAlerts((n) => n + 1);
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
      const ms = await api.listMaps();
      setMaps(ms);
      setMapIdState((cur) => {
        const next = cur !== null && ms.some((m) => m.id === cur) ? cur : ms[0]?.id ?? null;
        writeStored('aisle-guard.map', next === null ? null : String(next));
        return next;
      });
    } catch {
      /* the "backend down" banner covers this */
    }
  }, []);

  useEffect(() => {
    if (backendUp) void loadMaps();
  }, [backendUp, loadMaps]);

  const map = maps.find((m) => m.id === mapId) ?? null;

  const onMapUploaded = (m: MapMeta) => {
    setMaps((ms) => [...ms.filter((x) => x.id !== m.id), m]);
    setMapId(m.id);
  };
  const onMapUpdated = (m: MapMeta) => setMaps((ms) => ms.map((x) => (x.id === m.id ? m : x)));
  const onMapDeleted = (id: number) => {
    const rest = maps.filter((x) => x.id !== id);
    setMaps(rest);
    setMapId(rest[0]?.id ?? null);
  };

  const askNotify = async () => {
    if (typeof Notification === 'undefined') return;
    try {
      setNotif(await Notification.requestPermission());
    } catch {
      setNotif(Notification.permission);
    }
  };

  return (
    <BusContext.Provider value={bus}>
      <header className="app-header">
        <div className="brand">
          <svg className="logo" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="7" />
            <path d="M16 6 L25 10 V16 C25 21 21 25 16 27 C11 25 7 21 7 16 V10 Z" />
          </svg>
          <h1>Aisle Guard</h1>
        </div>
        <label className="map-select">
          <span>地圖</span>
          <select
            value={mapId ?? ''}
            onChange={(e) => setMapId(e.target.value ? Number(e.target.value) : null)}
            disabled={maps.length === 0}
          >
            {maps.length === 0 && <option value="">（還沒有地圖）</option>}
            {maps.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
              </option>
            ))}
          </select>
        </label>
        <div className="pills">
          <StatusPill ok={backendUp} label="後端" />
          <StatusPill ok={backendUp === null ? null : bridge.connected} label="rosbridge" title={bridge.url ?? undefined} />
          <StatusPill ok={wsConnected} label="即時更新" />
          {notif === 'default' && (
            <button type="button" className="small" onClick={() => void askNotify()}>
              開啟瀏覽器通知
            </button>
          )}
        </div>
      </header>

      <nav className="tabs" role="tablist">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            className={tab === t.id ? 'tab active' : 'tab'}
            onClick={() => setTab(t.id)}
          >
            {t.label}
            {t.id === 'alerts' && newAlerts > 0 && <span className="count">{newAlerts}</span>}
          </button>
        ))}
      </nav>

      {backendUp === false && (
        <div className="banner banner-error app-banner" role="alert">
          連不到後端伺服器。請確認 backend 正在執行：{api.API_TARGET_LABEL}
        </div>
      )}

      <main className={`main main-${tab}`}>
        {tab === 'map' && (
          <MapPage
            map={map}
            hasMaps={maps.length > 0}
            onMapUploaded={onMapUploaded}
            onMapUpdated={onMapUpdated}
            onMapDeleted={onMapDeleted}
          />
        )}
        {tab === 'patrol' && <PatrolPage map={map} bridgeConnected={bridge.connected} />}
        {tab === 'alerts' && <AlertsPage map={map} />}
      </main>
    </BusContext.Provider>
  );
}
