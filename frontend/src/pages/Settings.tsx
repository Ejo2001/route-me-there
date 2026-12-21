import { AlertCircle, Cable, Check, Copy, Globe, Info, KeyRound, Loader2, Lock, Save, Server, ShieldCheck, Tv, UserRound, Waypoints, type LucideIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useOptionalAuth } from "@/auth";
import { AvatarUpload } from "@/components/Avatar";
import { EmulationSection } from "@/components/EmulationSection";
import { KIOSK_CHANGED_EVENT } from "@/components/Navbar";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useToast } from "@/components/ui/toast";
import { hostPort } from "@/lib/hosts";
import { cn } from "@/lib/utils";
import { api, ApiError, endpointUrls, isAdmin, type ApiKey, type GatewaySettings, type GatewaySettingsPatch, type VersionInfo } from "@/lib/api";
import { APP_VERSION, versionLabel } from "@/lib/version";

/** One switch row inside a section card: label + explanation on the left, the switch on the right. */
function ToggleRow({ id, label, description, checked, onCheckedChange, warn, disabled, children }: { id: string; label: string; description: ReactNode; checked: boolean; onCheckedChange: (v: boolean) => void; warn?: string; disabled?: boolean; children?: ReactNode }) {
  return (
    <div className="py-4 first:pt-0 last:pb-0">
      <div className="flex items-start justify-between gap-6">
        <div className="min-w-0">
          <Label htmlFor={id} className="text-sm font-medium">
            {label}
          </Label>
          <p className="mt-1 max-w-prose text-xs leading-relaxed text-muted-foreground">{description}</p>
          {warn && checked && <p className="mt-1.5 text-xs text-amber-500">{warn}</p>}
        </div>
        <Switch id={id} checked={checked} onCheckedChange={onCheckedChange} aria-label={label} disabled={disabled} className="mt-0.5 shrink-0" />
      </div>
      {children}
    </div>
  );
}

/** Settings section: title and summary in the left column, the controls in a card on the right. */
function Section({ icon: Icon, accent, title, description, children }: { icon: LucideIcon; accent: string; title: string; description: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="grid gap-4 border-t border-border pt-8 first:border-t-0 first:pt-0 lg:grid-cols-[260px_minmax(0,1fr)] lg:gap-10">
      <div>
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <span className={cn("flex h-7 w-7 items-center justify-center rounded-lg", accent)}>
            <Icon className="h-4 w-4" />
          </span>
          {title}
        </h2>
        <p className="mt-2 text-xs leading-relaxed text-muted-foreground">{description}</p>
      </div>
      <div className="rounded-xl border border-border bg-card p-5">{children}</div>
    </section>
  );
}

/** Checkbox list of things to hide on the kiosk (users or keys). */
/**
 * A list of kiosk privacy checkboxes. `mode: "show"`: a ticked entry is shown on the kiosk (users);
 * `mode: "hide"`: a ticked entry is hidden (keys).
 */
