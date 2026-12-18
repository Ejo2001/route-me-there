import { AnimatePresence, motion } from "framer-motion";
import { Boxes, Check, ChevronDown, GitBranch, LayoutGrid, List, Loader2, Pencil, Plus, Scale, ShieldAlert, Sparkles, Timer, Trash2, Trophy, Waypoints, Zap } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EndpointBanner } from "@/components/EndpointBanner";
import { FlowCanvas } from "@/components/FlowCanvas";
import { RuleBuilderModal } from "@/components/RuleBuilderModal";
import { CapabilityIcons } from "@/components/CapabilityIcons";
import { RuleSentence } from "@/components/RuleSentence";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/components/ui/toast";
import { useAuth } from "@/auth";
import { LockedBadge, LockedOverlay } from "@/components/LockedOverlay";
import { allKnownModels, api, ApiError, canManageRoutes, isAdmin, RACE_STRATEGIES, routeToInput, unroutedModels, type Backend, type Route } from "@/lib/api";
import { allSteps, applyLinks, cardsOf, CATCH_ALL, compileCards, compileFlow, groupCards, DEFAULT_WORKSPACE, describeFlow, flowFromRoute, flowsInWorkspace, isDirty, listWorkspaces, loadLinks, loadTimeoutStyles, newFlow, newStep, relink, rememberLinks, rememberTimeoutStyle, restoreUnscoped, scopeWarnings, scrubFlowSecrets, timeoutStyleOf, workspaceOf, type Flow } from "@/lib/flow";
import { canonicalCapabilities, capabilitiesOf, sameCapabilities, scopeLabel, TEXT_CAPABILITIES } from "@/lib/media";
import { useRealtime } from "@/realtime";

export const AUTO_ROUTING_BANNER =
  "Smart Auto-Routing is active: all discovered models across your servers are automatically reachable at /v1. Use the building blocks below to create custom routing rules, fallbacks, wake-on-demand rules, or server races.";
export const STRICT_ROUTING_BANNER =
  "Smart Auto-Routing is deleted: RMT routes only the models that have an explicit rule below. Any other model gets a 404 (“not routed”).";
/** The strict-mode banner's one line; the full explanation is under Details. */
export const STRICT_ROUTING_SUMMARY = "Strict mode: only models with a rule are routed; any other model gets a 404.";
/** How many unreachable models the Details list names before "and N more". */
const UNROUTED_SHOWN = 20;

/** "Keep strict mode": the banner folds into a badge next to the heading, per browser, with the unreachable count it
 * was folded at (lowered as it drops, so any later rise counts). */
export const STRICT_BANNER_KEY = "rmt-strict-banner";
interface StrictFold {
  unreachable: number;
}
function readStrictFold(): StrictFold | null {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STRICT_BANNER_KEY) ?? "null");
    const unreachable = parsed && typeof parsed === "object" ? (parsed as Partial<StrictFold>).unreachable : undefined;
    return typeof unreachable === "number" && unreachable >= 0 ? { unreachable } : null;
  } catch {
    return null;
  }
}
function writeStrictFold(fold: StrictFold | null) {
  try {
    if (fold) window.localStorage.setItem(STRICT_BANNER_KEY, JSON.stringify({ collapsed: true, ...fold }));
    else window.localStorage.removeItem(STRICT_BANNER_KEY);
  } catch {
    /* ignore */
  }
}
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Unsaved canvas work (new rules and edited ones) survives reloads, navigation and view switches. */
export const DRAFTS_KEY = "rmt-flow-drafts";

function readDrafts(): Record<string, Flow> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(DRAFTS_KEY) ?? "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const drafts: Record<string, Flow> = {};
    for (const [key, value] of Object.entries(parsed as Record<string, Partial<Flow>>)) {
      if (value && value.key === key && typeof value.model === "string" && Array.isArray(value.race) && Array.isArray(value.loose)) drafts[key] = value as Flow;
    }
    return drafts;
  } catch {
    return {};
  }
}

export interface RoutePrefill {
  model?: string;
  backend_id?: number;
}

/** A rule card's "Handles" and what its servers serve: the request types with their icons (nothing extra for a rule
 * that handles every request type and only has LLM servers), and a warning when some of its servers cannot serve them. */
function RuleScope({ flow, byId }: { flow: Flow; byId: Map<number, Backend> }) {
  const warnings = scopeWarnings(flow, byId);
  if (flow.appliesTo?.length) {
    return (
      <>
        <Badge variant="info" className="whitespace-nowrap" data-testid="rule-scope" title="Handles only these request types: the others for this name go to its other rules, the Any Model (*) rule or Smart Auto-Routing">
          <CapabilityIcons capabilities={flow.appliesTo} /> Handles: {scopeLabel(flow.appliesTo)}
        </Badge>
        {warnings.length > 0 && (
          <Badge variant="warning" data-testid="rule-scope-warning" title={warnings.map((w) => w.reason).join("; ")}>
            ⚠ {warnings.length} server{warnings.length === 1 ? "" : "s"} cannot serve all of it
          </Badge>
        )}
      </>
    );
  }
  const serves = canonicalCapabilities([...allSteps(flow), ...(flow.group?.members ?? [])].flatMap((s) => (s.backend_id !== null && byId.get(s.backend_id) ? capabilitiesOf(byId.get(s.backend_id)!) : [])));
  if (!serves.length || sameCapabilities(serves, TEXT_CAPABILITIES)) return null;
  return (
    <Badge variant="muted" className="whitespace-nowrap" data-testid="rule-serves" title="What this rule's servers serve (the rule applies to every endpoint)">
      <CapabilityIcons capabilities={serves} srLabel="Its servers serve: " />
    </Badge>
  );
}

