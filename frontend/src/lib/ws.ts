import { createContext, useContext, useEffect, useRef, useState } from 'react';
import { wsUrl, type WsMessage } from './api';

/**
 * Keep one WebSocket to the backend's /ws open, reconnecting with exponential
 * backoff (1 s → 10 s). `onMessage` may change between renders without reconnecting.
 */
export function useAisleSocket(onMessage: (m: WsMessage) => void): { connected: boolean } {
  const [connected, setConnected] = useState(false);
  const handlerRef = useRef(onMessage);
  handlerRef.current = onMessage;

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    let disposed = false;

    const schedule = () => {
      if (disposed) return;
      const delay = Math.min(10000, 1000 * 2 ** attempt);
      attempt += 1;
      timer = setTimeout(connect, delay);
    };

    const connect = () => {
      if (disposed) return;
      try {
        ws = new WebSocket(wsUrl('/ws'));
      } catch {
        schedule();
        return;
      }
      ws.onopen = () => {
        attempt = 0;
        setConnected(true);
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(String(ev.data)) as WsMessage;
          if (msg && typeof msg.type === 'string') handlerRef.current(msg);
        } catch {
          /* ignore malformed frames */
        }
      };
      ws.onclose = () => {
        setConnected(false);
        schedule();
      };
      ws.onerror = () => {
        ws?.close();
      };
    };

    connect();
    return () => {
      disposed = true;
      if (timer) clearTimeout(timer);
      if (ws) {
        ws.onclose = null;
        ws.onerror = null;
        ws.close();
      }
    };
  }, []);

  return { connected };
}

type Listener = (m: WsMessage) => void;

/** Fan-out of WebSocket messages to whichever pages are mounted. */
export class MessageBus {
  private listeners = new Set<Listener>();

  subscribe(l: Listener): () => void {
    this.listeners.add(l);
    return () => {
      this.listeners.delete(l);
    };
  }

  emit(m: WsMessage): void {
    this.listeners.forEach((l) => {
      try {
        l(m);
      } catch (e) {
        console.error('ws listener failed', e);
      }
    });
  }
}

export const BusContext = createContext<MessageBus>(new MessageBus());

/** Subscribe the calling component to live backend messages. */
export function useWsMessages(handler: Listener): void {
  const bus = useContext(BusContext);
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => bus.subscribe((m) => ref.current(m)), [bus]);
}