function VisibilityList({ title, mode, items, selected, onChange }: { title: string; mode: "show" | "hide"; items: Array<{ id: number; label: string; hint?: string }>; selected: number[]; onChange: (ids: number[]) => void }) {
  if (!items.length) return null;
  const all = items.every((item) => selected.includes(item.id));
  const verb = mode === "show" ? "Show" : "Hide";
  return (
    <fieldset className="mt-3 rounded-lg border border-border p-3">
      <legend className="px-1 text-xs font-medium text-muted-foreground">{title}</legend>
      <div className="mb-2 flex justify-end">
        {/* one click instead of ticking every box */}
        <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={() => onChange(all ? [] : items.map((item) => item.id))} title={all ? `Untick every box: everything is ${mode === "show" ? "hidden" : "shown"} on the kiosk` : `Tick every box: everything is ${mode === "show" ? "shown" : "hidden"} on the kiosk`}>
          {all ? "Deselect All" : "Select All"}
        </Button>
      </div>
      <div className="grid gap-1.5 sm:grid-cols-2">
        {items.map((item) => {
          const checked = selected.includes(item.id);
          return (
            <label key={item.id} className="flex min-w-0 items-center gap-2 text-sm">
              <Checkbox checked={checked} onCheckedChange={(v) => onChange(v ? [...selected, item.id] : selected.filter((id) => id !== item.id))} aria-label={`${verb} ${item.label} on the kiosk`} />
              <span className="truncate">{item.label}</span>
              {item.hint && <span className="truncate text-xs text-muted-foreground">{item.hint}</span>}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

const MAX_LANES_LIMIT = 20;

/** "Max Connection Visuals": how many curved lanes are drawn between two nodes before the rest become "+N more". */
function MaxLanesRow({ value, apply }: { value: number; apply: (patch: GatewaySettingsPatch, success: string) => Promise<void> }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  // saved once the slider rests, not on every step of a drag
  useEffect(() => {
    if (draft === value) return;
    const timer = window.setTimeout(() => void apply({ topology_max_lanes: draft }, `Up to ${draft} connection curve${draft === 1 ? "" : "s"} per wire`), 400);
    return () => window.clearTimeout(timer);
  }, [draft, value, apply]);
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 py-4">
      <div className="min-w-0">
        <Label htmlFor="s-max-lanes" className="text-sm font-medium">Max Connection Visuals</Label>
        <p className="mt-1 text-xs text-muted-foreground">Curved lanes drawn between two nodes on the Topology and the kiosk. More requests in flight than this share the outermost curve, tagged "+N more".</p>
      </div>
      <div className="flex items-center gap-3">
        <input id="s-max-lanes" type="range" min={1} max={MAX_LANES_LIMIT} step={1} value={draft} onChange={(e) => setDraft(Number(e.target.value))} className="w-40 accent-sky-500" aria-valuetext={`${draft} curves`} />
        <span className="w-6 text-right font-mono text-sm tabular-nums" data-testid="max-lanes-value">{draft}</span>
      </div>
    </div>
  );
}

/**
 * Kiosk Display Mode: the switch (off by default), what a wall display may show (enforced by the server, not on
 * the kiosk screen) and the 10-digit passcode that unlocks a screen.
 */
function KioskSection({ settings, apply }: { settings: GatewaySettings; apply: (patch: GatewaySettingsPatch, success: string) => Promise<void> }) {
  const { toast } = useToast();
  const [users, setUsers] = useState<Array<{ id: number; username: string }>>([]);
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [passcode, setPasscode] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  useEffect(() => {
    api.users.list().then((list) => Array.isArray(list) && setUsers(list.map((u) => ({ id: u.id, username: u.username }))), () => undefined);
    api.keys.list().then((list) => Array.isArray(list) && setKeys(list), () => undefined);
  }, []);
  const toggle = async (patch: GatewaySettingsPatch, success: string) => {
    await apply(patch, success);
    window.dispatchEvent(new Event(KIOSK_CHANGED_EVENT));
  };
  const generate = async () => {
    setGenerating(true);
    try {
      const result = await api.gateway.kioskPasscode();
      setPasscode(result.passcode);
      await apply({}, "New kiosk passcode generated: kiosk screens unlocked with the old one are locked");
    } catch (err) {
      toast({ title: "Could not generate a passcode", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    } finally {
      setGenerating(false);
    }
  };
  const copy = async () => {
    if (!passcode) return;
    try {
      await navigator.clipboard.writeText(passcode);
      toast({ title: "Passcode copied", variant: "success" });
    } catch {
      toast({ title: "Copy failed: select the code and copy it by hand", variant: "error" });
    }
  };
  return (
    <Section icon={Tv} accent="bg-sky-500/15 text-sky-500" title="Kiosk Display Mode" description="A full-screen live topology for a wall display (/kioskTopology). It is unlocked with a 10-digit passcode into a read-only session that can never reach this admin UI.">
      <div className="divide-y divide-border">
        <ToggleRow
          id="s-kiosk"
          label="Enable Kiosk Mode (/kioskTopology)"
          description="Off: /kioskTopology shows a locked screen and the TV icon is hidden from the header. On: screens unlocked with the passcode below show the live topology."
          checked={settings.kiosk_enabled}
          onCheckedChange={(v) => void toggle({ kiosk_enabled: v }, v ? "Kiosk Mode enabled" : "Kiosk Mode disabled: every kiosk screen is locked")}
        >
          {settings.kiosk_enabled && (
            <p className="mt-2 text-xs">
              <Link to="/kioskTopology" className="text-sky-600 underline-offset-2 hover:underline dark:text-sky-400">
                Open the kiosk on this screen
              </Link>
            </p>
          )}
        </ToggleRow>
        <div className="py-4">
          <div className="text-sm font-medium">Kiosk Privacy & Visibility</div>
          <p className="mt-1 text-xs text-muted-foreground">Set here only: the kiosk screen has no switches. Users not ticked as shown, hidden keys and model names are removed by the server before anything is sent to a kiosk.</p>
        </div>
        <ToggleRow id="s-kiosk-users" label="Show Users on Kiosk" description="One card per ticked user on the topology; a user who is not ticked below (including new accounts) stays hidden." checked={settings.kiosk_show_users} onCheckedChange={(v) => void apply({ kiosk_show_users: v }, v ? "Users are shown on the kiosk" : "Users are hidden on the kiosk")}>
          {settings.kiosk_show_users && <VisibilityList title="Show Specific Users on Kiosk" mode="show" items={users.map((u) => ({ id: u.id, label: u.username }))} selected={settings.kiosk_shown_users} onChange={(ids) => void apply({ kiosk_shown_users: ids }, "Kiosk user visibility saved")} />}
        </ToggleRow>
        <ToggleRow id="s-kiosk-keys" label="Show API Keys on Kiosk" description="Off by default: key names can be sensitive. On: each user's keys appear as chips on their card." checked={settings.kiosk_show_keys} onCheckedChange={(v) => void apply({ kiosk_show_keys: v }, v ? "API key names are shown on the kiosk" : "API key names are hidden on the kiosk")}>
          {settings.kiosk_show_keys && <VisibilityList title="Hide specific keys" mode="hide" items={keys.map((k) => ({ id: k.id, label: k.name, hint: k.username ?? undefined }))} selected={settings.kiosk_hidden_keys} onChange={(ids) => void apply({ kiosk_hidden_keys: ids }, "Kiosk key visibility saved")} />}
        </ToggleRow>
        <ToggleRow id="s-kiosk-models" label="Show Model Names on Kiosk" description="Off: requests and servers are shown without model names." checked={settings.kiosk_show_models} onCheckedChange={(v) => void apply({ kiosk_show_models: v }, v ? "Model names are shown on the kiosk" : "Model names are hidden on the kiosk")} />
        <ToggleRow id="s-kiosk-tags" label="Show Cable Labels on Kiosk" description="Off: bare wires on tight lanes, the cleanest view under heavy traffic. On: every connection wears its cable tag (wider lanes)." checked={settings.kiosk_show_tags} onCheckedChange={(v) => void apply({ kiosk_show_tags: v }, v ? "Cable labels are shown on the kiosk" : "Cable labels are hidden on the kiosk")} />
        <ToggleRow id="s-kiosk-hardware" label="Show Hardware Metrics on Kiosk" description="Off by default. On: the gateway host's CPU and memory usage on the gateway card and under the kiosk clock (refreshed every 2 s)." checked={settings.kiosk_show_hardware ?? false} onCheckedChange={(v) => void apply({ kiosk_show_hardware: v }, v ? "Hardware metrics are shown on the kiosk" : "Hardware metrics are hidden on the kiosk")} />
        <ToggleRow id="s-kiosk-auto-fit" label="Auto-Fit to Screen" description="On: the kiosk zooms in and out by itself so every server and request in flight stays framed (re-fits whenever what it shows changes and every 10 s)." checked={settings.kiosk_auto_fit} onCheckedChange={(v) => void apply({ kiosk_auto_fit: v }, v ? "The kiosk fits the topology to the screen" : "The kiosk keeps its zoom")} />
        <MaxLanesRow value={settings.topology_max_lanes ?? 5} apply={apply} />
        <div className="grid gap-3 pt-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-sm font-medium">10-Digit Kiosk Passcode</div>
              <p className="mt-1 text-xs text-muted-foreground">
                {settings.kiosk_passcode_set ? `Set${settings.kiosk_passcode_set_at ? ` on ${new Date(settings.kiosk_passcode_set_at).toLocaleString()}` : ""}. Only its hash is stored; a new code locks every kiosk screen unlocked with the old one.` : "No passcode yet: generate one to unlock kiosk screens."}
              </p>
            </div>
            <Button type="button" variant="secondary" onClick={() => void generate()} disabled={generating}>
              {generating ? <Loader2 className="h-4 w-4 animate-spin" /> : <KeyRound className="h-4 w-4" />} Generate 10-Digit Passcode
            </Button>
          </div>
          {passcode && (
            <div className="flex flex-wrap items-center gap-3 rounded-lg border border-sky-500/40 bg-sky-500/10 p-3" role="note">
              <code className="select-all font-mono text-2xl font-semibold tracking-[0.25em] text-foreground" data-testid="kiosk-passcode">
                {passcode}
              </code>
              <Button type="button" size="sm" variant="ghost" onClick={() => void copy()} aria-label="Copy passcode">
                <Copy className="h-4 w-4" /> Copy
              </Button>
              <p className="w-full text-xs text-muted-foreground">Shown only now. Write it down or copy it before leaving this page.</p>
            </div>
          )}
        </div>
      </div>
    </Section>
  );
}

type SaveState = { kind: "idle" } | { kind: "saving" } | { kind: "saved"; message: string } | { kind: "error"; message: string };

/** The one place every save on this page reports to. */
function SaveStatus({ state }: { state: SaveState }) {
  return (
    <div role="status" aria-live="polite" data-testid="save-status" className={cn("flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs", state.kind === "error" ? "border-red-500/40 bg-red-500/10 text-red-500" : state.kind === "saved" ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400" : "border-border text-muted-foreground")}>
      {state.kind === "saving" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
      {state.kind === "saved" && <Check className="h-3.5 w-3.5" />}
      {state.kind === "error" && <AlertCircle className="h-3.5 w-3.5" />}
      {state.kind === "idle" ? "Changes apply immediately" : state.kind === "saving" ? "Saving…" : state.message}
    </div>
  );
}

/** Where a user reads about releases. Only a link: RMT itself never checks for updates. */
const RELEASES_URL = "https://github.com/Ejo2001/route-me-there/releases";

/** Settings → About: the version of the web UI bundle and what the server runs (GET /api/version). */
function AboutSection() {
  const [server, setServer] = useState<VersionInfo | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    api.version().then(
      (info) => {
        if (!live) return;
        if (typeof info?.version === "string") setServer(info);
        else setFailed(true);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, []);
  const stale = server !== null && server.version !== APP_VERSION;
  return (
    <Section icon={Info} accent="bg-sky-500/15 text-sky-500" title="About" description="The version of Route Me There this gateway runs. Include it when you report a bug.">
      <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-[140px_minmax(0,1fr)]">
        <dt className="text-muted-foreground">Server</dt>
        <dd className="font-mono" data-testid="about-server-version" title={server ? `Version ${server.version}, commit ${server.git_sha}` : undefined}>
          {server ? versionLabel(server.version, server.git_sha) : failed ? "unknown" : "…"}
        </dd>
        <dt className="text-muted-foreground">Web UI</dt>
        <dd className="font-mono" data-testid="about-ui-version">
          {versionLabel(APP_VERSION)}
        </dd>
      </dl>
      {stale && (
        <p data-testid="about-stale-ui" className="mt-3 text-xs text-amber-600 dark:text-amber-400">
          This page was loaded from v{APP_VERSION}, but the server now runs v{server.version}. Reload the page to get the matching web UI.
        </p>
      )}
      <p className="mt-4 border-t border-border pt-4 text-xs leading-relaxed text-muted-foreground">
        RMT never checks for updates or contacts anyone on its own. To see what changed and whether a newer version exists, read the{" "}
        <a href={RELEASES_URL} target="_blank" rel="noreferrer noopener" className="font-medium text-foreground underline underline-offset-2 hover:text-sky-500">
          release notes on GitHub
        </a>
        .
      </p>
    </Section>
  );
}

export default function Settings() {
  const { toast } = useToast();
  const auth = useOptionalAuth();
  const [settings, setSettings] = useState<GatewaySettings | null>(null);
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [publicBase, setPublicBase] = useState("");
  const [status, setStatus] = useState<SaveState>({ kind: "idle" });
  const [pw, setPw] = useState({ current: "", next: "", confirm: "" });
  const saving = status.kind === "saving";

  const load = useCallback(async () => {
    try {
      const s = await api.gateway.get();
      setSettings(s);
      setName(s.name);
      setSlug(s.endpoint_slug ?? "");
      setPublicBase(s.public_base_url ?? "");
    } catch (err) {
      toast({ title: "Could not load settings", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  }, [toast]);
  useEffect(() => {
    void load();
  }, [load]);

  const fail = useCallback((err: unknown, fallback: string) => setStatus({ kind: "error", message: err instanceof ApiError ? err.message : fallback }), []);

  const apply = useCallback(
    async (patch: GatewaySettingsPatch, success: string) => {
      setStatus({ kind: "saving" });
      try {
        const s = await api.gateway.update(patch);
        setSettings(s);
        setName(s.name);
        setSlug(s.endpoint_slug ?? "");
        setPublicBase(s.public_base_url ?? "");
        setStatus({ kind: "saved", message: success });
      } catch (err) {
        fail(err, "Could not save settings");
      }
    },
    [fail],
  );

  const urls = useMemo(() => endpointUrls(settings), [settings]);
  const preview = useMemo(() => endpointUrls(settings ? { ...settings, public_base_url: publicBase.trim() || null, endpoint_slug: slug.trim() || null } : null), [settings, publicBase, slug]);

  const saveIdentity = (e: FormEvent) => {
    e.preventDefault();
    void apply({ name: name.trim(), endpoint_slug: slug.trim(), public_base_url: publicBase.trim() }, "Gateway identity & network saved");
  };

  const passwordHint = pw.next && pw.next.length < 8 ? `New password must be at least 8 characters (currently ${pw.next.length}/8)` : pw.confirm && pw.next !== pw.confirm ? "The two new passwords do not match" : null;
  const changePassword = async (e: FormEvent) => {
    e.preventDefault();
    if (passwordHint) return;
    setStatus({ kind: "saving" });
    try {
      await api.auth.changePassword(pw.current, pw.next);
      setPw({ current: "", next: "", confirm: "" });
      setStatus({ kind: "saved", message: "Password updated" });
    } catch (err) {
      fail(err, "Could not change password");
    }
  };

  if (!settings) {
    return (
      <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading settings…
      </div>
    );
  }

  const dedicated = Boolean(settings.api_enabled && settings.api_port);
  return (
    <div className="mx-auto grid w-full max-w-5xl grid-cols-1 gap-8">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Server settings</h1>
          <p className="text-sm text-muted-foreground">Live configuration of this RMT gateway. No restart needed.</p>
        </div>
        <SaveStatus state={status} />
      </div>

      <div className="grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2" aria-label="Listeners">
        <div className="flex items-start gap-3 bg-card p-4">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-500">
            <Globe className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Inference API port</div>
            {dedicated ? (
              <>
                <div className="truncate font-mono text-sm" data-testid="api-port-url">
                  {urls.apiUrl}
                </div>
                <div className="mt-0.5 text-xs text-muted-foreground">Serves ONLY /v1/*, /api/&lt;slug&gt;/v1/* and /healthz. Safe to expose on your LAN.</div>
              </>
            ) : (
              <div className="mt-0.5 text-xs text-muted-foreground">Disabled (API_PORT=0): /v1 is served on the admin port instead.</div>
            )}
          </div>
        </div>
        <div className="flex items-start gap-3 bg-card p-4">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-cyan-500/15 text-cyan-500">
            <ShieldCheck className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Admin UI port</div>
            <div className="truncate font-mono text-sm">
              {settings.admin_tls ? "https" : "http"}://{hostPort(window.location.hostname, settings.admin_port)}
            </div>
            <div className="mt-0.5 text-xs text-muted-foreground">Web UI, /api/* and WebSockets. Keep private.</div>
          </div>
        </div>
      </div>

      <Section icon={Waypoints} accent="bg-emerald-500/15 text-emerald-500" title="Identity & network" description="The name of this gateway and the address clients are told to connect to.">
        <form className="grid gap-5" onSubmit={saveIdentity}>
          <div className="grid gap-5 sm:grid-cols-2">
            <div className="grid content-start gap-1.5">
              <Label htmlFor="s-name">Gateway name</Label>
              <Input id="s-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="RMT Gateway" />
            </div>
            <div className="grid content-start gap-1.5">
              <Label htmlFor="s-slug">Custom endpoint slug (optional)</Label>
              <div className="flex items-center gap-1.5 font-mono text-xs text-muted-foreground">
                <span className="whitespace-nowrap">/api/</span>
                <Input id="s-slug" className="font-mono" value={slug} onChange={(e) => setSlug(e.target.value)} placeholder="homelab-ai" />
                <span>/v1</span>
              </div>
              <p className="break-all text-xs text-muted-foreground">An alias that works exactly like /v1{preview.aliasUrl ? `: ${preview.aliasUrl}` : "."}</p>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="s-public">Public base URL override (optional)</Label>
            <Input id="s-public" className="font-mono" value={publicBase} onChange={(e) => setPublicBase(e.target.value)} placeholder={`e.g. http://${hostPort(window.location.hostname, settings.api_port ?? 8000)}`} />
            <p className="text-xs leading-relaxed text-muted-foreground">
              Blank = use the address in your browser (<code className="font-mono">{window.location.hostname}</code>). Set it when clients reach RMT through a reverse proxy or DNS name. Advertised URL: <code className="break-all font-mono">{preview.primaryUrl}</code>
            </p>
          </div>
          <div className="flex justify-end">
            <Button type="submit" disabled={saving || !name.trim()}>
              <Save className="h-4 w-4" /> Save identity & network
            </Button>
          </div>
        </form>
      </Section>

      <Section icon={KeyRound} accent="bg-cyan-500/15 text-cyan-500" title="API access" description="Who may call /v1, on which port, and which model name responses report.">
        <div className="divide-y divide-border">
          <ToggleRow
            id="s-require-keys"
            label="Require API keys for /v1 requests"
            description="Off: any client on your network can call /v1 without a key (keys that are sent are still checked). On: every request needs 'Authorization: Bearer rmt-sk-…', which is what per-user ACLs and quotas rely on."
            checked={settings.require_api_keys}
            onCheckedChange={(v) => void apply({ require_api_keys: v }, v ? "API keys are now required" : "Open access: /v1 accepts requests without an API key")}
          >
            {!settings.require_api_keys && (
              <div className="mt-3 flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300" role="note">
                <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>Open access: requests without a key bypass per-key and per-user quotas and ACLs. Only expose the inference port on a trusted network.</span>
              </div>
            )}
          </ToggleRow>
          <ToggleRow
            id="s-emulate-model"
            label="Emulate requested model name in API responses"
            description={
              <>
                On: when a rule routes <code className="font-mono">bonsai-2:27b</code> to <code className="font-mono">gemma4:e4b</code>, responses and stream chunks still say <code className="font-mono">bonsai-2:27b</code>, so strict OpenAI clients keep working. Off: the server's own model name passes through. The real model is always in the <code className="font-mono">X-RMT-Upstream-Model</code> header.
              </>
            }
            checked={settings.emulate_requested_model}
            onCheckedChange={(v) => void apply({ emulate_requested_model: v }, v ? "Responses report the requested model name" : "Responses report the upstream model name")}
          />
          <ToggleRow
            id="s-allow-v1"
            label="Allow /v1 on the admin port"
            description={dedicated ? `Off: the inference API answers only on the dedicated port (${settings.api_port}). On: it is also served on the admin port (${settings.admin_port}), next to the Web UI.` : "There is no dedicated inference port, so /v1 is always served on the admin port."}
            checked={dedicated ? settings.allow_v1_on_admin_port : true}
            disabled={!dedicated}
            onCheckedChange={(v) => void apply({ allow_v1_on_admin_port: v }, v ? "/v1 enabled on the admin port" : "/v1 is now only served on the API port")}
          />
        </div>
      </Section>

      <Section icon={Server} accent="bg-violet-500/15 text-violet-500" title="Privacy & chat logging" description="By default RMT stores only metadata per request: time, model, server, status, latency, token counts, key, user and caller IP.">
        <ToggleRow
          id="s-log-content"
          label="Log chat prompts & responses"
          description="Store the prompt and the completion text of every request, viewable in the drawer on the Logs tab."
          checked={settings.log_chat_content}
          warn="Prompts and completions are now written to the database in clear text. Turn off again to return to metadata-only logging."
          onCheckedChange={(v) => void apply({ log_chat_content: v }, v ? "Chat content logging enabled" : "Chat content logging disabled (metadata only)")}
        />
      </Section>

      <Section
        icon={Cable}
        accent="bg-sky-500/15 text-sky-500"
        title="Emulate other providers"
        description="RMT can also answer as another provider's server on a port of its own, for clients that speak only that protocol. Every emulation is off until you turn it on."
      >
        <EmulationSection reservedPorts={[settings.admin_port, ...(settings.api_port ? [settings.api_port] : [])]} isAdmin={isAdmin(auth?.user)} />
      </Section>

      <KioskSection settings={settings} apply={apply} />

      <Section icon={UserRound} accent="bg-amber-500/15 text-amber-500" title="Your account" description="The picture shown next to your name, and the password of the account you are logged in with.">
        {auth?.user && (
          <div className="mb-5 border-b border-border pb-5">
            <AvatarUpload
              id="s-avatar"
              url={auth.user.avatar_url}
              label="your avatar"
              fallback={
                <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full border border-border bg-muted text-muted-foreground">
                  <UserRound className="h-6 w-6" />
                </span>
              }
              onUpload={async (file) => {
                auth.updateUser(await api.auth.uploadAvatar(file)); // the header and this preview follow at once
                setStatus({ kind: "saved", message: "Avatar updated" });
              }}
              onRemove={async () => {
                auth.updateUser(await api.auth.removeAvatar());
                setStatus({ kind: "saved", message: "Avatar removed" });
              }}
            />
          </div>
        )}
        <form className="grid gap-5" onSubmit={changePassword}>
          <div className="grid gap-5 sm:grid-cols-3">
            <div className="grid gap-1.5">
              <Label htmlFor="pw-current">Current password</Label>
              <Input id="pw-current" type="password" autoComplete="current-password" value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} required />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="pw-next">New password</Label>
              <Input id="pw-next" type="password" autoComplete="new-password" value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })} required />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="pw-confirm">Confirm new password</Label>
              <Input id="pw-confirm" type="password" autoComplete="new-password" value={pw.confirm} onChange={(e) => setPw({ ...pw, confirm: e.target.value })} required />
            </div>
          </div>
          <div className="flex flex-wrap items-center justify-end gap-3">
            {passwordHint && (
              <span role="alert" className="text-xs text-amber-500">
                {passwordHint}
              </span>
            )}
            <Button type="submit" variant="secondary" disabled={saving || Boolean(passwordHint) || !pw.current || !pw.next || !pw.confirm}>
              Change password
            </Button>
          </div>
        </form>
      </Section>

      <AboutSection />
    </div>
  );
}
