import { AnimatePresence, motion } from "framer-motion";
import { Loader2, Pencil, Plus, Power, Radar, RefreshCw, Search, Trash2, Zap } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Avatar } from "@/components/Avatar";
import { BackendModal } from "@/components/BackendModal";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ModelRemap } from "@/components/ModelRemap";
import { ProviderIcon, providerLabel } from "@/components/ProviderIcon";
import { StatusBadge } from "@/components/StatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useToast } from "@/components/ui/toast";
import { useAuth } from "@/auth";
import { LockedBadge } from "@/components/LockedOverlay";
import { api, ApiError, canManageBackends, canManageRoutes, type Backend, type DiscoveredModel, type Route } from "@/lib/api";
import { CAPABILITY_META, capabilityBadges, capabilityReason, outdatedCapabilities } from "@/lib/media";
import { useProviderMatrix } from "@/lib/providers";
import { cn, formatMs, timeAgo } from "@/lib/utils";
import { useRealtime } from "@/realtime";

/** Requested ➔ upstream pairs of the rules that send a model to this server under a different name. */
export function remapsFor(routes: Route[], backendId: number): Array<{ requested: string; upstream: string }> {
  const seen = new Map<string, { requested: string; upstream: string }>();
  const add = (requested: string, upstream: string | null | undefined) => {
    if (upstream && upstream !== requested) seen.set(`${requested}>${upstream}`, { requested, upstream });
  };
  for (const r of routes) {
    if (r.public_model_name === "*") continue;
    if (r.primary_backend_id === backendId) add(r.public_model_name, r.primary_upstream_model);
    if (r.fallback_backend_id === backendId) add(r.public_model_name, r.fallback_upstream_model);
    for (const t of r.race_targets) if (t.backend_id === backendId) add(r.public_model_name, t.upstream_model_name);
  }
  return [...seen.values()];
}

