import { AlertCircle, AlertTriangle, CheckCircle2, ChevronDown, Eye, EyeOff, Lightbulb, Loader2, Lock, Radar, Unlock, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AvatarUpload } from "@/components/Avatar";
import { BackendModels, cleanModelRows, customModelProblems, MAX_MODEL_NAME, type Discovery } from "@/components/BackendModels";
import type { FormProblem } from "@/components/FormHints";
import { CUSTOM_PROVIDER, PROVIDER_META, ProviderIcon } from "@/components/ProviderIcon";
import { ProviderPicker } from "@/components/ProviderPicker";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, type Backend, type BackendInput, type BackendTestConfigResult, type Capability, type ProviderType } from "@/lib/api";
import { CAPABILITIES, CAPABILITY_META, capabilitiesForSave, capabilitiesOf, capabilityProblems, capabilityReason, defaultCapabilities, providerCapabilities, TEXT_CAPABILITIES } from "@/lib/media";
import { useProviderMatrix, type ProviderMatrix } from "@/lib/providers";
import { hostPort } from "@/lib/hosts";
import { cn } from "@/lib/utils";


interface FormState {
  name: string;
  provider_type: ProviderType;
  base_url: string;
  health_check_path: string;
  api_key: string;
  wol_enabled: boolean;
  mac_address: string;
  broadcast_ip: string;
  wol_port: string;
  wol_webhook_url: string;
  wol_webhook_token: string;
  wol_timeout_seconds: string;
  wol_check_interval_seconds: string;
  /** Concurrency limit ("" or "0" = unlimited). */
  max_concurrent: string;
  /** What RMT may send the server; saved as null while it equals what NULL means for the provider. */
  capabilities: Capability[];
  /** "Custom models": names listed by hand, one per row as typed (blank rows and repeats are dropped on save). */
  manual_models: string[];
}

// "Add backend server" never pre-fills an address: the Base URL starts empty and only shows a muted placeholder.
export const EMPTY: FormState = {
  name: "",
  provider_type: "llamacpp",
  base_url: "",
  health_check_path: PROVIDER_META.llamacpp.healthPath,
  api_key: "",
  wol_enabled: false,
  mac_address: "",
  broadcast_ip: "255.255.255.255",
  wol_port: "9",
  wol_webhook_url: "",
  wol_webhook_token: "",
  wol_timeout_seconds: "60",
  wol_check_interval_seconds: "60",
  max_concurrent: "",
  capabilities: TEXT_CAPABILITIES, // llama.cpp's default; the capability matrix decides once it has loaded
  manual_models: [],
};

function fromBackend(b: Backend, matrix: ProviderMatrix | null): FormState {
  return {
    name: b.name,
    provider_type: b.provider_type,
    base_url: b.base_url,
    health_check_path: b.health_check_path,
    api_key: "",
    wol_enabled: b.wol_enabled,
    mac_address: b.mac_address ?? "",
    broadcast_ip: b.broadcast_ip,
    wol_port: String(b.wol_port),
    wol_webhook_url: b.wol_webhook_url ?? "",
    wol_webhook_token: "",
    wol_timeout_seconds: String(b.wol_timeout_seconds),
    wol_check_interval_seconds: String(b.wol_check_interval_seconds ?? 60),
    max_concurrent: b.max_concurrent_requests ? String(b.max_concurrent_requests) : "",
    capabilities: capabilitiesOf(b, matrix),
    manual_models: [...(b.manual_models ?? [])],
  };
}

/**
 * Which stored secrets saving `form` removes. The server sends a stored API key only to the address and provider it
 * was saved for, and a stored webhook token only to its webhook URL: moving either drops it unless a new one is typed.
 */
export function droppedSecrets(
  backend: Pick<Backend, "base_url" | "provider_type" | "wol_webhook_url" | "has_api_key" | "has_webhook_token"> | null,
  form: Pick<FormState, "base_url" | "provider_type" | "api_key" | "wol_webhook_url" | "wol_webhook_token">,
  clearKey = false,
  clearToken = false,
): { apiKey: boolean; webhookToken: boolean } {
  if (!backend) return { apiKey: false, webhookToken: false };
  const moved = form.base_url.trim().replace(/\/+$/, "") !== backend.base_url || form.provider_type !== backend.provider_type;
  const hookMoved = form.wol_webhook_url.trim() !== (backend.wol_webhook_url ?? "").trim();
  return {
    apiKey: backend.has_api_key && !form.api_key && !clearKey && moved,
    webhookToken: backend.has_webhook_token && !form.wol_webhook_token && !clearToken && hookMoved,
  };
}

/**
 * The edited server's health path is one of the admin's own: saved through the unlocked field
 * (`health_check_path_custom`), or a path set before that flag existed that is really probed (every provider but
 * Ollama and Gemini, which always checked their fixed URL).
 */