export default function RoutesPage() {
  const { toast } = useToast();
  const { user } = useAuth();
  const canManage = canManageRoutes(user);
  const admin = isAdmin(user);
  const realtime = useRealtime();
  const location = useLocation();
  const navigate = useNavigate();
  const [routes, setRoutes] = useState<Route[]>([]);
  const [backends, setBackends] = useState<Backend[]>([]);
  const [loading, setLoading] = useState(true);
  const [drafts, setDrafts] = useState<Record<string, Flow>>(readDrafts);
  useEffect(() => {
    try {
      // Custom header values typed into a draft stay in this tab only: after a reload they are entered again.
      const kept = Object.fromEntries(Object.entries(drafts).map(([key, flow]) => [key, scrubFlowSecrets(flow)]));
      window.localStorage.setItem(DRAFTS_KEY, JSON.stringify(kept));
    } catch {
      /* ignore */
    }
  }, [drafts]);
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [builderOpen, setBuilderOpen] = useState(false);
  const [builderInitial, setBuilderInitial] = useState<Flow | null>(null);
  /** The rule(s) about to be deleted: one card, or (`all`) every card of its trigger. */
  const [deleting, setDeleting] = useState<{ flow: Flow; all: boolean } | null>(null);
  /** The default Smart Auto-Routing rule (GatewaySettings.smart_auto_routing_enabled); null until loaded. */
  const [autoRouting, setAutoRouting] = useState<boolean | null>(null);
  const [deletingAuto, setDeletingAuto] = useState(false);
  /** Strict mode folded into the heading's badge (null = the banner shows), and its Details. */
  const [strictFold, setStrictFoldState] = useState<StrictFold | null>(readStrictFold);
  const setStrictFold = useCallback((fold: StrictFold | null) => {
    writeStrictFold(fold);
    setStrictFoldState(fold);
  }, []);
  const [strictDetails, setStrictDetails] = useState(false);
  /** Open workspace tab of the visual builder (null = All Flows) and every tab that exists there. */
  const [canvasWorkspace, setCanvasWorkspace] = useState<{ open: string | null; all: string[] }>({ open: null, all: [] });
  const trackWorkspace = useCallback((open: string | null, all: string[]) => setCanvasWorkspace({ open, all }), []);
  /** Workspace filter of the rule cards; null = All Flows. */
  const [cardWorkspace, setCardWorkspace] = useState<string | null>(null);
  const [view, setView] = useState<string>(() => {
    try {
      return window.localStorage.getItem("rmt-routes-view") ?? "canvas";
    } catch {
      return "canvas";
    }
  });

  const load = useCallback(async () => {
    try {
      const [r, b] = await Promise.all([api.routes.list(), api.backends.list()]);
      setRoutes(r);
      setBackends(b);
      api.gateway.get().then((g) => setAutoRouting(g.smart_auto_routing_enabled !== false), () => setAutoRouting(true));
      // Reloading the rules never touches unsaved work; only an edit of a rule that no longer exists is dropped.
      const known = new Set(r.map((route) => `route-${route.id}`));
      setDrafts((d) => (Object.values(d).some((f) => f.routeId !== null && !known.has(f.key)) ? Object.fromEntries(Object.entries(d).filter(([key, f]) => f.routeId === null || known.has(key))) : d));
    } catch (err) {
      toast({ title: "Failed to load routing rules", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void load();
  }, [load]);

  // "Configure" from the Backends page: open the guided builder prefilled with that model + server.
  useEffect(() => {
    const state = location.state as { prefill?: RoutePrefill } | null;
    if (state?.prefill) {
      const { model, backend_id } = state.prefill;
      setBuilderInitial(newFlow({ model: model ?? "", primary: newStep({ backend_id: backend_id ?? null }) }));
      setBuilderOpen(true);
      navigate(location.pathname, { replace: true, state: null });
    }
  }, [location, navigate]);

  useEffect(() => {
    try {
      window.localStorage.setItem("rmt-routes-view", view);
    } catch {
      /* ignore */
    }
  }, [view]);

  const liveBackends = useMemo(
    () => backends.map((b) => (realtime.backends[b.id] ? { ...b, status: realtime.backends[b.id].status, last_latency_ms: realtime.backends[b.id].latency_ms ?? b.last_latency_ms } : b)),
    [backends, realtime.backends],
  );
  const byId = useMemo(() => new Map(liveBackends.map((b) => [b.id, b])), [liveBackends]);
  const allModels = useMemo(() => allKnownModels(liveBackends, routes), [liveBackends, routes]);
  const discoveredCount = useMemo(() => allKnownModels(liveBackends).length, [liveBackends]);

  const baseFlows = useMemo(() => {
    const styles = loadTimeoutStyles();
    return new Map(routes.map((r) => [`route-${r.id}`, flowFromRoute(r, styles[r.id])]));
  }, [routes]);
  const flows = useMemo<Flow[]>(() => {
    const list: Flow[] = [];
    for (const [key, base] of baseFlows) list.push(drafts[key] ?? base);
    for (const [key, draft] of Object.entries(drafts)) if (!baseFlows.has(key)) list.push(draft);
    // Shared Route to Server blocks come back as they were built: the stored links are resolved against every
    // block on the canvas, saved or still a draft, so a rule wired into a draft's block never gets a copy of it.
    // Rules of one name come back as the cards of one trigger.
    return groupCards(applyLinks(list, loadLinks()));
  }, [baseFlows, drafts]);
  const dirtyKeys = useMemo(() => new Set(Object.entries(drafts).filter(([key, draft]) => isDirty(draft, baseFlows.get(key), byId)).map(([key]) => key)), [drafts, baseFlows, byId]);

  // a rule that never had a scope, open again, keeps the payload it always had (a saved scope comes back as saved)
  const changeFlow = useCallback((flow: Flow) => setDrafts((d) => ({ ...d, [flow.key]: restoreUnscoped(flow, baseFlows.get(flow.key), byId) })), [baseFlows, byId]);
  const discardFlow = useCallback(
    (flow: Flow) => {
      setDrafts((d) => {
        const next = { ...d };
        delete next[flow.key];
        return next;
      });
      if (flow.routeId === null) setActiveKey((k) => (k === flow.key ? null : k));
    },
    [],
  );

  /** After `flow` was stored as `saved`: its timeout style and shared-block links are remembered, drafts wired into its
   * blocks follow their new ids, and the draft goes. */
  const settle = useCallback(
    (flow: Flow, saved: Route) => {
      // A timeout comes back the way it was drawn (Timeout block before / after server 1, or inline).
      rememberTimeoutStyle(saved.id, timeoutStyleOf(flow));
      // Shared blocks: this rule's links are remembered, and drafts wired into its blocks follow their new ids.
      const renamed = rememberLinks(flow, flowFromRoute(saved));
      if (Object.keys(renamed).length)
        setDrafts((d) => {
          let changed = false;
          const next = { ...d };
          for (const [key, draft] of Object.entries(d)) {
            const moved = key === flow.key ? null : relink(draft, renamed);
            if (moved) {
              next[key] = moved;
              changed = true;
            }
          }
          return changed ? next : d;
        });
      discardFlow(flow);
    },
    [discardFlow],
  );

  /** Every card of one trigger in one transaction (PUT /api/admin/routes/group): all of them are saved, or none. */
  const saveCards = useCallback(
    async (cards: Flow[]): Promise<Route[] | null> => {
      const compiled = compileCards(cards, byId);
      if (!compiled.inputs) {
        toast({ title: "The cards are not complete yet", description: compiled.problems[0], variant: "error" });
        return null;
      }
      setSavingKey(cards[0].key);
      try {
        const name = compiled.inputs[0].public_model_name;
        const result = await api.routes.saveGroup({
          public_model_name: name,
          rules: compiled.inputs.map((input, i) => ({ ...input, workspace: workspaceOf(cards[i]), ...(cards[i].routeId !== null ? { id: cards[i].routeId! } : {}) })),
        });
        toast({ title: `Saved the ${result.rules.length} rules for ${name}`, description: result.rules.map((r) => scopeLabel(r.applies_to)).join(" · "), variant: "success" });
        result.rules.forEach((saved, i) => settle(cards[i], saved));
        await load();
        setActiveKey(`route-${result.rules[0].id}`);
        return result.rules;
      } catch (err) {
        toast({ title: "Could not save the rules", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
        return null;
      } finally {
        setSavingKey(null);
      }
    },
    [byId, toast, settle, load],
  );

  const saveFlow = useCallback(
    async (flow: Flow): Promise<Route | null> => {
      const compiled = compileFlow(flow, byId);
      if (!compiled.input) {
        toast({ title: "Rule is not complete yet", description: compiled.problems[0], variant: "error" });
        return null;
      }
      setSavingKey(flow.key);
      try {
        // The workspace tab the rule is filed under always travels with it, so it comes back on the same tab.
        const input = { ...compiled.input, workspace: workspaceOf(flow) };
        const saved = flow.routeId !== null ? await api.routes.update(flow.routeId, input) : await api.routes.create(input);
        toast({ title: flow.routeId !== null ? `Updated rule for ${saved.public_model_name}` : `Created rule for ${saved.public_model_name}`, description: `Workspace: ${workspaceOf(saved)}`, variant: "success" });
        settle(flow, saved);
        await load();
        setActiveKey(`route-${saved.id}`);
        return saved;
      } catch (err) {
        toast({ title: "Could not save rule", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
        return null;
      } finally {
        setSavingKey(null);
      }
    },
    [byId, toast, settle, load],
  );

  /** Unsaved rules (new or changed) that are complete, in every workspace. */
  const savable = useMemo(() => flows.filter((f) => !f.standalone && dirtyKeys.has(f.key) && compileFlow(f, byId).input), [flows, dirtyKeys, byId]);
  const [savingAll, setSavingAll] = useState(false);
  const saveAll = useCallback(async () => {
    setSavingAll(true);
    try {
      const done = new Set<string>();
      for (const flow of savable) {
        if (done.has(flow.key)) continue;
        const cards = cardsOf(flows, flow);
        cards.forEach((c) => done.add(c.key));
        await (cards.length > 1 ? saveCards(cards) : saveFlow(flow));
      }
    } finally {
      setSavingAll(false);
    }
  }, [savable, saveFlow, saveCards, flows]);

  const toggleEnabled = useCallback(
    async (route: Route, enabled: boolean) => {
      try {
        const saved = await api.routes.update(route.id, { ...routeToInput(route), is_enabled: enabled });
        setRoutes((prev) => prev.map((r) => (r.id === saved.id ? saved : r)));
      } catch (err) {
        toast({ title: `Could not update ${route.public_model_name}`, description: err instanceof ApiError ? err.message : undefined, variant: "error" });
      }
    },
    [toast],
  );

  const deletingCards = deleting ? (deleting.all ? cardsOf(flows, deleting.flow) : [deleting.flow]) : [];
  const remove = async () => {
    if (!deleting) return;
    const cards = deletingCards;
    try {
      for (const card of cards) {
        if (card.routeId !== null) await api.routes.remove(card.routeId);
        discardFlow(card);
      }
      if (cards.some((c) => c.routeId !== null)) toast({ title: cards.length > 1 ? `Deleted the ${cards.length} rules for ${deleting.flow.model}` : `Deleted rule for ${deleting.flow.model}`, variant: "success" });
      setDeleting(null);
      setActiveKey(null);
      await load();
    } catch (err) {
      toast({ title: "Delete failed", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  };

  /**
   * The `×` on a workspace tab: delete the rules filed under it and drop its unsaved blocks. A saved rule that is
   * only being moved there in an unsaved draft keeps its stored workspace; just the draft is discarded.
   */
  const deleteWorkspace = useCallback(
    async (name: string, inWorkspace: Flow[]) => {
      const failed: string[] = [];
      let deleted = 0;
      for (const flow of inWorkspace) {
        const saved = baseFlows.get(flow.key);
        if (flow.routeId !== null && saved && workspaceOf(saved) === name) {
          try {
            await api.routes.remove(flow.routeId);
            deleted += 1;
          } catch (err) {
            failed.push(`${flow.model}: ${err instanceof ApiError ? err.message : "delete failed"}`);
            continue;
          }
        }
        discardFlow(flow);
      }
      setActiveKey(null);
      await load();
      if (failed.length) {
        toast({ title: `Could not delete everything in “${name}”`, description: failed.join("; "), variant: "error" });
        throw new Error("workspace not fully deleted");
      }
      toast({ title: `Deleted workspace “${name}”`, description: `${deleted} rule${deleted === 1 ? "" : "s"} removed`, variant: "success" });
    },
    [baseFlows, discardFlow, load, toast],
  );

  /** Delete (false) or restore (true) the default Smart Auto-Routing rule. */
  const setSmartAutoRouting = useCallback(
    async (enabled: boolean) => {
      try {
        const saved = await api.gateway.update({ smart_auto_routing_enabled: enabled });
        setAutoRouting(saved.smart_auto_routing_enabled);
        // deleting it again later shows the whole banner, not a badge folded the last time
        setStrictFold(null);
        toast(
          enabled
            ? { title: "Smart Auto-Routing restored", description: "Every discovered model is reachable at /v1 again.", variant: "success" }
            : { title: "Smart Auto-Routing deleted", description: "Only models with an explicit rule are routed now.", variant: "success" },
        );
      } catch (err) {
        toast({ title: enabled ? "Could not restore Smart Auto-Routing" : "Could not delete Smart Auto-Routing", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
      }
    },
    [toast, setStrictFold],
  );
  const autoOn = autoRouting !== false;
  const enabledServers = liveBackends.filter((b) => b.is_enabled !== false).length;
  const strict = autoRouting === false;
  const unrouted = useMemo(() => unroutedModels(liveBackends, routes), [liveBackends, routes]);
  const enabledRules = routes.filter((r) => r.is_enabled).length;
  // Folded, and then more models become unreachable: the banner comes back, once (folding it again takes the new count).
  useEffect(() => {
    if (loading || !strict || !strictFold) return;
    if (unrouted.length > strictFold.unreachable) setStrictFold(null);
    else if (unrouted.length < strictFold.unreachable) setStrictFold({ unreachable: unrouted.length });
  }, [loading, strict, strictFold, unrouted.length, setStrictFold]);

  // A workspace whose last rule was deleted or moved falls back to All Flows instead of an empty list.
  const shownWorkspace = cardWorkspace !== null && routes.some((r) => workspaceOf(r) === cardWorkspace) ? cardWorkspace : null;

  const openBuilder = (initial: Flow | null) => {
    setBuilderInitial(initial);
    setBuilderOpen(true);
  };
  /** "New Routing Rule": filed under the workspace tab the user is looking at, never silently under Default. */
  const newRule = () => {
    const workspace = (view === "cards" ? shownWorkspace : canvasWorkspace.open) ?? DEFAULT_WORKSPACE;
    openBuilder(workspace === DEFAULT_WORKSPACE ? null : newFlow({ workspace }));
  };

  /** The default rule as a card of its own (it has no route row: it is the gateway's Smart Auto-Routing switch). */
  const autoCard = (
    <Card className="flex flex-wrap items-center gap-4 border-sky-500/40 p-4" data-testid="auto-rule-card">
      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-sky-500/15 text-sky-500">
        <Sparkles className="h-4 w-4" />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-sm font-semibold">* (Any Discovered Model — Smart Auto-Route)</span>
          <Badge variant="info">default rule</Badge>
          <Badge variant="muted" title="Evaluated after every custom rule (including a custom * catch-all): it never overrides one">lowest priority · runs last</Badge>
        </div>
        <p className="mt-1 text-sm text-muted-foreground">
          ➔ Auto-Route Pool (Lowest-Latency Online Server Hosting Model) · {discoveredCount} discovered model{discoveredCount === 1 ? "" : "s"} on {enabledServers} server{enabledServers === 1 ? "" : "s"}, for every model without a rule of its own.
        </p>
      </div>
      {admin ? (
        <Button variant="ghost" size="icon-sm" aria-label="Delete Smart Auto-Routing rule" className="text-red-500 hover:text-red-500" onClick={() => setDeletingAuto(true)}>
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      ) : (
        <LockedBadge />
      )}
    </Card>
  );

  /** One saved rule as a card; `nested` = a row of a name's card (several rules, one per request type). */
  const renderRule = (r: Route, nested = false) => {                  const flow = flowFromRoute(r);
                  const changed = dirtyKeys.has(`route-${r.id}`);
                  const sentence = describeFlow(flow, byId);
                  const wakes = flow.kind === "direct" ? Boolean(flow.primary?.wake) || Boolean(flow.fallback?.wake) : flow.kind === "group" ? Boolean(flow.group?.members.some((s) => s.wake)) || Boolean(flow.fallback?.wake) : flow.race.some((s) => s.wake) || Boolean(flow.fallback?.wake);
                  return (
                    <motion.div key={r.id} layout initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}>
                      <Card className={`flex flex-wrap items-center gap-4 ${nested ? "rounded-none border-0 border-t border-border/60 bg-transparent px-4 py-3 shadow-none" : "p-4"} ${r.is_enabled ? "" : "opacity-60"}`} data-testid="rule-card">
                        <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${flow.kind === "race" ? "bg-violet-500/15 text-violet-500" : flow.kind === "group" ? "bg-purple-500/15 text-purple-500" : flow.kind === "balancer" ? "bg-teal-500/15 text-teal-500" : "bg-emerald-500/15 text-emerald-500"}`}>{flow.kind === "race" ? <Trophy className="h-4 w-4" /> : flow.kind === "group" ? <Boxes className="h-4 w-4" /> : flow.kind === "balancer" ? <Scale className="h-4 w-4" /> : <Waypoints className="h-4 w-4" />}</div>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            {!nested && <span className="break-all font-mono text-sm font-semibold">{r.public_model_name}</span>}
                            <Badge variant={flow.kind === "race" || flow.kind === "group" ? "violet" : "success"}>{flow.kind === "race" ? "race" : flow.kind === "group" ? `group · ${flow.group?.members.length ?? 0} servers` : flow.kind === "balancer" ? `load balancer · ${flow.race.length} backend${flow.race.length === 1 ? "" : "s"}` : flow.fallback ? "direct + fallback" : "direct"}</Badge>
                            {!nested && r.public_model_name === CATCH_ALL && <Badge variant="muted" title="Applies to every model without a rule of its own, before Smart Auto-Routing">catch-all · after exact rules</Badge>}
                            {changed && <Badge variant="warning">unsaved changes on the canvas</Badge>}
                            {flow.kind === "race" && <Badge variant="violet" title={RACE_STRATEGIES.find((o) => o.value === (r.race_strategy ?? "complete"))?.hint}>{(RACE_STRATEGIES.find((o) => o.value === (r.race_strategy ?? "complete"))?.label ?? "").split(" (")[0]}</Badge>}
                            {r.timeout_seconds ? (
                              <Badge variant="warning">
                                <Timer className="h-3 w-3" /> timeout {r.timeout_seconds}s
                              </Badge>
                            ) : null}
                            {wakes && (
                              <Badge variant="warning">
                                <Zap className="h-3 w-3" /> wake on demand
                              </Badge>
                            )}
                            {!r.is_enabled && <Badge variant="muted">disabled</Badge>}
                            {!nested && (
                              <Badge variant="muted" className="whitespace-nowrap" title="Workspace this rule is filed under (change it on the Visual builder)">
                                <GitBranch className="h-3 w-3" /> {workspaceOf(r)}
                              </Badge>
                            )}
                            <RuleScope flow={flow} byId={byId} />
                          </div>
                          <RuleSentence sentence={sentence} className="mt-1 text-muted-foreground" />
                        </div>
                        {canManage ? (
                          <div className="flex items-center gap-2">
                            <Switch checked={r.is_enabled} onCheckedChange={(v) => void toggleEnabled(r, v)} aria-label={`Toggle ${r.public_model_name}`} />
                            <Button variant="ghost" size="icon-sm" aria-label="Edit rule" onClick={() => editRule(flow)}>
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
                            <Button variant="ghost" size="icon-sm" aria-label="Delete rule" className="text-red-500 hover:text-red-500" onClick={() => setDeleting({ flow: flows.find((f) => f.key === flow.key) ?? flow, all: false })}>
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        ) : (
                          <LockedBadge />
                        )}
                      </Card>
                    </motion.div>
                  );
                  };
  /** Saved rules by (workspace, name), in the order of their first rule: a name with several rules is one card. */
  const ruleGroups = (list: Route[]): Route[][] => {
    const groups = new Map<string, Route[]>();
    for (const r of list) {
      const id = `${workspaceOf(r)}\u0000${r.public_model_name}`;
      groups.set(id, [...(groups.get(id) ?? []), r]);
    }
    // within a name: the rule for every other request type first, then by id
    return [...groups.values()].map((rules) => [...rules].sort((a, b) => Number(Boolean(a.applies_to?.length)) - Number(Boolean(b.applies_to?.length)) || a.id - b.id));
  };
  /** Rules in the order the engine evaluates them: exact model names first, a custom "*" catch-all after them. */
  const byPriority = (list: Route[]) => [...list].sort((a, b) => Number(a.public_model_name === CATCH_ALL) - Number(b.public_model_name === CATCH_ALL));
  /** The form edits direct and race rules; Group and Load Balancer rules are edited on the canvas. */
  const editRule = (flow: Flow) => {
    if (flow.kind !== "group" && flow.kind !== "balancer") return openBuilder(flow);
    setView("canvas");
    setActiveKey(flow.key);
  };
  /** Rules built on the canvas but not saved yet: listed too, so nothing built in any workspace goes missing. */
  const draftCards = (workspace: string | null) =>
    flowsInWorkspace(flows, workspace)
      .filter((f) => f.routeId === null && !f.standalone)
      .map((f) => {
        const compiled = compileFlow(f, byId);
        return (
          <motion.div key={f.key} layout initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}>
            <Card className="flex flex-wrap items-center gap-4 border-dashed border-amber-500/50 p-4" data-testid="draft-card">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-amber-500/15 text-amber-500">
                <Pencil className="h-4 w-4" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="break-all font-mono text-sm font-semibold">{f.model.trim() || "unnamed rule"}</span>
                  <Badge variant="warning">unsaved draft</Badge>
                  <Badge variant="muted" className="whitespace-nowrap">
                    <GitBranch className="h-3 w-3" /> {workspaceOf(f)}
                  </Badge>
                </div>
                <RuleSentence sentence={describeFlow(f, byId)} className="mt-1 text-muted-foreground" />
                {compiled.problems[0] && <p className="mt-1 text-xs text-amber-600 dark:text-amber-500">{compiled.problems[0]}</p>}
              </div>
              {canManage && (
                <div className="flex items-center gap-2">
                  <Button size="sm" onClick={() => void saveFlow(f)} disabled={!compiled.input || savingKey === f.key}>
                    {savingKey === f.key ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />} Save rule
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => editRule(f)}>
                    Open
                  </Button>
                </div>
              )}
            </Card>
          </motion.div>
        );
      });

  return (
    <div className="grid grid-cols-1 gap-6">
      <EndpointBanner exampleModel={allModels[0]} compact />

      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold tracking-tight">Model Routes</h1>
            {strict && strictFold && (
              <button
                type="button"
                className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border border-amber-500/50 bg-amber-500/10 px-2.5 py-0.5 text-xs font-medium text-amber-700 transition-colors hover:bg-amber-500/20 dark:text-amber-300"
                title="Show the strict-mode banner again"
                onClick={() => setStrictFold(null)}
                data-testid="strict-mode-badge"
              >
                <ShieldAlert className="h-3 w-3" aria-hidden /> Strict mode · {plural(unrouted.length, "model")} unreachable
              </button>
            )}
          </div>
          <p className="text-sm text-muted-foreground">Custom rules for specific model names: fallbacks, wake-on-demand and server races. Everything else is routed automatically.</p>
        </div>
        {canManage ? (
          <div className="flex flex-wrap items-center gap-2">
            {savable.length > 0 && (
              <Button variant="secondary" onClick={() => void saveAll()} disabled={savingAll} title="Save every complete, unsaved rule of every workspace">
                {savingAll ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />} Save all ({savable.length})
              </Button>
            )}
            <Button onClick={newRule} disabled={backends.length === 0 && !loading} title={backends.length === 0 ? "Add a backend server first" : undefined}>
              <Plus className="h-4 w-4" /> New Routing Rule
            </Button>
          </div>
        ) : (
          <LockedBadge />
        )}
      </div>

      {autoOn ? (
        <div role="status" className="flex flex-wrap items-start gap-3 rounded-xl border border-cyan-500/40 bg-cyan-500/10 p-4">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-cyan-500/20 text-cyan-500">
            <Sparkles className="h-4 w-4" />
          </div>
          <div className="min-w-0 flex-1 text-sm">
            <p>{AUTO_ROUTING_BANNER}</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {discoveredCount} discovered model{discoveredCount === 1 ? "" : "s"} across {enabledServers} server{liveBackends.length === 1 ? "" : "s"} · {routes.length} custom rule{routes.length === 1 ? "" : "s"}
            </p>
          </div>
        </div>
      ) : strictFold ? null : (
        <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-amber-500/50 bg-amber-500/10 px-3 py-2" data-testid="strict-routing-banner">
          <ShieldAlert className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden />
          <p className="min-w-0 flex-1 text-sm">
            <span className="font-medium">{STRICT_ROUTING_SUMMARY}</span>{" "}
            <span className="whitespace-nowrap text-xs text-muted-foreground" data-testid="strict-routing-counts">
              {plural(enabledRules, "enabled rule")} · {plural(unrouted.length, "model")} unreachable
            </span>
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="ghost" size="sm" aria-expanded={strictDetails} aria-controls={strictDetails ? "strict-routing-details" : undefined} onClick={() => setStrictDetails((d) => !d)}>
              Details <ChevronDown className={`h-3.5 w-3.5 transition-transform ${strictDetails ? "rotate-180" : ""}`} />
            </Button>
            {admin ? (
              <Button size="sm" onClick={() => void setSmartAutoRouting(true)} className="bg-amber-500 text-white hover:bg-amber-400">
                <Plus className="h-4 w-4" /> Restore Default Auto-Routing Rule
              </Button>
            ) : (
              <span className="text-xs text-muted-foreground">Ask an admin to restore it.</span>
            )}
            <Button variant="outline" size="sm" title="Fold this banner into a badge next to the heading" onClick={() => setStrictFold({ unreachable: unrouted.length })}>
              {admin ? "Keep strict mode" : "Collapse"}
            </Button>
          </div>
          {strictDetails && (
            <div id="strict-routing-details" className="grid basis-full gap-1 border-t border-amber-500/30 pt-2 text-xs" data-testid="strict-routing-details">
              <p className="text-sm">{STRICT_ROUTING_BANNER}</p>
              {unrouted.length ? (
                <p className="text-muted-foreground">
                  Unreachable: <span className="break-words font-mono text-foreground">{unrouted.slice(0, UNROUTED_SHOWN).join(", ")}</span>
                  {unrouted.length > UNROUTED_SHOWN && ` and ${unrouted.length - UNROUTED_SHOWN} more`}
                </p>
              ) : (
                <p className="text-muted-foreground">Every model your servers serve has a rule (or a * rule catches them).</p>
              )}
            </div>
          )}
        </div>
      )}

      <Tabs value={view} onValueChange={setView}>
        <TabsList>
          <TabsTrigger value="canvas">
            <LayoutGrid className="mr-1.5 h-3.5 w-3.5" /> Visual builder
          </TabsTrigger>
          <TabsTrigger value="cards">
            <List className="mr-1.5 h-3.5 w-3.5" /> Rule cards
          </TabsTrigger>
        </TabsList>

        <TabsContent value="canvas">
          {loading ? (
            <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading…
            </div>
          ) : (
            <LockedOverlay locked={!canManage} title="Model Routes are read-only for your account">
              <FlowCanvas
                flows={flows}
                dirtyKeys={dirtyKeys}
                activeKey={activeKey}
                backends={liveBackends}
                allModels={allModels}
                savingKey={savingKey}
                onChange={changeFlow}
                onActivate={setActiveKey}
                onSave={saveFlow}
                onDiscard={discardFlow}
                onDelete={(f, scope) => setDeleting({ flow: f, all: scope === "trigger" })}
                onSaveCards={saveCards}
                onOpenBuilder={(workspace) => openBuilder(workspace === DEFAULT_WORKSPACE ? null : newFlow({ workspace }))}
                onWorkspaceChange={trackWorkspace}
                onDeleteWorkspace={deleteWorkspace}
                autoRouting={autoRouting === null ? undefined : { enabled: autoRouting, models: discoveredCount, servers: enabledServers, onDelete: admin ? () => setDeletingAuto(true) : undefined }}
              />
            </LockedOverlay>
          )}
        </TabsContent>

        <TabsContent value="cards">
          {loading ? (
            <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading…
            </div>
          ) : routes.length === 0 && !flows.some((f) => f.routeId === null && !f.standalone) ? (
            <div className="grid gap-3">
            {autoOn && autoCard}
            <Card className="flex flex-col items-center gap-3 border-dashed p-10 text-center">
              <Waypoints className="h-8 w-8 text-muted-foreground" />
              <div className="text-sm text-muted-foreground">{autoOn ? "No custom rules. Every discovered model is already reachable at /v1 through smart auto-routing." : "No rules: with Smart Auto-Routing deleted, no model is routed yet."}</div>
              {canManage ? (
                <Button onClick={newRule} disabled={backends.length === 0}>
                  <Plus className="h-4 w-4" /> New Routing Rule
                </Button>
              ) : (
                <LockedBadge />
              )}
            </Card>
            </div>
          ) : (
            <div className="grid gap-3">
              <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Rule workspaces">
                <span className="mr-1 inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground" title="Workspaces & Flows">
                  <GitBranch className="h-3.5 w-3.5" aria-hidden /> Workspaces
                </span>
                {[null, ...listWorkspaces(routes)].map((name) => (
                  <button
                    key={name ?? ""}
                    type="button"
                    role="tab"
                    aria-selected={shownWorkspace === name}
                    title={name === null ? "Show the rules of every workspace" : `Show only the rules filed under “${name}”`}
                    className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${shownWorkspace === name ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground"}`}
                    onClick={() => setCardWorkspace(name)}
                  >
                    {name ?? "All Flows"} <span className="font-mono opacity-70">{flowsInWorkspace(routes, name).length}</span>
                  </button>
                ))}
              </div>
              <AnimatePresence initial={false}>
                {draftCards(shownWorkspace)}
                {ruleGroups(byPriority(flowsInWorkspace(routes, shownWorkspace))).map((group) =>
                  group.length === 1 ? (
                    renderRule(group[0])
                  ) : (
                    <motion.div key={`name-${group[0].id}`} layout initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}>
                      <Card className="overflow-hidden" data-testid="rule-name-card">
                        <div className="flex flex-wrap items-center gap-2 px-4 pt-3">
                          <span className="break-all font-mono text-sm font-semibold">{group[0].public_model_name}</span>
                          <Badge variant="info" title="One rule per request type: each request goes to the rule that handles its type, else the one for every other type">
                            {group.length} rules · one per request type
                          </Badge>
                          {group[0].public_model_name === CATCH_ALL && <Badge variant="muted" title="Applies to every model without a rule of its own, before Smart Auto-Routing">catch-all · after exact rules</Badge>}
                          <Badge variant="muted" className="whitespace-nowrap" title="Workspace these rules are filed under (change it on the Visual builder)">
                            <GitBranch className="h-3 w-3" /> {workspaceOf(group[0])}
                          </Badge>
                        </div>
                        <div className="mt-2 grid">{group.map((r) => renderRule(r, true))}</div>
                      </Card>
                    </motion.div>
                  ),
                )}
              </AnimatePresence>
              {/* the default rule is evaluated last, after every custom rule: listed last too */}
              {autoOn && (shownWorkspace === null || shownWorkspace === DEFAULT_WORKSPACE) && autoCard}
            </div>
          )}
        </TabsContent>
      </Tabs>

      <RuleBuilderModal
        open={builderOpen}
        onOpenChange={setBuilderOpen}
        initial={builderInitial}
        backends={liveBackends}
        allModels={allModels}
        workspaces={[...routes.map(workspaceOf), ...canvasWorkspace.all]}
        onSaved={(saved) => {
          toast({ title: builderInitial?.routeId ? `Updated rule for ${saved.public_model_name}` : `Created rule for ${saved.public_model_name}`, variant: "success" });
          if (builderInitial) discardFlow(builderInitial);
          void load();
          setActiveKey(`route-${saved.id}`);
        }}
      />
      <ConfirmDialog
        open={deletingAuto}
        onOpenChange={setDeletingAuto}
        title="Delete the Smart Auto-Routing rule?"
        description="RMT then routes only models that have an explicit rule; every other model gets a 404 (“not routed”). You can restore it any time from the banner on this page."
        confirmLabel="Delete rule"
        destructive
        onConfirm={async () => {
          await setSmartAutoRouting(false);
          setDeletingAuto(false);
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={deletingCards.length > 1 ? `Delete the ${deletingCards.length} rules for ${deleting?.flow.model ?? ""}?` : `Delete the rule for ${deleting?.flow.model ?? ""}${deleting?.flow.appliesTo?.length ? ` (${scopeLabel(deleting.flow.appliesTo)})` : ""}?`}
        description={
          deletingCards.length > 1
            ? `Every card of this trigger goes: ${deletingCards.map((c) => scopeLabel(c.appliesTo)).join("; ")}. Requests for this model fall back to smart auto-routing (or 404 if no server hosts it).`
            : cardsOf(flows, deleting?.flow ?? newFlow()).length > 1
              ? "Its request types go to the other rules of this name if one handles every other request type, else to smart auto-routing."
              : "Requests for this model fall back to smart auto-routing (or 404 if no server hosts it)."
        }
        confirmLabel="Delete"
        destructive
        onConfirm={() => remove()}
      />
    </div>
  );
}