export default function Backends() {
  const { toast } = useToast();
  const matrix = useProviderMatrix();
  const { user } = useAuth();
  const canManage = canManageBackends(user);
  const canRoute = canManageRoutes(user);
  const realtime = useRealtime();
  const navigate = useNavigate();
  const [backends, setBackends] = useState<Backend[]>([]);
  const [routes, setRoutes] = useState<Route[]>([]);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Backend | null>(null);
  const [deleting, setDeleting] = useState<Backend | null>(null);
  const [busy, setBusy] = useState<Record<number, string>>({});
  const [discovery, setDiscovery] = useState<{ backend: Backend; models: DiscoveredModel[] } | null>(null);

  const load = useCallback(async () => {
    try {
      setBackends(await api.backends.list());
      // Routing rules only add the "remapped" lines to the cards: the page works without them.
      setRoutes(await api.routes.list().catch(() => []));
    } catch (err) {
      toast({ title: "Failed to load backends", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void load();
  }, [load]);

  // Merge live status/latency updates from the WebSocket into the list.
  const merged = useMemo(
    () =>
      backends.map((b) => {
        const live = realtime.backends[b.id];
        return live ? { ...b, status: live.status, last_latency_ms: live.latency_ms ?? b.last_latency_ms } : b;
      }),
    [backends, realtime.backends],
  );

  const withBusy = async (backend: Backend, action: string, fn: () => Promise<void>) => {
    setBusy((s) => ({ ...s, [backend.id]: action }));
    try {
      await fn();
    } catch (err) {
      toast({ title: `${action} failed`, description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    } finally {
      setBusy((s) => {
        const next = { ...s };
        delete next[backend.id];
        return next;
      });
    }
  };

  const test = (b: Backend) =>
    withBusy(b, "Test connection", async () => {
      const result = await api.backends.test(b.id);
      toast({
        title: `${b.name}: ${result.status}`,
        description: result.detail ?? (result.latency_ms !== null ? `Responded in ${formatMs(result.latency_ms)}` : undefined),
        variant: result.status === "ONLINE" ? "success" : result.status === "OFFLINE" ? "error" : "default",
      });
      await load();
    });

  const wake = (b: Backend) =>
    withBusy(b, "Wake now", async () => {
      const result = await api.backends.wake(b.id);
      toast({
        title: result.ok ? `Wake signal sent to ${b.name}` : `Wake failed for ${b.name}`,
        description: result.ok ? `via ${result.methods.join(" + ")}` : result.detail ?? undefined,
        variant: result.ok ? "success" : "error",
      });
      await load();
    });

  const discover = (b: Backend) =>
    withBusy(b, "Discover models", async () => {
      const result = await api.backends.discover(b.id);
      setDiscovery({ backend: b, models: result.models });
      if (result.new_models.length) toast({ title: `${result.new_models.length} new model${result.new_models.length === 1 ? "" : "s"} on ${b.name}`, description: `${result.new_models.join(", ")} — reachable at /v1 right away`, variant: "success" });
      await load();
    });

  const setEnabled = (b: Backend, enabled: boolean) =>
    withBusy(b, enabled ? "Enable" : "Disable", async () => {
      await api.backends.update(b.id, { is_enabled: enabled });
      await load();
    });

  const remove = async () => {
    if (!deleting) return;
    try {
      await api.backends.remove(deleting.id);
      toast({ title: `Deleted ${deleting.name}`, variant: "success" });
      setDeleting(null);
      await load();
    } catch (err) {
      toast({ title: "Delete failed", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  };

  return (
    <div className="grid grid-cols-1 gap-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Backend servers</h1>
          <p className="text-sm text-muted-foreground">Local GPU servers, OpenAI-compatible endpoints and cloud providers, with Wake-on-LAN.</p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="icon" onClick={() => void load()} aria-label="Refresh">
            <RefreshCw className="h-4 w-4" />
          </Button>
          {canManage ? (
            <Button
              onClick={() => {
                setEditing(null);
                setModalOpen(true);
              }}
            >
              <Plus className="h-4 w-4" /> Add backend
            </Button>
          ) : (
            <LockedBadge />
          )}
        </div>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading…
        </div>
      ) : merged.length === 0 ? (
        <Card className="flex flex-col items-center gap-3 border-dashed p-10 text-center">
          <Radar className="h-8 w-8 text-muted-foreground" />
          <div className="text-sm text-muted-foreground">{canManage ? "No backends yet. Add your first llama.cpp, vLLM, Ollama or cloud endpoint." : "No servers are assigned to your account yet."}</div>
          {canManage ? (
            <Button onClick={() => setModalOpen(true)}>
              <Plus className="h-4 w-4" /> Add backend
            </Button>
          ) : (
            <LockedBadge />
          )}
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          <AnimatePresence initial={false}>
            {merged.map((b) => {
              const action = busy[b.id];
              return (
                <motion.div key={b.id} layout initial={{ opacity: 0, scale: 0.97 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0, scale: 0.97 }}>
                  <Card className="flex h-full flex-col gap-4 p-4" data-testid={`backend-card-${b.id}`}>
                    <div className="flex items-start gap-3">
                      <Avatar url={b.avatar_url} label={`${b.name} avatar`} fallback={<ProviderIcon provider={b.provider_type} className="h-9 w-9 text-sm" />} className="h-9 w-9 rounded-md" />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <h2 className="min-w-0 break-words font-semibold">{b.name}</h2>
                          <StatusBadge status={b.status} wolEnabled={b.wol_enabled} />
                        </div>
                        <div className="truncate text-xs text-muted-foreground">{providerLabel(b.provider_type)}</div>
                        <div className="mt-1 break-all font-mono text-xs text-muted-foreground">{b.base_url}</div>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      {b.is_enabled === false && <Badge variant="destructive">disabled · not routed</Badge>}
                      <Badge variant="muted">latency {formatMs(b.last_latency_ms)}</Badge>
                      <Badge variant="muted">checked {timeAgo(b.last_checked_at)}</Badge>
                      {b.has_api_key && <Badge variant="info">key stored</Badge>}
                      {b.wol_enabled && (
                        <Badge variant="warning" className="font-mono">
                          <Zap className="h-3 w-3" /> {b.mac_address ?? "webhook"}
                        </Badge>
                      )}
                      {capabilityBadges(b).map((c) => (
                        <Badge key={c} variant="info" data-testid={`capability-${b.id}-${c}`} title={CAPABILITY_META[c].endpoints}>
                          <span aria-hidden>{CAPABILITY_META[c].icon}</span> {CAPABILITY_META[c].short}
                        </Badge>
                      ))}
                      {outdatedCapabilities(b, matrix).map((c) => (
                        <Badge key={`outdated-${c}`} variant="warning" data-testid={`capability-outdated-${b.id}-${c}`} title={`${capabilityReason(b.provider_type, c, matrix)}. Still sent here (kept from an earlier setup); untick it under Edit to stop.`}>
                          <span aria-hidden>⚠</span> {CAPABILITY_META[c].short} no longer offered
                        </Badge>
                      ))}
                    </div>
                    <div className="text-xs">
                      <div className="mb-1 text-[11px] uppercase tracking-wide text-muted-foreground">
                        {b.discovered_models.length} model{b.discovered_models.length === 1 ? "" : "s"} · auto-routed at /v1{b.models_synced_at ? ` · synced ${timeAgo(b.models_synced_at)}` : ""}
                      </div>
                      {b.discovered_models.length === 0 ? (
                        (b.manual_models ?? []).length === 0 && <span className="text-muted-foreground">No models discovered yet — test the connection or click Discover.</span>
                      ) : (
                        <ul className="flex flex-wrap gap-1">
                          {b.discovered_models.slice(0, 6).map((m) => (
                            <li key={m} className="max-w-full break-all rounded bg-muted px-1.5 py-0.5 font-mono text-[10px]">
                              {m}
                            </li>
                          ))}
                          {b.discovered_models.length > 6 && <li className="px-1 py-0.5 text-[10px] text-muted-foreground">+{b.discovered_models.length - 6} more</li>}
                        </ul>
                      )}
                      {(b.manual_models ?? []).length > 0 && (
                        <div className="mt-2" data-testid={`backend-manual-${b.id}`}>
                          <div className="mb-1 text-[11px] uppercase tracking-wide text-muted-foreground" title="Listed by hand on this server: routed and listed on /v1/models like discovered models">
                            Listed by hand
                          </div>
                          <ul className="flex flex-wrap gap-1">
                            {(b.manual_models ?? []).map((m) => (
                              <li key={m} className="max-w-full break-all rounded border border-border px-1.5 py-0.5 font-mono text-[10px]">
                                {m}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                      {remapsFor(routes, b.id).length > 0 && (
                        <div className="mt-2" data-testid={`backend-remaps-${b.id}`}>
                          <div className="mb-1 text-[11px] uppercase tracking-wide text-muted-foreground" title="Routing rules that send a requested model name to a different model on this server">
                            Remapped by routing rules
                          </div>
                          <ul className="grid gap-1">
                            {remapsFor(routes, b.id).map((r) => (
                              <li key={`${r.requested}>${r.upstream}`} className="rounded bg-muted/60 px-1.5 py-1 text-[11px]">
                                <ModelRemap requested={r.requested} upstream={r.upstream} server={b.name} />
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                    <div className={cn("mt-auto grid gap-2", b.wol_enabled ? "grid-cols-3" : "grid-cols-2")}>
                      <Button variant="outline" size="sm" onClick={() => void test(b)} disabled={Boolean(action)}>
                        {action === "Test connection" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Radar className="h-3.5 w-3.5" />} Test
                      </Button>
                      {b.wol_enabled && (
                        <Button variant="outline" size="sm" onClick={() => void wake(b)} disabled={Boolean(action) || !(b.mac_address || b.wol_webhook_url)} title={b.mac_address || b.wol_webhook_url ? "Send Wake-on-LAN" : "Configure a MAC address or webhook first"}>
                          {action === "Wake now" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Power className="h-3.5 w-3.5" />} Wake
                        </Button>
                      )}
                      <Button variant="outline" size="sm" onClick={() => void discover(b)} disabled={Boolean(action)}>
                        {action === "Discover models" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />} Discover
                      </Button>
                    </div>
                    <div className="flex items-center justify-end gap-1 border-t border-border pt-3">
                      {canManage ? (
                        <>
                          <label className="mr-auto flex items-center gap-2 text-xs text-muted-foreground">
                            <Switch checked={b.is_enabled !== false} onCheckedChange={(v) => void setEnabled(b, v)} aria-label={`Enable ${b.name}`} disabled={Boolean(action)} /> routed
                          </label>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => {
                              setEditing(b);
                              setModalOpen(true);
                            }}
                          >
                            <Pencil className="h-3.5 w-3.5" /> Edit
                          </Button>
                          <Button variant="ghost" size="sm" className="text-red-500 hover:text-red-500" onClick={() => setDeleting(b)}>
                            <Trash2 className="h-3.5 w-3.5" /> Delete
                          </Button>
                        </>
                      ) : (
                        <LockedBadge className="mr-auto" message="Read-only · Contact admin to request access" />
                      )}
                    </div>
                  </Card>
                </motion.div>
              );
            })}
          </AnimatePresence>
        </div>
      )}

      <BackendModal
        open={modalOpen}
        onOpenChange={setModalOpen}
        backend={editing}
        onSaved={(saved) => {
          toast({ title: editing ? `Updated ${saved.name}` : `Added ${saved.name}`, variant: "success" });
          void load();
        }}
        onAvatarChanged={(saved) => setBackends((list) => list.map((b) => (b.id === saved.id ? { ...b, avatar_url: saved.avatar_url ?? null } : b)))}
      />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.name ?? "backend"}?`}
        description="Routes referencing this server will lose their primary/fallback assignment and race targets pointing at it are removed."
        confirmLabel="Delete"
        destructive
        onConfirm={remove}
      />
      <Dialog open={discovery !== null} onOpenChange={(o) => !o && setDiscovery(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>Models on {discovery?.backend.name}</DialogTitle>
            <DialogDescription>Every one of these is reachable by name at /v1 through smart auto-routing. "Add rule" opens the guided builder to add a fallback, wake-on-demand or a race.</DialogDescription>
          </DialogHeader>
          {discovery && discovery.models.length === 0 ? (
            <div className="text-sm text-muted-foreground">The server did not report any models.</div>
          ) : (
            <ul className="max-h-80 divide-y divide-border overflow-y-auto rounded-md border border-border scrollbar-thin">
              {discovery?.models.map((m) => (
                <li key={m.id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                  <span className="truncate font-mono">{m.id}</span>
                  {canRoute && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        navigate("/routes", { state: { prefill: { model: m.id, backend_id: discovery.backend.id } } });
                      }}
                    >
                      <Plus className="h-3.5 w-3.5" /> Add rule
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