export function healthPathWasSet(backend: Pick<Backend, "provider_type" | "health_check_path" | "health_check_path_custom">): boolean {
  if (backend.provider_type === CUSTOM_PROVIDER) return false;
  if (backend.health_check_path_custom) return true;
  return backend.provider_type !== "ollama" && backend.provider_type !== "gemini" && backend.health_check_path !== PROVIDER_META[backend.provider_type].healthPath;
}

/** Health path is editable only for the Custom provider, or when the admin explicitly unlocks it. */
export function healthPathLocked(provider: ProviderType, overridden: boolean): boolean {
  return provider !== CUSTOM_PROVIDER && !overridden;
}

/**
 * Problems in the Wake-on-LAN "Advanced" fields, each with the id of its field. The toggle alone is a complete setup:
 * magic packets go to 255.255.255.255:9 and a blank MAC is detected by the server from its ARP table when the backend
 * is saved.
 */
export function advancedWolProblems(form: FormState): FormProblem[] {
  const problems: FormProblem[] = [];
  if (form.mac_address.trim() && !/^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$|^[0-9A-Fa-f]{12}$/.test(form.mac_address.trim())) problems.push({ field: "b-mac", message: "MAC address must look like AA:BB:CC:DD:EE:FF." });
  const port = Number(form.wol_port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) problems.push({ field: "b-port", message: "WoL port must be between 1 and 65535." });
  const timeout = Number(form.wol_timeout_seconds);
  if (!Number.isInteger(timeout) || timeout < 1) problems.push({ field: "b-timeout", message: "WoL timeout must be a positive number of seconds." });
  const interval = Number(form.wol_check_interval_seconds);
  if (form.wol_enabled && (!Number.isInteger(interval) || interval < 5)) problems.push({ field: "b-interval", message: "Sleep-safe check interval must be at least 5 seconds." });
  return problems;
}

/** The Advanced panel holds something other than the out-of-the-box defaults. */
export function hasCustomWol(form: FormState): boolean {
  return Boolean(form.wol_webhook_url.trim()) || form.broadcast_ip !== EMPTY.broadcast_ip || form.wol_port !== EMPTY.wol_port || form.wol_timeout_seconds !== EMPTY.wol_timeout_seconds || form.wol_check_interval_seconds !== EMPTY.wol_check_interval_seconds;
}

/** The Max Concurrent Requests field as sent to the API: empty or 0 = unlimited (null). */
export function concurrencyLimit(text: string): number | null {
  const value = Number(text.trim());
  return text.trim() && Number.isFinite(value) && value > 0 ? value : null;
}

/** The two tabs of the backend dialog, both always reachable, whether a server is added or edited. */
export const BACKEND_TABS = ["Connection", "Capabilities & models"] as const;
export type BackendTab = 0 | 1;

