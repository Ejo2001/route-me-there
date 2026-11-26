import { useCallback, useEffect, useMemo, useState } from "react";
import { useAuth } from "@/auth";
import type { TopologyUser } from "@/components/TopologyGraph";
import { useToast } from "@/components/ui/toast";
import { allKnownModels, api, ApiError, isAdmin, type ApiKey, type Backend, type Route, type Stats } from "@/lib/api";
import { averageTtft, backendLive, inFlightList, requestsPerMinute, type BackendLive } from "@/lib/events";
import { useRealtime } from "@/realtime";

/** Persist a boolean UI toggle in localStorage (shared between the dashboard and the kiosk view). */
export function usePersistedToggle(key: string, initial: boolean): [boolean, (v: boolean) => void] {
  const [value, setValue] = useState<boolean>(() => {
    try {
      const raw = window.localStorage.getItem(key);
      return raw === null ? initial : raw === "1";
    } catch {
      return initial;
    }
  });
  const set = useCallback(
    (v: boolean) => {
      setValue(v);
      try {
        window.localStorage.setItem(key, v ? "1" : "0");
      } catch {
        /* ignore */
      }
    },
    [key],
  );
  return [value, set];
}

/** Everything the live topology needs: polled server state, the realtime reducer and derived counters. */
export function useTopologyData() {
  const realtime = useRealtime();
  const { toast } = useToast();
  const { user } = useAuth();
  const admin = isAdmin(user);
  const [stats, setStats] = useState<Stats | null>(null);
  const [apiKeys, setApiKeys] = useState<ApiKey[]>([]);
  const [routes, setRoutes] = useState<Route[]>([]);
  const [servers, setServers] = useState<Backend[]>([]);
  const [listed, setListed] = useState<TopologyUser[]>([]);
  const [wakingIds, setWakingIds] = useState<Set<number>>(new Set());
  const [maxLanes, setMaxLanes] = useState<number | undefined>(undefined);

  const refresh = useCallback(async () => {
    try {
      const [s, keys, r, b] = await Promise.all([api.stats(), api.keys.list(), api.routes.list(), api.backends.list()]);
      setStats(s);
      realtime.dispatch({ type: "seed", stats: s });
      setApiKeys(keys.filter((k) => k.is_active));
      setRoutes(r);
      setServers(b);
      // the server cards paint from this list at once, without waiting for the socket's SNAPSHOT
      realtime.dispatch({ type: "backends", backends: b.map(backendLive) });
      api.gateway.get().then((g) => setMaxLanes(g.topology_max_lanes), () => undefined);
      if (admin) setListed((await api.users.list()).map((u) => ({ id: u.id, username: u.username, avatar_url: u.avatar_url ?? null })));
    } catch {
      /* transient */
    }
  }, [admin, realtime.dispatch]);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), 15_000);
    return () => clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    void refresh();
  }, [realtime.raceWins, realtime.fallbacks, realtime.wolTriggers, refresh]);

  // The signed-in account always comes from the session: its card follows an avatar change at once, and a standard
  // user (who cannot list accounts) still gets their own picture.
  const users = useMemo<TopologyUser[]>(() => {
    if (!user) return listed;
    const self: TopologyUser = { id: user.id, username: user.username, avatar_url: user.avatar_url ?? null };
    return listed.some((u) => u.id === self.id) ? listed.map((u) => (u.id === self.id ? self : u)) : [...listed, self];
  }, [listed, user]);

  const backends = useMemo(() => Object.values(realtime.backends).sort((a, b) => a.id - b.id) as BackendLive[], [realtime.backends]);
  // Discovered models per server (what smart auto-routing can reach) plus the rule names that target it.
  const modelsByBackend = useMemo(() => {
    const out: Record<number, string[]> = {};
    for (const b of backends) {
      const names = new Set<string>(servers.find((s) => s.id === b.id)?.discovered_models ?? []);
      for (const r of routes) {
        if (r.primary_backend_id === b.id) names.add(r.public_model_name);
        for (const t of r.race_targets) if (t.backend_id === b.id) names.add(r.public_model_name);
      }
      out[b.id] = [...names].sort();
    }
    return out;
  }, [backends, servers, routes]);
  const allModels = useMemo(() => allKnownModels(servers, routes.filter((r) => r.is_enabled)), [servers, routes]);
  const inFlight = useMemo(() => inFlightList(realtime), [realtime]);
  const streaming = useMemo(() => inFlight.filter((s) => s.phase === "response"), [inFlight]);

  const wake = useCallback(
    async (backend: BackendLive) => {
      setWakingIds((s) => new Set(s).add(backend.id));
      try {
        const result = await api.backends.wake(backend.id);
        toast({ title: result.ok ? `Wake signal sent to ${backend.name}` : `Wake failed for ${backend.name}`, description: result.ok ? `via ${result.methods.join(" + ")}` : result.detail ?? undefined, variant: result.ok ? "success" : "error" });
      } catch (err) {
        toast({ title: "Wake failed", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
      } finally {
        setTimeout(() => setWakingIds((s) => {
          const next = new Set(s);
          next.delete(backend.id);
          return next;
        }), 4000);
      }
    },
    [toast],
  );

  return {
    realtime,
    admin,
    maxLanes,
    stats,
    apiKeys,
    users,
    backends,
    modelsByBackend,
    allModels,
    inFlight,
    streaming,
    online: backends.filter((b) => b.status === "ONLINE" || b.status === "DEGRADED").length,
    sleeping: backends.filter((b) => b.status === "OFFLINE" && b.wol_enabled).length,
    rpm: Math.max(requestsPerMinute(realtime), stats?.requests_last_minute ?? 0),
    ttft: averageTtft(realtime) ?? stats?.avg_ttft_ms ?? null,
    activeStreams: Math.max(realtime.activeStreams, streaming.length),
    now: realtime.now || Date.now(),
    wakingIds,
    wake,
  };
}
