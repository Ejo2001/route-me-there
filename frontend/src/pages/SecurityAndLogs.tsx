import { Check, ChevronDown, ChevronRight, Copy, KeyRound, Loader2, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useAuth } from "@/auth";
import { aclSummary, isAllAcl, LimitInput, type AclOption } from "@/components/AclEditor";
import { ChipPicker } from "@/components/ChipPicker";
import { aclModelOptions, NO_SERVERS_HINT, pruneAllowedModels } from "@/lib/acl";
import { FieldHint, FormSection, problemFor, SubmitBlockers, type FormProblem } from "@/components/FormHints";
import { TokenSplit } from "@/components/TokenSplit";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EndpointBanner } from "@/components/EndpointBanner";
import { LockedBadge } from "@/components/LockedOverlay";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/components/ui/toast";
import {
  adminKeyLock,
  allKnownModels,
  api,
  ApiError,
  canCreateKeys,
  endpointUrls,
  EXPIRY_PRESETS,
  expiryFromPreset,
  isAdmin,
  type ApiKey,
  type ApiKeyCreated,
  type ApiKeyInput,
  type ApiKeyPatch,
  type Backend,
  type GatewaySettings,
  type RequestLogEntry,
  type Route,
  type UserWithUsage,
} from "@/lib/api";
import { ModelRemap } from "@/components/ModelRemap";
import { endpointIcon, endpointLabel } from "@/lib/media";
import { SpeechSessionTable } from "@/components/SpeechSessionTable";
import { sourceLabel } from "@/lib/emulation";
import { cn, copyToClipboard, formatDateTime, formatMs, formatNumber, formatTokens, timeAgo } from "@/lib/utils";
import { useRealtime } from "@/realtime";

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={async () => {
        if (await copyToClipboard(text)) {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }
      }}
    >
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
      {copied ? "Copied" : label}
    </Button>
  );
}

function CodeBlock({ code, title }: { code: string; title: string }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <div className="flex items-center justify-between border-b border-border bg-muted/40 px-3 py-1.5 text-xs font-medium">
        <span>{title}</span>
        <CopyButton text={code} />
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-xs leading-relaxed scrollbar-thin">{code}</pre>
    </div>
  );
}

const ROUTING_LABEL: Record<string, { label: string; variant: "success" | "warning" | "violet" | "muted" | "info" }> = {
  auto: { label: "Auto", variant: "info" },
  primary: { label: "Primary", variant: "success" },
  fallback: { label: "Fallback", variant: "warning" },
  race: { label: "Race Winner", variant: "violet" },
};

const ALL = "all";

// ------------------------------------------------------------------ key modal
export const EMPTY_KEY: ApiKeyInput = {
  name: "",
  is_active: true,
  allowed_models: ["*"],
  allowed_backends: ["*"],
  max_uses: null,
  rate_limit_rpm: null,
  rate_limit_rpd: null,
  token_limit_day: null,
  token_limit_month: null,
  expires_at: null,
  user_id: null,
};

const CUSTOM_EXPIRY = "Custom";

