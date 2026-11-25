import { AnimatePresence, motion } from "framer-motion";
import { Activity, ArrowDownToLine, ArrowUpFromLine, Coins, Cpu, Gauge, Hash, KeyRound, Server, Tag, Timer, Users } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "@/auth";
import { EndpointBanner } from "@/components/EndpointBanner";
import { AnimatedNumber } from "@/components/KpiCard";
import { TopologyGraph } from "@/components/TopologyGraph";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { canManageBackends } from "@/lib/api";
import { modelLabel, type LiveEvent } from "@/lib/events";
import { cn, formatMs, formatNumber } from "@/lib/utils";
import { usePersistedToggle, useTopologyData } from "@/hooks/useTopologyData";

const EVENT_STYLE: Record<string, { label: string; variant: "info" | "success" | "warning" | "violet" | "destructive" | "muted" }> = {
  REQUEST_STARTED: { label: "request", variant: "info" },
  ROUTE_DECISION: { label: "route", variant: "violet" },
  REQUEST_QUEUED: { label: "queued", variant: "warning" },
  STREAM_STARTED: { label: "stream", variant: "info" },
  STREAM_FINISHED: { label: "stream end", variant: "muted" },
  REQUEST_COMPLETED: { label: "completed", variant: "success" },
  REQUEST_FAILED: { label: "failed", variant: "destructive" },
  FALLBACK: { label: "fallback", variant: "warning" },
  WAKING: { label: "waking", variant: "warning" },
  WOL_TRIGGERED: { label: "wol", variant: "warning" },
  RACE_STARTED: { label: "race", variant: "violet" },
  RACE_WINNER: { label: "winner", variant: "success" },
  RACE_CANCELLED: { label: "cancelled", variant: "destructive" },
  BACKEND_STATUS: { label: "status", variant: "muted" },
  MODELS_SYNCED: { label: "models", variant: "info" },
};

function who(e: LiveEvent): string {
  const parts: string[] = [];
  if (typeof e.api_key === "string" && e.api_key) parts.push(`key ${e.api_key}`);
  else if ("api_key_id" in e && e.api_key_id === null) parts.push("anonymous");
  if (typeof e.username === "string" && e.username) parts.push(e.username);
  return parts.length ? ` · ${parts.join(" / ")}` : "";
}

const count = (v: unknown): number => (typeof v === "number" ? v : 0);

/** "14 prompt + 22 completion = 36 tok" */
function tokenBreakdown(e: LiveEvent): string {
  const prompt = count(e.prompt_tokens);
  const completion = count(e.completion_tokens);
  const total = typeof e.total_tokens === "number" ? e.total_tokens : prompt + completion;
  return `${formatNumber(prompt)} prompt + ${formatNumber(completion)} completion = ${formatNumber(total)} tok`;
}

export function describe(e: LiveEvent): string {
  const backend = typeof e.backend === "string" ? e.backend : "";
  const requested = typeof e.requested_model === "string" ? e.requested_model : typeof e.model === "string" ? e.model : "";
  // Server-side events name the model that actually answers: "bonsai-2:27b (requested) ➔ gemma4:e4b" when a rule remaps it.
  const model = modelLabel(requested, typeof e.upstream_model === "string" ? e.upstream_model : null);
  switch (e.type) {
    case "ROUTE_DECISION":
      return `${model} @ ${backend}${who(e)}`;
    case "REQUEST_STARTED":
      return `${model} · ${String(e.endpoint ?? "chat")}${e.stream ? " (stream)" : ""}${who(e)}`;
    case "REQUEST_QUEUED":
      return `${model} waiting for ${backend} · #${String(e.position ?? "?")} in line · ${String(e.active ?? "?")}/${String(e.limit ?? "?")} busy${who(e)}`;
    case "STREAM_STARTED":
      return `${model} → ${backend}${who(e)}`;
    case "STREAM_FINISHED":
      return `${model} ← ${backend} · ${String(e.status_code)}`;
    case "REQUEST_COMPLETED":
      return `${model} → ${backend} · ${String(e.status_code)} · ${formatMs(typeof e.duration_ms === "number" ? e.duration_ms : null)} · ${tokenBreakdown(e)}${who(e)}`;
    case "REQUEST_FAILED":
      return `${model} · ${String(e.status_code)} ${String(e.message ?? "")}${who(e)}`;
    case "FALLBACK":
      return `${model} → ${backend} (${String(e.reason ?? "")})`;
    case "WAKING":
      return `${backend} ${e.hold ? "· holding request" : "· background"}`;
    case "WOL_TRIGGERED":
      return `${backend} via ${(e.methods as string[] | undefined)?.join(", ") ?? "—"}${e.ok ? "" : " (failed)"}`;
    case "RACE_STARTED":
      return `${model} · ${((e.candidates as unknown[]) ?? []).length} candidates`;
    case "RACE_WINNER":
      return `${backend} won ${model} · TTFT ${formatMs(typeof e.ttft_ms === "number" ? e.ttft_ms : null)}`;
    case "RACE_CANCELLED":
      return `${((e.backends as string[]) ?? []).join(", ")} cancelled`;
    case "BACKEND_STATUS":
      return `${backend}: ${String(e.previous_status)} → ${String(e.status)}`;
    case "MODELS_SYNCED":
      return `${backend}: discovered ${((e.models as string[]) ?? []).join(", ")}`;
    default:
      return e.type;
  }
}