/** Problems of the "Connection" tab (name, address, concurrency limit, Wake-on-LAN), each with the id of its field. */
export function connectionProblems(form: FormState): FormProblem[] {
  const problems: FormProblem[] = [];
  if (!form.name.trim()) problems.push({ field: "b-name", message: "Name is required." });
  if (!/^https?:\/\//.test(form.base_url.trim())) problems.push({ field: "b-url", message: "Base URL must start with http:// or https://." });
  const limit = form.max_concurrent.trim();
  if (limit && (!/^\d+$/.test(limit) || Number(limit) > 10000)) problems.push({ field: "b-concurrency", message: "Max Concurrent Requests must be a whole number from 0 to 10000 (empty or 0 = unlimited)." });
  return [...problems, ...advancedWolProblems(form)];
}

/** Problems of the "Capabilities & models" tab, each with the id of the field to fix. `kept`: what the server being
 * edited is sent now (it may keep that even where the capability matrix no longer offers it). */
export function capabilityTabProblems(form: FormState, matrix: ProviderMatrix | null = null, kept: readonly Capability[] = []): FormProblem[] {
  // a capability problem points at the first capability that can be ticked, a custom model one at its first long row
  const allowed = providerCapabilities(form.provider_type, matrix);
  const capabilityField = `b-cap-${CAPABILITIES.find((c) => allowed.includes(c) || kept.includes(c)) ?? CAPABILITIES[0]}`;
  const longRow = form.manual_models.findIndex((row) => row.trim().length > MAX_MODEL_NAME);
  const modelsField = longRow >= 0 ? `b-model-${longRow}` : "b-custom-models-toggle";
  return [
    ...capabilityProblems(form.provider_type, form.capabilities, matrix, PROVIDER_META[form.provider_type].label, kept).map((message) => ({ field: capabilityField, message })),
    ...customModelProblems(form.manual_models).map((message) => ({ field: modelsField, message })),
  ];
}

/** Every problem of the form, tab by tab (in `BACKEND_TABS` order). */
export function tabProblems(form: FormState, matrix: ProviderMatrix | null = null, kept: readonly Capability[] = []): FormProblem[][] {
  return [connectionProblems(form), capabilityTabProblems(form, matrix, kept)];
}

/** Every problem of the form, "Connection" first. */
export function validateBackend(form: FormState, matrix: ProviderMatrix | null = null, kept: readonly Capability[] = []): string[] {
  return tabProblems(form, matrix, kept).flat().map((p) => p.message);
}

/** Path segments RMT's adapters add themselves (OpenAI's /v1/..., Gemini's /v1beta, Ollama's /api/..., Piper's
 * /synthesize and /voices, whisper.cpp's /inference, TEI's /predict ...). */
const ADDED_PATHS = new Set(["v1", "v1beta", "api", "synthesize", "voices", "inference", "predict", "classify", "chat", "completions", "embeddings", "audio", "images", "models", "health"]);

/**
 * A warning (never an error) for a Base URL that names an endpoint path: RMT adds those itself, so the server's root
 * address is wanted. A path of the admin's own (a reverse proxy prefix such as /ollama) is fine. Empty when nothing to say.
 */
export function baseUrlPathWarning(url: string): string {
  let parsed: URL;
  try {
    parsed = new URL(url.trim());
  } catch {
    return "";
  }
  const found = parsed.pathname.split("/").find((segment) => ADDED_PATHS.has(segment.toLowerCase()));
  if (!found) return "";
  return `RMT adds /${found} and the rest of each endpoint path itself: enter the server's root address (e.g. ${parsed.origin}), or requests may go to …/${found}/${found}/….`;
}

export function BackendModal({
  open,
  onOpenChange,
  backend,
  onSaved,
  onAvatarChanged,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  backend: Backend | null;
  onSaved: (backend: Backend) => void;
  /** The avatar is saved at once by its own endpoint (the modal stays open). */
  onAvatarChanged?: (backend: Backend) => void;
}) {
  const [form, setForm] = useState<FormState>(EMPTY);
  const [touchedUrl, setTouchedUrl] = useState(false);
  const [overrideHealth, setOverrideHealth] = useState(false);
  const [showKey, setShowKey] = useState(false);
  const [clearKey, setClearKey] = useState(false);
  const [clearToken, setClearToken] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<BackendTestConfigResult | null>(null);
  const [advanced, setAdvanced] = useState(false);
  const [avatarUrl, setAvatarUrl] = useState<string | null>(null);
  const [capsTouched, setCapsTouched] = useState(false);
  const [tab, setTab] = useState<BackendTab>(0);
  /** A save was tried: from then on the problems and the tabs' markers follow every change. */
  const [triedSaving, setTriedSaving] = useState(false);
  /** The field a failed save points at (focused once its tab shows); null = the tab's first field. */
  const [focusField, setFocusField] = useState<{ id: string } | null>(null);
  const matrix = useProviderMatrix();
  const tabPanel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (open) {
      setAvatarUrl(backend?.avatar_url ?? null);
      const initial = backend ? fromBackend(backend, matrix) : { ...EMPTY, capabilities: defaultCapabilities(EMPTY.provider_type, matrix) };
      setForm(initial);
      setAdvanced(hasCustomWol(initial));
      setTouchedUrl(Boolean(backend));
      setTestResult(null);
      const custom = Boolean(backend) && healthPathWasSet(backend!);
      setOverrideHealth(custom);
      // Locked, the field shows what is really probed: the provider's own path (Ollama and Gemini ignored an old one).
      if (backend && !custom && backend.provider_type !== CUSTOM_PROVIDER) setForm((f) => ({ ...f, health_check_path: PROVIDER_META[backend.provider_type].healthPath }));
      setErrors([]);
      setClearKey(false);
      setClearToken(false);
      setShowKey(false);
      setCapsTouched(false);
      setTab(0);
      setTriedSaving(false);
      setFocusField(null);
      setDiscovery(null);
    }
    // the matrix is read when the form opens; a late one is folded in below
  }, [open, backend]);

  // Each tab starts at its first field (Name; the first capability that can be ticked), a failed save at the field to fix.
  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => {
      const target = focusField ? document.getElementById(focusField.id) : tabPanel.current?.querySelector<HTMLElement>(tab === 0 ? "#b-name" : "input:not([disabled]), button:not([disabled])");
      target?.focus();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [open, tab, focusField]);

  // The capability matrix arrived after the form opened: a new server's untouched ticks follow its provider's default.
  useEffect(() => {
    if (open && !backend && matrix && !capsTouched) setForm((f) => ({ ...f, capabilities: defaultCapabilities(f.provider_type, matrix) }));
  }, [matrix]);

  const meta = useMemo(() => PROVIDER_META[form.provider_type], [form.provider_type]);
  const dropped = droppedSecrets(backend, form, clearKey, clearToken);
  // What the edited server is sent now: it may keep that while its provider stays, even what the matrix no longer offers.
  const kept = useMemo(() => (backend && form.provider_type === backend.provider_type ? capabilitiesOf(backend, matrix) : []), [backend, form.provider_type, matrix]);
  const allowed = providerCapabilities(form.provider_type, matrix);
  const problems = triedSaving ? tabProblems(form, matrix, kept) : [[], []];
  const messages = [...problems.flat().map((p) => p.message), ...errors];
  const update = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm((f) => ({ ...f, [key]: value }));

  // The provider drives what presets used to: its address placeholder, its health path and its default capabilities.
  const onProviderChange = (value: ProviderType) => {
    const provider = PROVIDER_META[value];
    setOverrideHealth(false);
    setTestResult(null);
    setForm((f) => ({
      ...f,
      provider_type: value,
      // Cloud providers have one well-known API base; local servers stay empty until the admin types an address.
      base_url: touchedUrl && f.base_url.trim() ? f.base_url : provider.defaultBaseUrl,
      health_check_path: provider.healthPath,
      capabilities: backend && value === backend.provider_type ? capabilitiesOf(backend, matrix) : defaultCapabilities(value, matrix),
    }));
    setCapsTouched(false);
  };

  const toggleCapability = (capability: Capability, on: boolean) => {
    setCapsTouched(true);
    setForm((f) => ({ ...f, capabilities: CAPABILITIES.filter((c) => (c === capability ? on : f.capabilities.includes(c))) }));
  };

  const testConnection = async () => {
    if (!/^https?:\/\//.test(form.base_url.trim())) {
      setErrors(["Enter a Base URL starting with http:// or https:// before testing."]);
      return;
    }
    setErrors([]);
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(
        await api.backends.testConfig({
          provider: form.provider_type,
          base_url: form.base_url.trim(),
          health_check_path: form.health_check_path.trim() || null,
          health_check_path_custom: overrideHealth,
          api_key: form.api_key || null,
          backend_id: backend?.id ?? null,
        }),
      );
    } catch (err) {
      setTestResult({ ok: false, status: "OFFLINE", latency_ms: null, detail: err instanceof ApiError ? err.message : "Connection test failed", discovered_models: [] });
    } finally {
      setTesting(false);
    }
  };
  // ---- the Models section: asked for with the Connection tab's settings through the Test Connection probe (nothing is saved).
  // A stored API key goes along only while the address and provider are the saved ones (the server checks it too).
  const moved = Boolean(backend) && (form.base_url.trim().replace(/\/+$/, "") !== backend!.base_url || form.provider_type !== backend!.provider_type);
  const reuseKey = Boolean(backend) && !moved && !clearKey;
  const keyNote = backend?.has_api_key && !form.api_key && (moved || clearKey) ? "The stored API key is not used to ask this server (its address or provider changed, or it is being removed): enter the key above to list models with it." : undefined;
  const validUrl = /^https?:\/\/\S+/.test(form.base_url.trim());
  const [discovery, setDiscovery] = useState<Discovery | null>(null);
  const discoveryKey = JSON.stringify([form.provider_type, form.base_url.trim(), form.api_key, form.health_check_path.trim(), overrideHealth, reuseKey ? backend?.id : null]);
  const latestKey = useRef(discoveryKey);
  latestKey.current = discoveryKey;
  const discover = useCallback(
    (force: boolean) => {
      // the same settings are asked once (a failure too): only Refresh asks again
      if (!force && discovery?.key === discoveryKey) return;
      const key = discoveryKey;
      setDiscovery({ key, status: "loading" });
      api.backends
        .testConfig({ provider: form.provider_type, base_url: form.base_url.trim(), health_check_path: form.health_check_path.trim() || null, health_check_path_custom: overrideHealth, api_key: form.api_key || null, backend_id: reuseKey ? backend!.id : null })
        .then((result) => latestKey.current === key && setDiscovery({ key, status: "done", result }))
        .catch((err) => latestKey.current === key && setDiscovery({ key, status: "failed", error: err instanceof ApiError ? err.message : "the request failed" }));
    },
    [discovery, discoveryKey, form.provider_type, form.base_url, form.health_check_path, form.api_key, overrideHealth, reuseKey, backend],
  );

  const locked = healthPathLocked(form.provider_type, overrideHealth);
  const healthInput = useRef<HTMLInputElement>(null);
  /** The lock: the field opens for a path of the admin's own, which is then probed for every provider. */
  const unlockHealth = () => {
    setOverrideHealth(true);
    window.setTimeout(() => healthInput.current?.focus(), 0);
  };
  /** "Reset to provider default": the provider's own path, locked again (the flag is cleared on save). */
  const resetHealth = () => {
    setOverrideHealth(false);
    setForm((f) => ({ ...f, health_check_path: PROVIDER_META[f.provider_type].healthPath }));
  };

  const showTab = (target: BackendTab) => {
    setFocusField(null);
    setTab(target);
  };

  const submit = async () => {
    // Both tabs are checked: the first one with a problem is shown, at the field to fix.
    const found = tabProblems(form, matrix, kept);
    setTriedSaving(true);
    setErrors([]);
    if (advancedWolProblems(form).length) setAdvanced(true); // never hide the field that needs fixing
    const first = found.findIndex((p) => p.length > 0);
    if (first >= 0) {
      setTab(first as BackendTab);
      setFocusField({ id: found[first][0].field });
      return;
    }
    setSaving(true);
    try {
      const base: BackendInput = {
        name: form.name.trim(),
        provider_type: form.provider_type,
        base_url: form.base_url.trim(),
        // an unlocked field left empty means the provider's own path
        health_check_path: form.health_check_path.trim() || meta.healthPath,
        health_check_path_custom: overrideHealth && Boolean(form.health_check_path.trim()),
        wol_enabled: form.wol_enabled,
        mac_address: form.mac_address.trim() || null,
        broadcast_ip: form.broadcast_ip.trim() || "255.255.255.255",
        wol_port: Number(form.wol_port),
        wol_webhook_url: form.wol_webhook_url.trim() || null,
        wol_timeout_seconds: Number(form.wol_timeout_seconds),
        wol_check_interval_seconds: Number(form.wol_check_interval_seconds) || 60,
        max_concurrent_requests: concurrencyLimit(form.max_concurrent),
        capabilities: capabilitiesForSave(form.provider_type, form.capabilities, matrix),
        manual_models: cleanModelRows(form.manual_models).length ? cleanModelRows(form.manual_models) : null,
      };
      let saved: Backend;
      if (backend) {
        const patch: Partial<BackendInput> = { ...base };
        if (form.api_key) patch.api_key = form.api_key;
        else if (clearKey) patch.api_key = "";
        if (form.wol_webhook_token) patch.wol_webhook_token = form.wol_webhook_token;
        else if (clearToken) patch.wol_webhook_token = "";
        saved = await api.backends.update(backend.id, patch);
      } else {
        saved = await api.backends.create({ ...base, api_key: form.api_key || null, wol_webhook_token: form.wol_webhook_token || null });
      }
      onSaved(saved);
      onOpenChange(false);
    } catch (err) {
      const message = err instanceof ApiError ? err.message : "Unexpected error while saving.";
      if (/MAC address/i.test(message)) setAdvanced(true); // auto-detection failed: the MAC field is in Advanced
      setErrors([message]);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{backend ? `Edit ${backend.name}` : "Add backend server"}</DialogTitle>
          <DialogDescription>Inference servers and cloud providers RMT can route to. Credentials are encrypted at rest.</DialogDescription>
        </DialogHeader>
        <BackendTabs tab={tab} invalid={problems.map((p) => p.length > 0)} onSelect={showTab} />
        <form
          className="grid gap-5"
          onSubmit={(e) => {
            // the primary button, or Enter in a field: both tabs are checked before anything is saved
            e.preventDefault();
            void submit();
          }}
        >
          <div
            ref={tabPanel}
            id={`backend-tab-panel-${tab}`}
            role="tabpanel"
            aria-labelledby={`backend-tab-${tab}`}
            className="grid gap-5"
            data-testid={`backend-tab-${tab === 0 ? "connection" : "capabilities"}`}
          >
            {tab === 0 ? (
              <>
                {backend && (
                  <div className="grid gap-1.5">
                    <Label htmlFor="b-avatar">Avatar</Label>
                    <AvatarUpload
                      id="b-avatar"
                      url={avatarUrl}
                      label={`${backend.name} avatar`}
                      className="rounded-xl"
                      fallback={<ProviderIcon provider={backend.provider_type} className="h-12 w-12 text-lg" />}
                      onUpload={async (file) => {
                        const saved = await api.backends.uploadAvatar(backend.id, file);
                        setAvatarUrl(saved.avatar_url ?? null);
                        onAvatarChanged?.(saved);
                      }}
                      onRemove={async () => {
                        const saved = await api.backends.removeAvatar(backend.id);
                        setAvatarUrl(null);
                        onAvatarChanged?.(saved);
                      }}
                    />
                  </div>
                )}
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="grid gap-1.5">
                    <Label htmlFor="b-name">Name</Label>
                    <Input id="b-name" value={form.name} onChange={(e) => update("name", e.target.value)} placeholder="gpu-box-01" />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="b-provider">Provider</Label>
                    <ProviderPicker id="b-provider" value={form.provider_type} onChange={onProviderChange} matrix={matrix} />
                  </div>
                  {meta.hint && (
                    <p className="text-[11px] text-muted-foreground sm:col-span-2" data-testid="provider-hint">
                      {meta.hint}
                    </p>
                  )}
                  <div className="grid gap-1.5 sm:col-span-2">
                    <Label htmlFor="b-url">Base URL</Label>
                    <Input
                      id="b-url"
                      value={form.base_url}
                      onChange={(e) => {
                        setTouchedUrl(true);
                        setTestResult(null);
                        update("base_url", e.target.value);
                      }}
                      placeholder={meta.placeholderUrl}
                      className="font-mono placeholder:text-muted-foreground/60"
                    />
                    {baseUrlPathWarning(form.base_url) && (
                      <p role="note" data-testid="base-url-warning" className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-300">
                        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                        <span>{baseUrlPathWarning(form.base_url)}</span>
                      </p>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                      <Button type="button" variant="secondary" size="sm" onClick={() => void testConnection()} disabled={testing || saving}>
                        {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Radar className="h-3.5 w-3.5" />} Test Connection
                      </Button>
                      {testResult && (
                        <span
                          role="status"
                          data-testid="test-connection-result"
                          className={cn(
                            "inline-flex max-w-full items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium",
                            testResult.ok ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400" : "border-red-500/40 bg-red-500/10 text-red-500",
                          )}
                        >
                          {testResult.ok ? <CheckCircle2 className="h-3.5 w-3.5 shrink-0" /> : <XCircle className="h-3.5 w-3.5 shrink-0" />}
                          <span className="truncate">{testResult.detail}</span>
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="b-health">Health check path</Label>
                    <div className="relative">
                      <Input
                        ref={healthInput}
                        id="b-health"
                        value={form.health_check_path}
                        onChange={(e) => update("health_check_path", e.target.value)}
                        readOnly={locked}
                        disabled={locked}
                        aria-readonly={locked}
                        aria-describedby="b-health-note"
                        className={cn("font-mono", form.provider_type !== CUSTOM_PROVIDER && "pr-9", locked && "bg-muted/50 text-muted-foreground cursor-not-allowed")}
                      />
                      {form.provider_type !== CUSTOM_PROVIDER && (
                        <button
                          type="button"
                          onClick={locked ? unlockHealth : undefined}
                          disabled={!locked}
                          className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground enabled:hover:text-foreground disabled:cursor-default"
                          aria-label={locked ? "Unlock health check path" : "Health check path unlocked"}
                          title={locked ? `Locked to the ${meta.label} default: click to set a path of your own` : "A path of your own: it is probed instead of the provider's"}
                        >
                          {locked ? <Lock className="h-3.5 w-3.5" /> : <Unlock className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />}
                        </button>
                      )}
                    </div>
                    <div id="b-health-note" className="flex flex-wrap items-center gap-x-2 text-[11px] text-muted-foreground">
                      {form.provider_type === CUSTOM_PROVIDER ? (
                        <span>The path RMT checks to see the server is up.</span>
                      ) : locked ? (
                        <span>{meta.label} default</span>
                      ) : (
                        <>
                          <span>Custom path: probed instead of the {meta.label} default ({meta.healthPath}).</span>
                          <button type="button" className="font-medium text-foreground underline-offset-2 hover:underline" onClick={resetHealth}>
                            Reset to provider default
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="b-key">API key {meta.cloud ? "" : "(optional)"}</Label>
                    <div className="relative">
                      <Input
                        id="b-key"
                        type={showKey ? "text" : "password"}
                        value={form.api_key}
                        onChange={(e) => update("api_key", e.target.value)}
                        placeholder={backend?.has_api_key ? "•••••••• stored — leave blank to keep" : meta.cloud ? "sk-…" : "none"}
                        className="pr-9 font-mono"
                        autoComplete="off"
                      />
                      <button type="button" onClick={() => setShowKey((s) => !s)} className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground" aria-label="Toggle key visibility">
                        {showKey ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                      </button>
                    </div>
                    {backend?.has_api_key && (
                      <label className="flex items-center gap-2 text-xs text-muted-foreground">
                        <input type="checkbox" checked={clearKey} onChange={(e) => setClearKey(e.target.checked)} className="accent-emerald-500" />
                        Remove stored key
                      </label>
                    )}
                    {dropped.apiKey && (
                      <p role="status" className="text-xs text-amber-600 dark:text-amber-400">
                        The stored key is only sent to the address and provider it was saved for: saving this change removes it. Enter the key again to keep one.
                      </p>
                    )}
                  </div>
                </div>

                <div className="grid gap-1.5">
                  <Label htmlFor="b-concurrency">Max Concurrent Requests (optional)</Label>
                  <Input id="b-concurrency" inputMode="numeric" value={form.max_concurrent} onChange={(e) => update("max_concurrent", e.target.value)} placeholder="unlimited" className="font-mono" />
                  <p className="text-[11px] text-muted-foreground">At most this many requests reach the server at once, for engines that slow down under parallel batching. Further requests go to a fallback, another group member or race candidate first; with nowhere else to go they wait in a queue at the gateway (first come, first served) until a slot frees. Empty or 0 = unlimited.</p>
                </div>

                <div className="rounded-lg border border-border bg-background/40 p-4">
                  <div className="flex items-center justify-between gap-3">
                    <div>
                      <div className="text-sm font-medium">Supports Wake-on-LAN</div>
                      <div className="text-xs text-muted-foreground">This server can be woken remotely via Magic Packet (UDP) or webhook when sleeping.</div>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      {form.wol_enabled && (
                        <Button type="button" variant="ghost" size="sm" onClick={() => setAdvanced((a) => !a)} aria-expanded={advanced} aria-controls={advanced ? "wol-advanced" : undefined}>
                          Advanced <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", advanced && "rotate-180")} />
                        </Button>
                      )}
                      <Switch checked={form.wol_enabled} onCheckedChange={(v) => update("wol_enabled", v)} aria-label="Supports Wake-on-LAN" />
                    </div>
                  </div>
                  {form.wol_enabled && (
                    <div className="mt-3 text-xs text-muted-foreground" data-testid="wol-summary">
                      Works out of the box: standard UDP magic packet to <code className="font-mono">{hostPort(form.broadcast_ip || "255.255.255.255", form.wol_port || "9")}</code>
                      {" · "}
                      {form.mac_address.trim() ? (
                        <>
                          MAC <code className="font-mono">{form.mac_address.trim().toUpperCase()}</code>
                        </>
                      ) : (
                        "MAC address detected automatically when saved (server must be online on the same LAN)"
                      )}
                      {form.wol_webhook_url.trim() ? " · plus webhook relay" : ""}
                    </div>
                  )}
                  {form.wol_enabled && (
                    <div className="mt-3 flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300" role="note">
                      <Lightbulb className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>
                        <strong>Tip:</strong> Ensure your server's network card is set to wake only on Magic Packets (<code className="font-mono">sudo ethtool -s &lt;nic&gt; wol g</code>) so normal LAN
                        traffic doesn't wake it. RMT only probes WoL servers with a bare TCP connect (no HTTP) every sleep-safe interval, so idle-shutdown timers are not reset.
                      </span>
                    </div>
                  )}
                  {form.wol_enabled && advanced && (
                    <div id="wol-advanced" className="mt-4 grid gap-4 border-t border-border pt-4 sm:grid-cols-2" data-testid="wol-advanced">
                      <div className="grid gap-1.5">
                        <Label htmlFor="b-mac">MAC address</Label>
                        <Input id="b-mac" value={form.mac_address} onChange={(e) => update("mac_address", e.target.value)} placeholder="auto-detect" className="font-mono uppercase placeholder:normal-case" />
                      </div>
                      <div className="grid grid-cols-[1fr_90px] gap-2">
                        <div className="grid gap-1.5">
                          <Label htmlFor="b-bcast">Broadcast IP</Label>
                          <Input id="b-bcast" value={form.broadcast_ip} onChange={(e) => update("broadcast_ip", e.target.value)} className="font-mono" />
                        </div>
                        <div className="grid gap-1.5">
                          <Label htmlFor="b-port">UDP port</Label>
                          <Input id="b-port" value={form.wol_port} onChange={(e) => update("wol_port", e.target.value)} className="font-mono" />
                        </div>
                      </div>
                      <div className="grid gap-1.5 sm:col-span-2">
                        <Label htmlFor="b-hook">Webhook / relay URL (Kubernetes-friendly, optional)</Label>
                        <Input id="b-hook" value={form.wol_webhook_url} onChange={(e) => update("wol_webhook_url", e.target.value)} placeholder="https://lan-relay.local/wake" className="font-mono" />
                      </div>
                      <div className="grid gap-1.5">
                        <Label htmlFor="b-hook-token">Webhook bearer token</Label>
                        <Input
                          id="b-hook-token"
                          type="password"
                          value={form.wol_webhook_token}
                          onChange={(e) => update("wol_webhook_token", e.target.value)}
                          placeholder={backend?.has_webhook_token ? "•••••••• stored — leave blank to keep" : "optional"}
                          className="font-mono"
                          autoComplete="off"
                        />
                        {backend?.has_webhook_token && (
                          <label className="flex items-center gap-2 text-xs text-muted-foreground">
                            <input type="checkbox" checked={clearToken} onChange={(e) => setClearToken(e.target.checked)} className="accent-emerald-500" />
                            Remove stored token
                          </label>
                        )}
                        {dropped.webhookToken && (
                          <p role="status" className="text-xs text-amber-600 dark:text-amber-400">
                            The stored token is only sent to the webhook URL it was saved for: saving this change removes it. Enter the token again to keep one.
                          </p>
                        )}
                      </div>
                      <div className="grid grid-cols-2 gap-2">
                        <div className="grid gap-1.5">
                          <Label htmlFor="b-timeout">Wake timeout (s)</Label>
                          <Input id="b-timeout" value={form.wol_timeout_seconds} onChange={(e) => update("wol_timeout_seconds", e.target.value)} className="font-mono" />
                        </div>
                        <div className="grid gap-1.5">
                          <Label htmlFor="b-interval">Sleep-safe check (s)</Label>
                          <Input id="b-interval" value={form.wol_check_interval_seconds} onChange={(e) => update("wol_check_interval_seconds", e.target.value)} className="font-mono" title="How often RMT performs a bare TCP connect check while this server may be sleeping" />
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              </>
            ) : (
              <>
                <fieldset className="rounded-lg border border-border bg-background/40 p-4" data-testid="capabilities">
                  <legend className="px-1 text-sm font-medium">Capabilities</legend>
                  <p className="text-xs text-muted-foreground">What RMT may send this server. Requests for anything else never reach it: routing rules and Smart Auto-Routing skip it for those endpoints.</p>
                  <div className="mt-3 grid gap-2 sm:grid-cols-2">
                    {CAPABILITIES.map((capability) => {
                      const offered = allowed.includes(capability);
                      // stored before the capability matrix stopped offering it: still sent, so it stays tickable here
                      const outdated = !offered && kept.includes(capability);
                      const info = CAPABILITY_META[capability];
                      const reason = offered ? "" : capabilityReason(form.provider_type, capability, matrix) || `${meta.label} servers cannot serve this`;
                      const describedBy = `b-cap-${capability}-note`;
                      return (
                        <label
                          key={capability}
                          className={cn("flex items-start gap-2 text-sm", !offered && !outdated && "cursor-not-allowed opacity-50")}
                          title={offered ? info.endpoints : reason}
                          data-testid={`capability-option-${capability}`}
                        >
                          <input
                            id={`b-cap-${capability}`}
                            type="checkbox"
                            className="mt-0.5 accent-emerald-500"
                            checked={form.capabilities.includes(capability)}
                            disabled={!offered && !outdated}
                            onChange={(e) => toggleCapability(capability, e.target.checked)}
                            aria-label={info.label}
                            aria-describedby={describedBy}
                          />
                          <span className="min-w-0">
                            <span aria-hidden>{info.icon}</span> {info.label}
                            {offered ? (
                              <span id={describedBy} className="block font-mono text-[10px] text-muted-foreground">
                                {info.endpoints}
                              </span>
                            ) : outdated ? (
                              <span id={describedBy} className="block text-[10px] text-amber-600 dark:text-amber-400" data-testid={`capability-outdated-${capability}`}>
                                Kept from an earlier setup: {reason}. Untick it to stop sending these requests here.
                              </span>
                            ) : (
                              <span id={describedBy} className="block text-[10px] text-muted-foreground">
                                {reason}
                              </span>
                            )}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                </fieldset>
                <BackendModels
                  provider={form.provider_type}
                  capabilities={form.capabilities}
                  validUrl={validUrl}
                  discovery={discovery}
                  onDiscover={discover}
                  keyNote={keyNote}
                  lastSeen={backend && !moved ? backend.discovered_models : undefined}
                  rows={form.manual_models}
                  onRowsChange={(rows) => update("manual_models", rows)}
                />
              </>
            )}
          </div>

          {messages.length > 0 && (
            <ul className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500" role="alert">
              {messages.map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
              Cancel
            </Button>
            {/* The form's only submit button, the same element on both tabs: no other click can turn into a save. */}
            <Button type="submit" disabled={saving}>
              {saving && <Loader2 className="h-4 w-4 animate-spin" />}
              {backend ? "Save changes" : "Add backend"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** The tabs of the dialog, both always reachable; after a failed save, a tab with something to fix is marked. */
function BackendTabs({ tab, invalid, onSelect }: { tab: BackendTab; invalid: boolean[]; onSelect: (tab: BackendTab) => void }) {
  return (
    <div role="tablist" aria-label="Backend settings" className="flex gap-1 rounded-lg border border-border bg-muted/40 p-1" data-testid="backend-tabs">
      {BACKEND_TABS.map((label, i) => (
        <button
          key={label}
          id={`backend-tab-${i}`}
          type="button"
          role="tab"
          aria-selected={tab === i}
          aria-controls={tab === i ? `backend-tab-panel-${i}` : undefined}
          tabIndex={tab === i ? 0 : -1}
          onClick={() => onSelect(i as BackendTab)}
          onKeyDown={(e) => {
            if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
            e.preventDefault();
            const other = (tab === 0 ? 1 : 0) as BackendTab;
            onSelect(other);
            document.getElementById(`backend-tab-${other}`)?.focus();
          }}
          className={cn("flex flex-1 items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium transition-colors", tab === i ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}
        >
          {label}
          {invalid[i] && (
            <>
              <AlertCircle className="h-3.5 w-3.5 shrink-0 text-red-500" aria-hidden data-testid={`backend-tab-problem-${i}`} />
              <span className="sr-only"> (needs fixing)</span>
            </>
          )}
        </button>
      ))}
    </div>
  );
}