function toLocalInput(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** Every reason the key form cannot be submitted (empty list = valid). */
export function keyFormProblems(form: ApiKeyInput, now: number = Date.now()): FormProblem[] {
  const problems: FormProblem[] = [];
  if (!form.name.trim()) problems.push({ field: "name", message: "Enter a name for the key" });
  if (!isAllAcl(form.allowed_models) && form.allowed_models.length === 0) problems.push({ field: "allowed_models", message: "No model selected: pick at least one model or choose All models" });
  if (!isAllAcl(form.allowed_backends) && form.allowed_backends.length === 0) problems.push({ field: "allowed_backends", message: "No server selected: pick at least one server or choose All servers" });
  if (form.expires_at && new Date(form.expires_at).getTime() <= now) problems.push({ field: "expires_at", message: "The expiry date is in the past" });
  return problems;
}

export function KeyModal({
  open,
  onOpenChange,
  existing,
  backends,
  models,
  routes = [],
  users,
  admin,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  existing: ApiKey | null;
  backends: Backend[];
  models: string[];
  routes?: Route[];
  users: UserWithUsage[];
  admin: boolean;
  onSaved: (created: ApiKeyCreated | null) => void;
}) {
  const [form, setForm] = useState<ApiKeyInput>(EMPTY_KEY);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [preset, setPreset] = useState<string>("Never");
  useEffect(() => {
    if (open) {
      setForm(
        existing
          ? {
              name: existing.name,
              is_active: existing.is_active,
              allowed_models: existing.allowed_models,
              allowed_backends: existing.allowed_backends,
              max_uses: existing.max_uses,
              rate_limit_rpm: existing.rate_limit_rpm,
              rate_limit_rpd: existing.rate_limit_rpd,
              token_limit_day: existing.token_limit_day,
              token_limit_month: existing.token_limit_month,
              expires_at: existing.expires_at,
              user_id: existing.user_id,
            }
          : EMPTY_KEY,
      );
      setPreset(existing?.expires_at ? CUSTOM_EXPIRY : "Never");
      setError(null);
    }
  }, [open, existing]);
  const set = <K extends keyof ApiKeyInput>(k: K, v: ApiKeyInput[K]) => setForm((f) => ({ ...f, [k]: v }));
  const fullAccess = isAllAcl(form.allowed_models) && isAllAcl(form.allowed_backends);
  // A standard user's own key that an admin limited: the server only accepts edits that stay within those limits.
  const lock = !admin && existing ? adminKeyLock(existing) : { paused: false, bound: false };
  const backendOptions: AclOption[] = backends.map((b) => ({ value: String(b.id), label: b.name, hint: b.provider_type }));
  // "Models" follows "Servers": only what the selected servers host or custom routes send there.
  const modelOptions: AclOption[] = aclModelOptions(form.allowed_backends, backends, routes, models);
  const noServers = !isAllAcl(form.allowed_backends) && form.allowed_backends.length === 0;
  const setServers = (next: string[]) => setForm((f) => ({ ...f, allowed_backends: next, allowed_models: pruneAllowedModels(f.allowed_models, next, backends, routes, models) }));
  // An expired key being edited may keep its past date (that is how it is extended or left alone).
  const problems = keyFormProblems(form).filter((p) => !(p.field === "expires_at" && existing?.expires_at === form.expires_at));

  const submit = async () => {
    if (problems.length) return;
    setError(null);
    setSaving(true);
    try {
      if (existing) {
        const patch: ApiKeyPatch = { ...form };
        delete (patch as Partial<ApiKeyInput>).user_id;
        await api.keys.update(existing.id, patch);
        onSaved(null);
      } else {
        onSaved(await api.keys.create({ ...form, name: form.name.trim(), user_id: admin ? form.user_id ?? null : null }));
      }
      if (existing) onOpenChange(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save key");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{existing ? `Edit API key "${existing.name}"` : "Create API key"}</DialogTitle>
          <DialogDescription>Only a SHA-256 hash is stored. Permissions, limits and expiry are enforced on every /v1 request.</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-4"
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <FormSection step={1} title="Key" description="A label you will recognise in the logs and on the topology.">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid content-start gap-1.5">
                <Label htmlFor="k-name">Name</Label>
                <Input id="k-name" value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="ci-pipeline" autoFocus aria-invalid={Boolean(problemFor(problems, "name"))} />
                <FieldHint message={problemFor(problems, "name")} />
              </div>
              <div className="grid content-start gap-1.5">
                <Label htmlFor="k-enabled">Enabled</Label>
                <div className="flex h-9 items-center gap-2.5">
                  <Switch id="k-enabled" checked={form.is_active} onCheckedChange={(v) => set("is_active", v)} aria-label="Enabled" disabled={lock.paused} />
                  <span className="text-sm text-muted-foreground">{form.is_active ? "key accepts requests" : lock.paused ? "paused by an admin" : "key is paused"}</span>
                </div>
              </div>
              {admin && !existing && users.length > 1 && (
                <div className="grid content-start gap-1.5 sm:col-span-2">
                  <Label>Owner</Label>
                  <Select value={form.user_id === null || form.user_id === undefined ? "me" : String(form.user_id)} onValueChange={(v) => set("user_id", v === "me" ? null : Number(v))}>
                    <SelectTrigger aria-label="Owner" className="sm:w-72">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="me">Me (admin)</SelectItem>
                      {users
                        .filter((u) => u.role !== "admin")
                        .map((u) => (
                          <SelectItem key={u.id} value={String(u.id)}>
                            {u.username}
                          </SelectItem>
                        ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs text-muted-foreground">Keys owned by a user inherit that user's access and quotas on top of the key's own.</p>
                </div>
              )}
            </div>
          </FormSection>

          <FormSection step={2} title="Model & server permissions" description="Click chips to choose what this key may use. Discovered models are listed automatically.">
            <div className="mb-3">
              <Badge variant={fullAccess ? "success" : "warning"} data-testid="key-scope">
                {fullAccess ? "Full access · all permitted models & servers" : "Custom ACL · only the selected models and servers"}
              </Badge>
            </div>
            <div className="grid gap-5 lg:grid-cols-2">
              <div className="grid content-start gap-1.5">
                <ChipPicker label="Allowed servers" allLabel="All servers" options={backendOptions} value={form.allowed_backends} onChange={setServers} emptyHint="No servers configured yet." testId="key-acl-backends" />
                <FieldHint message={problemFor(problems, "allowed_backends")} />
              </div>
              <div className="grid content-start gap-1.5">
                <ChipPicker label="Allowed models" allLabel="All models" options={modelOptions} value={form.allowed_models} onChange={(v) => set("allowed_models", v)} allowCustom customPlaceholder="model name or alias not listed" emptyHint={noServers ? NO_SERVERS_HINT : "No models discovered yet; add a name below."} testId="key-acl-models" />
                <FieldHint message={problemFor(problems, "allowed_models")} />
              </div>
            </div>
          </FormSection>

          <FormSection step={3} title="Limits" description="Empty = unlimited. Going over a limit returns HTTP 429.">
            {lock.bound && (
              <p role="note" className="mb-3 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
                An admin set limits on this key. You can lower them, bring the expiry forward or remove models and servers, but not raise, remove or extend what the admin set.
              </p>
            )}
            <div className="grid gap-4 sm:grid-cols-3">
              <LimitInput id="k-rpm" label="Requests / min" value={form.rate_limit_rpm} onChange={(v) => set("rate_limit_rpm", v)} />
              <LimitInput id="k-rpd" label="Requests / day" value={form.rate_limit_rpd} onChange={(v) => set("rate_limit_rpd", v)} />
              <LimitInput id="k-max-uses" label="Max total uses" value={form.max_uses} onChange={(v) => set("max_uses", v)} hint="lifetime requests" />
              <LimitInput id="k-tday" label="Tokens / day" value={form.token_limit_day} onChange={(v) => set("token_limit_day", v)} hint="prompt + completion" />
              <LimitInput id="k-tmonth" label="Tokens / month" value={form.token_limit_month} onChange={(v) => set("token_limit_month", v)} hint="prompt + completion" />
            </div>
          </FormSection>

          <FormSection step={4} title="Expiry" description="After this moment the key is rejected with 401.">
            <div className="grid gap-3">
              <div className="flex flex-wrap gap-1.5" role="group" aria-label="Expiry presets">
                {[...EXPIRY_PRESETS.map((p) => p.label), CUSTOM_EXPIRY].map((name) => (
                  <button
                    key={name}
                    type="button"
                    aria-pressed={preset === name}
                    onClick={() => {
                      setPreset(name);
                      const hours = EXPIRY_PRESETS.find((p) => p.label === name);
                      if (hours) set("expires_at", expiryFromPreset(hours.hours));
                      else if (!form.expires_at) set("expires_at", expiryFromPreset(24 * 7));
                    }}
                    className={cn("rounded-full border px-3.5 py-1.5 text-xs font-medium transition-colors", preset === name ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "border-border text-muted-foreground hover:text-foreground")}
                  >
                    {name}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-3">
                {preset !== "Never" && (
                  <Input
                    id="k-expires"
                    type="datetime-local"
                    aria-label="Expiry date"
                    className="w-60 font-mono text-sm"
                    value={toLocalInput(form.expires_at)}
                    onChange={(e) => {
                      setPreset(CUSTOM_EXPIRY);
                      set("expires_at", e.target.value ? new Date(e.target.value).toISOString() : null);
                    }}
                  />
                )}
                <span className="text-sm text-muted-foreground" data-testid="expiry-summary">
                  {form.expires_at ? `Expires ${formatDateTime(form.expires_at)}` : "Never expires"}
                </span>
              </div>
              <FieldHint message={problemFor(problems, "expires_at")} />
            </div>
          </FormSection>

          {error && (
            <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500">
              {error}
            </div>
          )}
          <DialogFooter className="items-end gap-3 sm:justify-between">
            <SubmitBlockers problems={problems} className="mr-auto" />
            <div className="ml-auto flex shrink-0 gap-2">
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
                Cancel
              </Button>
              <Button type="submit" disabled={saving || problems.length > 0}>
                {saving && <Loader2 className="h-4 w-4 animate-spin" />} {existing ? "Save changes" : "Create key"}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Latest caller address of a key plus a "+N IPs" badge that reveals every address that used it. */
export function ClientIps({ apiKey }: { apiKey: Pick<ApiKey, "last_ip" | "recent_ips" | "name"> }) {
  const [open, setOpen] = useState(false);
  const ips = apiKey.recent_ips ?? [];
  const latest = apiKey.last_ip ?? ips[0]?.ip ?? null;
  if (!latest) return <span className="text-xs text-muted-foreground">—</span>;
  const others = ips.filter((e) => e.ip !== latest);
  return (
    <div className="grid gap-1" data-testid="client-ips">
      <div className="flex items-center gap-1.5">
        <code className="font-mono text-xs">{latest}</code>
        {others.length > 0 && (
          <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-label={`Show all IPs that used ${apiKey.name}`} title={ips.map((e) => e.ip).join("\n")} className="rounded-full border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] font-semibold text-cyan-600 hover:bg-cyan-500/20 dark:text-cyan-400">
            +{others.length} IP{others.length === 1 ? "" : "s"}
          </button>
        )}
      </div>
      {open && (
        <ul className="grid gap-0.5 rounded-md border border-border bg-background/60 p-1.5">
          {ips.map((e) => (
            <li key={e.ip} className="flex items-baseline justify-between gap-3 text-[11px]">
              <code className="font-mono">{e.ip}</code>
              <span className="text-muted-foreground">{timeAgo(e.last_seen)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ page
export default function SecurityAndLogs() {
  const { toast } = useToast();
  const { user } = useAuth();
  const admin = isAdmin(user);
  const mayCreate = canCreateKeys(user);
  const realtime = useRealtime();
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [backends, setBackends] = useState<Backend[]>([]);
  const [routes, setRoutes] = useState<Route[]>([]);
  const [users, setUsers] = useState<UserWithUsage[]>([]);
  const [gateway, setGateway] = useState<GatewaySettings | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ApiKey | null>(null);
  const [created, setCreated] = useState<ApiKeyCreated | null>(null);
  const [deleting, setDeleting] = useState<ApiKey | null>(null);

  const [logs, setLogs] = useState<RequestLogEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [logsLoading, setLogsLoading] = useState(false);
  const [filterModel, setFilterModel] = useState("");
  const [filterMode, setFilterMode] = useState(ALL);
  const [filterStatus, setFilterStatus] = useState("");
  const [filterKey, setFilterKey] = useState(ALL);
  const [filterUser, setFilterUser] = useState(ALL);
  const [filterBackend, setFilterBackend] = useState(ALL);
  const [filterSource, setFilterSource] = useState(ALL);
  const [onlyContent, setOnlyContent] = useState(false);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [autoRefresh, setAutoRefresh] = useState(true);

  const loadKeys = useCallback(async () => {
    try {
      const [k, b, g, r] = await Promise.all([api.keys.list(), api.backends.list(), api.gateway.get(), api.routes.list().catch(() => [] as Route[])]);
      setKeys(k);
      setBackends(b);
      setRoutes(r);
      setGateway(g);
      if (admin) setUsers(await api.users.list());
    } catch (err) {
      toast({ title: "Failed to load API keys", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  }, [toast, admin]);

  const loadLogs = useCallback(async () => {
    setLogsLoading(true);
    try {
      const page = await api.logs.list({
        model: filterModel.trim() || undefined,
        routing_mode: filterMode === ALL ? undefined : filterMode,
        status_code: filterStatus ? Number(filterStatus) : undefined,
        api_key_id: filterKey === ALL ? undefined : Number(filterKey),
        user_id: filterUser === ALL ? undefined : Number(filterUser),
        backend_id: filterBackend === ALL ? undefined : Number(filterBackend),
        has_content: onlyContent ? true : undefined,
        source: filterSource === ALL ? undefined : filterSource,
        limit: 100,
      });
      setLogs(page.items);
      setTotal(page.total);
    } catch {
      /* transient */
    } finally {
      setLogsLoading(false);
    }
  }, [filterModel, filterMode, filterStatus, filterKey, filterUser, filterBackend, filterSource, onlyContent]);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);
  useEffect(() => {
    void loadLogs();
  }, [loadLogs]);
  useEffect(() => {
    if (!autoRefresh) return;
    const timer = setInterval(() => void loadLogs(), 5000);
    return () => clearInterval(timer);
  }, [autoRefresh, loadLogs]);
  useEffect(() => {
    if (autoRefresh) void loadLogs();
    // refresh when the live stream reports a finished request
  }, [realtime.requestsWindow.length, autoRefresh, loadLogs]);

  const models = useMemo(() => allKnownModels(backends, routes), [backends, routes]);
  const backendOptions: AclOption[] = useMemo(() => backends.map((b) => ({ value: String(b.id), label: b.name })), [backends]);
  const modelOptions: AclOption[] = useMemo(() => models.map((m) => ({ value: m, label: m })), [models]);
  const urls = useMemo(() => endpointUrls(gateway), [gateway]);
  const origin = useMemo(() => window.location.origin, []);
  const prometheusConfig = `scrape_configs:
  - job_name: "rmt"
    scheme: ${origin.startsWith("https") ? "https" : "http"}
    metrics_path: /metrics${origin.startsWith("https") ? "\n    tls_config:\n      insecure_skip_verify: true  # self-signed certificate" : ""}
    static_configs:
      - targets: ["${window.location.host}"]`;
  const zabbixUrl = `${origin}/api/v1/status/summary`;
  const curlExample = `curl ${urls.primaryTls ? "-k " : ""}${urls.primaryUrl}/chat/completions \\
  -H "Authorization: Bearer rmt-sk-..." \\
  -H "Content-Type: application/json" \\
  -d '{"model": "${models[0] ?? "llama-3-70b"}", "messages": [{"role": "user", "content": "Hello"}], "stream": true}'`;

  const toggleKey = async (k: ApiKey, active: boolean) => {
    try {
      await api.keys.update(k.id, { is_active: active });
      await loadKeys();
    } catch (err) {
      toast({ title: `Could not update ${k.name}`, description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  };

  const removeKey = async () => {
    if (!deleting) return;
    const target = deleting;
    try {
      await api.keys.remove(target.id);
      // Gone for good: drop the row right away instead of waiting for the next refresh.
      setKeys((list) => list.filter((k) => k.id !== target.id));
      toast({ title: `Deleted API key ${target.name}`, variant: "success" });
      setDeleting(null);
      void loadKeys();
    } catch (err) {
      toast({ title: "Delete failed", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  };

  const toggleExpanded = (id: number) =>
    setExpanded((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const scopeOf = (k: ApiKey) => (k.full_access ? "Full access" : `${aclSummary(k.allowed_models, modelOptions, "models")} · ${aclSummary(k.allowed_backends, backendOptions, "servers")}`);
  const limitsOf = (k: ApiKey) => {
    const parts: string[] = [];
    if (k.rate_limit_rpm) parts.push(`${k.rate_limit_rpm}/min`);
    if (k.rate_limit_rpd) parts.push(`${k.rate_limit_rpd}/day`);
    if (k.token_limit_day) parts.push(`${formatNumber(k.token_limit_day)} tok/day`);
    if (k.token_limit_month) parts.push(`${formatNumber(k.token_limit_month)} tok/mo`);
    return parts.length ? parts.join(" · ") : "unlimited";
  };

  return (
    <div className="grid grid-cols-1 gap-6">
      <EndpointBanner exampleModel={models[0]} />

      <div>
        <h1 className="text-xl font-semibold tracking-tight">{admin ? "API keys & monitoring" : "My API keys & logs"}</h1>
        <p className="text-sm text-muted-foreground">{admin ? "Client credentials for the OpenAI-compatible gateway, scrape endpoints and the live request log." : "Your client credentials and your own request history."}</p>
      </div>

      <Tabs defaultValue="keys">
        <TabsList>
          <TabsTrigger value="keys">API Keys</TabsTrigger>
          <TabsTrigger value="logs">Request Logs</TabsTrigger>
          {admin && <TabsTrigger value="monitoring">Monitoring</TabsTrigger>}
        </TabsList>

        <TabsContent value="keys">
          <Card>
            <CardHeader className="flex flex-row items-start justify-between gap-3">
              <div>
                <CardTitle className="text-base">Client API keys</CardTitle>
                <CardDescription>Only a SHA-256 hash is stored. The full key is shown once at creation. Use the Enabled switch to pause a key; the trash button revokes it by deleting it permanently.</CardDescription>
              </div>
              {mayCreate ? (
                <Button
                  onClick={() => {
                    setEditing(null);
                    setCreated(null);
                    setModalOpen(true);
                  }}
                >
                  <Plus className="h-4 w-4" /> New key
                </Button>
              ) : (
                <LockedBadge />
              )}
            </CardHeader>
            <CardContent className="overflow-x-auto">
              {keys.length === 0 ? (
                <div className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">No API keys yet.</div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Name</TableHead>
                      {admin && <TableHead>Owner</TableHead>}
                      <TableHead>Key</TableHead>
                      <TableHead>Scope</TableHead>
                      <TableHead>Uses</TableHead>
                      <TableHead>Limits</TableHead>
                      <TableHead>Tokens today</TableHead>
                      <TableHead>Tokens (all-time)</TableHead>
                      <TableHead className="whitespace-nowrap uppercase">Client IPs</TableHead>
                      <TableHead>Expires</TableHead>
                      <TableHead>Last used</TableHead>
                      <TableHead>Enabled</TableHead>
                      <TableHead />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {keys.map((k) => (
                      <TableRow key={k.id} className={cn(!k.is_active && "opacity-60")} data-testid="key-row">
                        <TableCell className="font-medium">{k.name}</TableCell>
                        {admin && <TableCell className="text-sm text-muted-foreground">{k.username ?? "—"}</TableCell>}
                        <TableCell className="font-mono text-xs">{k.display_key}</TableCell>
                        <TableCell className="text-xs">{k.full_access ? <Badge variant="success">Full access</Badge> : <Badge variant="warning" title={scopeOf(k)}>Custom ACL</Badge>}</TableCell>
                        <TableCell className="font-mono text-xs">
                          {k.uses_count}
                          {k.max_uses ? ` / ${k.max_uses}` : ""}
                        </TableCell>
                        <TableCell className="text-xs text-muted-foreground">{limitsOf(k)}</TableCell>
                        <TableCell className="font-mono text-xs">
                          {formatNumber(k.tokens_last_day)}
                          {k.token_limit_day ? <span className="text-muted-foreground"> / {formatNumber(k.token_limit_day)}</span> : null}
                        </TableCell>
                        <TableCell>
                          <TokenSplit prompt={k.prompt_tokens_total ?? 0} completion={k.completion_tokens_total ?? 0} total={k.tokens_total ?? 0} />
                        </TableCell>
                        <TableCell>
                          <ClientIps apiKey={k} />
                        </TableCell>
                        <TableCell className="text-xs">
                          {k.expires_at ? <Badge variant={k.expired ? "destructive" : "muted"}>{k.expired ? "expired" : formatDateTime(k.expires_at)}</Badge> : <span className="text-muted-foreground">never</span>}
                        </TableCell>
                        <TableCell className="text-sm text-muted-foreground">{timeAgo(k.last_used_at)}</TableCell>
                        <TableCell>
                          <Switch
                            checked={k.is_active}
                            onCheckedChange={(v) => void toggleKey(k, v)}
                            aria-label={`Toggle ${k.name}`}
                            disabled={!admin && adminKeyLock(k).paused}
                            title={!admin && adminKeyLock(k).paused ? "Paused by an admin: only an admin can enable it" : undefined}
                          />
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="flex justify-end gap-1">
                            <Button
                              variant="ghost"
                              size="icon-sm"
                              aria-label={`Edit ${k.name}`}
                              onClick={() => {
                                setEditing(k);
                                setCreated(null);
                                setModalOpen(true);
                              }}
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
                            <Button variant="ghost" size="icon-sm" className="text-red-500 hover:bg-red-500/10 hover:text-red-500" aria-label={`Delete ${k.name}`} title="Delete / revoke permanently" onClick={() => setDeleting(k)}>
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        {admin && (
          <TabsContent value="monitoring">
            <div className="grid gap-4 lg:grid-cols-2">
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Prometheus</CardTitle>
                  <CardDescription>Scrape configuration for the <code className="font-mono">/metrics</code> endpoint (admin port).</CardDescription>
                </CardHeader>
                <CardContent>
                  <CodeBlock title="prometheus.yml" code={prometheusConfig} />
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Zabbix HTTP agent</CardTitle>
                  <CardDescription>Structured JSON summary. Authenticate with a client API key (Bearer) or admin session.</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-3">
                  <CodeBlock title="HTTP agent URL" code={zabbixUrl} />
                  <CodeBlock title="Kubernetes probes" code={`liveness:  GET ${origin}/healthz\nreadiness: GET ${origin}/readyz`} />
                </CardContent>
              </Card>
              <Card className="lg:col-span-2">
                <CardHeader>
                  <CardTitle className="text-base">Client usage</CardTitle>
                  <CardDescription>Point any OpenAI SDK at <code className="font-mono">{urls.primaryUrl}</code>.</CardDescription>
                </CardHeader>
                <CardContent>
                  <CodeBlock title="curl" code={curlExample} />
                </CardContent>
              </Card>
            </div>
          </TabsContent>
        )}

        <TabsContent value="logs">
          <Card>
            <CardHeader className="gap-3">
              <div className="flex flex-wrap items-end gap-3">
                <div className="grid gap-1.5">
                  <Label htmlFor="f-model">Model</Label>
                  <Input id="f-model" value={filterModel} onChange={(e) => setFilterModel(e.target.value)} placeholder="any" className="w-40 font-mono" />
                </div>
                <div className="grid gap-1.5">
                  <Label>Server</Label>
                  <Select value={filterBackend} onValueChange={setFilterBackend}>
                    <SelectTrigger className="w-40" aria-label="Server filter">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL}>All servers</SelectItem>
                      {backends.map((b) => (
                        <SelectItem key={b.id} value={String(b.id)}>
                          {b.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="grid gap-1.5">
                  <Label>API key</Label>
                  <Select value={filterKey} onValueChange={setFilterKey}>
                    <SelectTrigger className="w-40" aria-label="API key filter">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL}>All keys</SelectItem>
                      {keys.map((k) => (
                        <SelectItem key={k.id} value={String(k.id)}>
                          {k.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                {admin && (
                  <div className="grid gap-1.5">
                    <Label>User</Label>
                    <Select value={filterUser} onValueChange={setFilterUser}>
                      <SelectTrigger className="w-36" aria-label="User filter">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={ALL}>All users</SelectItem>
                        {users.map((u) => (
                          <SelectItem key={u.id} value={String(u.id)}>
                            {u.username}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                )}
                <div className="grid gap-1.5">
                  <Label>Routing</Label>
                  <Select value={filterMode} onValueChange={setFilterMode}>
                    <SelectTrigger className="w-36" aria-label="Routing mode filter">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL}>All</SelectItem>
                      <SelectItem value="auto">Auto</SelectItem>
                      <SelectItem value="primary">Primary</SelectItem>
                      <SelectItem value="fallback">Fallback</SelectItem>
                      <SelectItem value="race">Race Winner</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="grid gap-1.5">
                  <Label>Source</Label>
                  <Select value={filterSource} onValueChange={setFilterSource}>
                    <SelectTrigger className="w-36" aria-label="Source filter">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL}>All</SelectItem>
                      <SelectItem value="v1">OpenAI API (/v1)</SelectItem>
                      <SelectItem value="ollama">Ollama emulation</SelectItem>
                      <SelectItem value="wyoming">Wyoming emulation</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="f-status">Status</Label>
                  <Input id="f-status" value={filterStatus} onChange={(e) => setFilterStatus(e.target.value.replace(/\D/g, ""))} placeholder="200" className="w-20 font-mono" />
                </div>
                <label className="flex h-10 items-center gap-2 text-sm">
                  <Switch checked={onlyContent} onCheckedChange={setOnlyContent} aria-label="Only entries with chat content" /> With chat content
                </label>
                <div className="ml-auto flex items-center gap-3">
                  <label className="flex items-center gap-2 text-sm">
                    <Switch checked={autoRefresh} onCheckedChange={setAutoRefresh} aria-label="Auto refresh" /> Live
                  </label>
                  <Button variant="outline" size="icon" onClick={() => void loadLogs()} aria-label="Refresh logs">
                    {logsLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
                  </Button>
                </div>
              </div>
              <CardDescription>
                {total} matching requests{gateway && !gateway.log_chat_content ? " · chat content logging is OFF (metadata only)" : ""}
              </CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-8" />
                    <TableHead>Time</TableHead>
                    <TableHead className="min-w-[15rem]" title="The model the client asked for and, when a routing rule remapped it, the model and server that really answered">
                      Model (requested ➔ answered by)
                    </TableHead>
                    <TableHead className="min-w-[7rem]">Backend</TableHead>
                    <TableHead>Key{admin ? " / user" : ""}</TableHead>
                    <TableHead>Client IP</TableHead>
                    <TableHead>Routing</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">TTFT</TableHead>
                    <TableHead className="text-right">Duration</TableHead>
                    <TableHead className="whitespace-nowrap text-right">Prompt tokens</TableHead>
                    <TableHead className="whitespace-nowrap text-right">Completion tokens</TableHead>
                    <TableHead className="whitespace-nowrap text-right">Total tokens</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {logs.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={13} className="py-8 text-center text-sm text-muted-foreground">
                        No requests logged yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    logs.map((l) => {
                      const mode = ROUTING_LABEL[l.routing_mode] ?? { label: l.routing_mode, variant: "muted" as const };
                      const open = expanded.has(l.id);
                      const expandable = l.has_content || Boolean(l.detail);
                      const what = l.has_content ? "chat content" : "sentences";
                      return (
                        <React.Fragment key={l.id}>
                          <TableRow className={cn(expandable && "cursor-pointer")} onClick={() => expandable && toggleExpanded(l.id)} data-testid="log-row">
                            <TableCell className="px-2">
                              {expandable ? (
                                <button type="button" aria-label={open ? `Hide ${what}` : `Show ${what}`} aria-expanded={open} className="text-muted-foreground hover:text-foreground">
                                  {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                                </button>
                              ) : null}
                            </TableCell>
                            <TableCell className="whitespace-nowrap font-mono text-xs text-muted-foreground">{formatDateTime(l.timestamp)}</TableCell>
                            <TableCell className="min-w-[15rem] text-xs">
                              <ModelRemap requested={l.public_model_name} upstream={l.upstream_model} server={l.routed_backend_name} />
                            </TableCell>
                            <TableCell className="min-w-[7rem] break-words text-sm">{l.routed_backend_name ?? "—"}</TableCell>
                            <TableCell className="text-xs">
                              <div>{l.api_key_name ?? (l.api_key_id === null ? <span className="text-muted-foreground">anonymous</span> : `#${l.api_key_id}`)}</div>
                              {admin && l.username && <div className="text-muted-foreground">{l.username}</div>}
                            </TableCell>
                            <TableCell className="whitespace-nowrap font-mono text-xs text-muted-foreground">{l.client_ip ?? "—"}</TableCell>
                            <TableCell className="min-w-[9rem]">
                              <div className="flex flex-wrap items-center gap-1.5 [&>*]:whitespace-nowrap">
                                <Badge variant={mode.variant}>{mode.label}</Badge>
                                {sourceLabel(l.source) && (
                                  <Badge variant="violet" data-testid={`log-source-${l.id}`} title="Came in through an emulated provider (Settings → Emulate other providers)">
                                    {sourceLabel(l.source)}
                                  </Badge>
                                )}
                                {endpointIcon(l.endpoint) && (
                                  <Badge variant="muted" data-testid={`log-endpoint-${l.id}`} title={`${l.endpoint}: media requests carry no tokens and their content is never logged`}>
                                    <span aria-hidden>{endpointIcon(l.endpoint)}</span> {endpointLabel(l.endpoint)}
                                  </Badge>
                                )}
                                {l.wol_triggered && <Badge variant="warning">WoL</Badge>}
                                {l.race_candidates_count > 1 && <Badge variant="muted">{l.race_candidates_count} raced</Badge>}
                                {l.streamed && <Badge variant="info">stream</Badge>}
                              </div>
                            </TableCell>
                            <TableCell>
                              <Badge variant={l.status_code < 400 ? "success" : "destructive"} className="font-mono">
                                {l.status_code}
                              </Badge>
                            </TableCell>
                            <TableCell className="whitespace-nowrap text-right font-mono text-xs">{formatMs(l.ttft_ms)}</TableCell>
                            <TableCell className="whitespace-nowrap text-right font-mono text-xs">{formatMs(l.total_duration_ms)}</TableCell>
                            {(
                              [
                                ["prompt", l.prompt_tokens, "text-cyan-600 dark:text-cyan-400"],
                                ["completion", l.completion_tokens, "text-emerald-600 dark:text-emerald-400"],
                                ["total", l.total_tokens, "font-semibold"],
                              ] as Array<[string, number, string]>
                            ).map(([name, value, tone]) => (
                              <TableCell key={name} className={cn("text-right font-mono text-xs tabular-nums", tone)} data-testid={`log-${name}-tokens`} title={l.tokens_estimated ? "estimated: the server did not report usage" : undefined}>
                                {formatTokens(value)}
                              </TableCell>
                            ))}
                          </TableRow>
                          {open && l.detail && (
                            <TableRow className="bg-muted/30 hover:bg-muted/30" data-testid="log-session">
                              <TableCell colSpan={13} className="p-4">
                                <SpeechSessionTable detail={l.detail} />
                              </TableCell>
                            </TableRow>
                          )}
                          {open && l.has_content && (
                            <TableRow className="bg-muted/30 hover:bg-muted/30" data-testid="log-drawer">
                              <TableCell colSpan={13} className="p-0">
                                <div className="grid gap-3 p-4 lg:grid-cols-2">
                                  <div className="min-w-0">
                                    <div className="mb-1 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                                      <span>Request · prompt</span>
                                      {l.request_content && <CopyButton text={l.request_content} />}
                                    </div>
                                    <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-background/60 p-3 font-mono text-xs leading-relaxed scrollbar-thin">{prettyJson(l.request_content)}</pre>
                                  </div>
                                  <div className="min-w-0">
                                    <div className="mb-1 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                                      <span>Response · completion</span>
                                      {l.response_content && <CopyButton text={l.response_content} />}
                                    </div>
                                    <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-background/60 p-3 font-mono text-xs leading-relaxed scrollbar-thin">{l.response_content ?? "—"}</pre>
                                  </div>
                                </div>
                              </TableCell>
                            </TableRow>
                          )}
                        </React.Fragment>
                      );
                    })
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <KeyModal
        open={modalOpen}
        onOpenChange={(o) => {
          setModalOpen(o);
          if (!o) setCreated(null);
        }}
        existing={editing}
        backends={backends}
        models={models}
        routes={routes}
        users={users}
        admin={admin}
        onSaved={(c) => {
          void loadKeys();
          if (c) {
            setCreated(c);
            setModalOpen(false);
          } else toast({ title: "API key updated", variant: "success" });
        }}
      />
      <Dialog open={created !== null} onOpenChange={(o) => !o && setCreated(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>API key created</DialogTitle>
            <DialogDescription>Copy it now — this is the only time the full key is displayed.</DialogDescription>
          </DialogHeader>
          {created && (
            <div className="grid gap-3">
              <div className="flex items-center gap-2 rounded-md border border-emerald-500/40 bg-emerald-500/10 p-3">
                <KeyRound className="h-4 w-4 shrink-0 text-emerald-500" />
                <code className="flex-1 break-all font-mono text-sm" data-testid="raw-key">
                  {created.raw_key}
                </code>
                <CopyButton text={created.raw_key} />
              </div>
              <DialogFooter>
                <Button onClick={() => setCreated(null)}>Done</Button>
              </DialogFooter>
            </div>
          )}
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete API key ${deleting?.name ?? ""}?`}
        description="The key is permanently deleted: clients using it immediately receive 401 responses and it cannot be restored. Its request logs are kept. To pause a key instead, use the Enabled switch."
        confirmLabel="Delete key"
        destructive
        onConfirm={removeKey}
      />
    </div>
  );
}

function prettyJson(text: string | null): string {
  if (!text) return "—";
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