function StatusBarItem({ icon: Icon, label, value, textValue, accent, hint, testId }: { icon: typeof Activity; label: string; value?: number; textValue?: string; accent: string; hint?: string; testId?: string }) {
  return (
    <div className="flex min-w-0 items-center gap-3 bg-card px-4 py-2.5" data-testid={testId}>
      <div className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg", accent)}>
        <Icon className="h-4 w-4" />
      </div>
      <div className="min-w-0">
        <div className="truncate text-[11px] uppercase tracking-wide text-muted-foreground">{label}</div>
        <div className="flex items-baseline gap-2">
          <span className="font-mono text-lg font-semibold tabular-nums leading-tight">{textValue !== undefined ? textValue : <AnimatedNumber value={value ?? 0} />}</span>
          {hint && <span className="truncate text-[11px] text-muted-foreground">{hint}</span>}
        </div>
      </div>
    </div>
  );
}

const ALL_USERS = "all";

export default function Dashboard() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const { realtime, admin, maxLanes, stats, apiKeys, users, backends, modelsByBackend, allModels, inFlight, streaming, online, sleeping, rpm, ttft, activeStreams, now, wakingIds, wake } = useTopologyData();
  const [showKeys, setShowKeys] = usePersistedToggle("rmt-topology-keys", false);
  const [showUsers, setShowUsers] = usePersistedToggle("rmt-topology-users", false);
  const [showTags, setShowTags] = usePersistedToggle("rmt-topology-tags", true);
  const [showHardware, setShowHardware] = usePersistedToggle("rmt-topology-hardware", true);
  const [userFilter, setUserFilter] = useState<string>(ALL_USERS);
  const recent = realtime.recent.slice(0, 8);
  const selectedUser = userFilter === ALL_USERS ? null : Number(userFilter);

  return (
    <div className="grid gap-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">{admin ? "Live topology" : "My live traffic"}</h1>
          <p className="text-sm text-muted-foreground">{admin ? "Incoming requests flow through the RMT Gateway to the server hosting the requested model." : "Your API keys' requests flowing through the RMT Gateway to the servers you may use."}</p>
        </div>
        <Badge variant={realtime.connected ? "success" : "muted"}>{realtime.connected ? "live" : "reconnecting…"}</Badge>
      </div>

      <EndpointBanner exampleModel={allModels[0]} />

      <div className="grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 lg:grid-cols-4" role="status" aria-label="Gateway status">
        <StatusBarItem icon={Hash} label="Total requests" value={realtime.totalRequests} accent="bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" hint="all-time" testId="stat-total-requests" />
        <StatusBarItem icon={Activity} label="Active streams" value={activeStreams} accent="bg-cyan-500/15 text-cyan-600 dark:text-cyan-400" hint={streaming.length ? streaming.map((s) => s.upstreamModel).slice(0, 2).join(", ") : undefined} testId="stat-active-streams" />
        <StatusBarItem icon={Gauge} label="Requests / min" value={rpm} accent="bg-violet-500/15 text-violet-600 dark:text-violet-400" hint={`${stats?.requests_last_5m ?? 0} in 5 min`} />
        <StatusBarItem icon={Server} label="Online backends" value={online} accent="bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" hint={`of ${backends.length}${sleeping ? ` · ${sleeping} sleeping` : ""}`} />
        <StatusBarItem icon={Timer} label="Avg TTFT" textValue={formatMs(ttft)} accent="bg-sky-500/15 text-sky-600 dark:text-sky-400" hint="first token" />
        <StatusBarItem icon={ArrowUpFromLine} label="Prompt tokens" textValue={formatNumber(realtime.totalPromptTokens)} accent="bg-cyan-500/15 text-cyan-600 dark:text-cyan-400" hint="input" testId="stat-prompt-tokens" />
        <StatusBarItem icon={ArrowDownToLine} label="Completion tokens" textValue={formatNumber(realtime.totalCompletionTokens)} accent="bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" hint="output" testId="stat-completion-tokens" />
        <StatusBarItem icon={Coins} label="Total tokens" textValue={formatNumber(realtime.totalTokens)} accent="bg-amber-500/15 text-amber-600 dark:text-amber-400" hint="prompt + completion" testId="stat-total-tokens" />
      </div>

      <div className="flex flex-wrap items-center gap-4 rounded-xl border border-border bg-card px-4 py-2 text-sm" aria-label="Topology toolbar">
        <label className="flex items-center gap-2">
          <Switch checked={showKeys} onCheckedChange={setShowKeys} aria-label="Show API Keys" />
          <KeyRound className="h-4 w-4 text-muted-foreground" /> Show API Keys
        </label>
        <label className="flex items-center gap-2">
          <Switch checked={showTags} onCheckedChange={setShowTags} aria-label="Show Cable Labels" />
          <Tag className="h-4 w-4 text-muted-foreground" /> Show Cable Labels
        </label>
        <label className="flex items-center gap-2">
          <Switch checked={showHardware} onCheckedChange={setShowHardware} aria-label="Show Hardware Metrics" />
          <Cpu className="h-4 w-4 text-muted-foreground" /> Show Hardware Metrics
        </label>
        {admin && (
          <>
            <label className="flex items-center gap-2">
              <Switch checked={showUsers} onCheckedChange={setShowUsers} aria-label="Show Users" />
              <Users className="h-4 w-4 text-muted-foreground" /> Show All Users
            </label>
            {users.length > 0 && (
              <div className="flex items-center gap-2">
                <span className="text-xs text-muted-foreground">Filter by user</span>
                <Select value={userFilter} onValueChange={setUserFilter}>
                  <SelectTrigger className="h-8 w-44" aria-label="Filter by user">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={ALL_USERS}>All users</SelectItem>
                    {users.map((u) => (
                      <SelectItem key={u.id} value={String(u.id)}>
                        {u.username}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </>
        )}
        <span className="ml-auto text-xs text-muted-foreground">
          {inFlight.length ? `${inFlight.length} request${inFlight.length === 1 ? "" : "s"} in flight · ${streaming.length} streaming` : "idle"} · {apiKeys.length} active key{apiKeys.length === 1 ? "" : "s"}
        </span>
      </div>

      <TopologyGraph
        backends={backends}
        modelsByBackend={modelsByBackend}
        totalModels={allModels.length}
        edges={realtime.edges}
        inFlight={inFlight}
        now={now}
        activeStreams={activeStreams}
        rpm={rpm}
        totalRequests={realtime.totalRequests}
        totalTokens={realtime.totalTokens}
        promptTokens={realtime.totalPromptTokens}
        completionTokens={realtime.totalCompletionTokens}
        requestsByBackend={realtime.requestsByBackend}
        mode={realtime.lastRoutingMode}
        apiKeys={apiKeys}
        keysSeen={realtime.keysSeen}
        users={users}
        usersSeen={realtime.usersSeen}
        anonymousRequests={realtime.anonymousRequests}
        showKeys={showKeys}
        showUsers={admin && showUsers}
        userFilter={admin ? selectedUser : null}
        wakingIds={wakingIds}
        maxLanes={maxLanes}
        showTags={showTags}
        showHardware={showHardware}
        hardware={realtime.hardware}
        onWake={(b) => void wake(b)}
        onConfigure={canManageBackends(user) ? (b) => navigate("/backends", { state: { edit: b.id } }) : undefined}
      />

      <div className="rounded-xl border border-border bg-card">
        <div className="flex items-center justify-between border-b border-border px-4 py-2">
          <span className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Activity</span>
          <span className="text-[11px] text-muted-foreground">changes only · no periodic noise</span>
        </div>
        {recent.length === 0 ? (
          <div className="px-4 py-3 text-sm text-muted-foreground">
            Quiet. Send a request to <code className="font-mono">/v1/chat/completions</code> to see the graph light up.
          </div>
        ) : (
          <ul className="grid gap-1 px-4 py-2">
            <AnimatePresence initial={false}>
              {recent.map((e, i) => {
                const style = EVENT_STYLE[e.type] ?? { label: e.type.toLowerCase(), variant: "muted" as const };
                return (
                  <motion.li key={`${e.ts}-${e.type}-${i}`} initial={{ opacity: 0, x: -8 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0 }} className="flex items-center gap-3 text-sm">
                    <span className="w-20 shrink-0 font-mono text-[11px] text-muted-foreground">{new Date(e.ts * 1000).toLocaleTimeString()}</span>
                    <Badge variant={style.variant} className="w-24 justify-center font-mono text-[10px] uppercase">
                      {style.label}
                    </Badge>
                    <span className="truncate text-muted-foreground">{describe(e)}</span>
                  </motion.li>
                );
              })}
            </AnimatePresence>
          </ul>
        )}
      </div>
    </div>
  );
}
