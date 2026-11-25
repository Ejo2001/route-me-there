import { useEffect, useMemo, useReducer, useRef } from "react";
import { websocketUrl } from "@/lib/api";
import { initialRealtimeState, realtimeReducer, TICK_MS, type LiveEvent } from "@/lib/events";
import type { RealtimeHandle } from "@/realtime";

/** No SNAPSHOT this long after the socket opened: ask the gateway for one. */
const SNAPSHOT_RETRY_MS = 1_000;
/** Reconnect backoff: doubles from RECONNECT_BASE_MS per failed attempt, never longer than RECONNECT_MAX_MS. */
export const RECONNECT_BASE_MS = 500;
export const RECONNECT_MAX_MS = 5_000;

export interface UseRealtimeOptions {
  enabled?: boolean;
  url?: string;
  /** A socket closed before it ever opened (the browser hides the handshake status, e.g. a 403 for a dead session). */
  onHandshakeFailed?: () => void;
}

export function useRealtimeEvents(options: UseRealtimeOptions = {}): RealtimeHandle {
  const { enabled = true, url, onHandshakeFailed } = options;
  const [state, dispatch] = useReducer(realtimeReducer, initialRealtimeState);
  const retryRef = useRef(0);
  const handshakeFailedRef = useRef(onHandshakeFailed);
  handshakeFailedRef.current = onHandshakeFailed;

  useEffect(() => {
    if (!enabled) return;
    let socket: WebSocket | null = null;
    let closed = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      if (closed) return;
      let current: WebSocket;
      try {
        current = new WebSocket(url ?? websocketUrl());
      } catch {
        scheduleReconnect();
        return;
      }
      socket = current;
      // Frames and closes of a socket that was already replaced (StrictMode remount, new url) must never reach the
      // reducer: a late `disconnected` would wipe the in-flight requests the new socket's SNAPSHOT just replayed.
      const live = () => !closed && socket === current;
      let opened = false;
      let snapshotSeen = false;
      let snapshotTimer: ReturnType<typeof setTimeout> | null = null;
      current.onopen = () => {
        if (!live()) return;
        opened = true;
        retryRef.current = 0;
        dispatch({ type: "connected" });
        // The gateway pushes a SNAPSHOT on connect; ask again if a proxy held the first frame back.
        snapshotTimer = setTimeout(() => {
          if (live() && !snapshotSeen && current.readyState === WebSocket.OPEN) current.send("snapshot");
        }, SNAPSHOT_RETRY_MS);
      };
      current.onmessage = (message) => {
        if (!live()) return;
        try {
          const event = JSON.parse(String(message.data)) as LiveEvent;
          if (event.type === "SNAPSHOT") snapshotSeen = true;
          dispatch({ type: "event", event });
        } catch {
          /* ignore malformed frames */
        }
      };
      current.onclose = () => {
        if (snapshotTimer) clearTimeout(snapshotTimer);
        if (!live()) return;
        dispatch({ type: "disconnected" });
        if (!opened) handshakeFailedRef.current?.();
        scheduleReconnect();
      };
      current.onerror = () => {
        current.close();
      };
    };

    const scheduleReconnect = () => {
      if (closed) return;
      const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_BASE_MS * 2 ** retryRef.current);
      retryRef.current = Math.min(retryRef.current + 1, 6);
      reconnectTimer = setTimeout(connect, delay);
    };

    connect();
    const ticker = setInterval(() => dispatch({ type: "tick", now: Date.now() }), TICK_MS);
    return () => {
      closed = true;
      clearInterval(ticker);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (socket) {
        socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
        socket.close();
      }
    };
  }, [enabled, url]);

  return useMemo(() => ({ ...state, dispatch }), [state]);
}
