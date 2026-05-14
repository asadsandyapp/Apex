import { useEffect, useRef, useState } from 'react';

/**
 * Subscribes to /ws and routes events to a callback while exposing live state.
 *
 * The hook auto-reconnects on disconnect using a capped exponential backoff so
 * the dashboard stays live even through dev-server reloads.
 */
export function useWebSocket(onEvent) {
  const [connected, setConnected] = useState(false);
  const [lastEventAt, setLastEventAt] = useState(null);
  const wsRef = useRef(null);
  const cbRef = useRef(onEvent);
  cbRef.current = onEvent;

  useEffect(() => {
    let stopped = false;
    let attempt = 0;
    let reconnectTimer = null;

    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const url = `${proto}://${window.location.host}/ws`;

    const open = () => {
      if (stopped) return;
      const ws = new WebSocket(url);
      wsRef.current = ws;
      ws.onopen = () => {
        attempt = 0;
        setConnected(true);
      };
      ws.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data);
          setLastEventAt(Date.now());
          cbRef.current?.(msg);
        } catch { /* swallow */ }
      };
      ws.onclose = () => {
        setConnected(false);
        if (stopped) return;
        attempt += 1;
        const delay = Math.min(15_000, 750 * 2 ** Math.min(attempt, 5));
        reconnectTimer = setTimeout(open, delay);
      };
      ws.onerror = () => ws.close();
    };

    open();
    return () => {
      stopped = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      wsRef.current?.close();
    };
  }, []);

  return { connected, lastEventAt };
}
