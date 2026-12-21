import { AlertTriangle, Loader2, Radio, Save } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { FieldHint, SubmitBlockers } from "@/components/FormHints";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, type ApiKey, type Emulation, type EmulationKind, type EmulationStatus, type EmulationVisible, type UserWithUsage, type WyomingOptions } from "@/lib/api";
import {
  allowListAdmits,
  cidrProblem,
  clientAddress,
  clientAddressHint,
  draftOf,
  emulationProblems,
  actingWarning,
  exposureLines,
  formatVoiceSpeakers,
  isDockerGateway,
  parseVoiceSpeakers,
  patchOf,
  speakerWarnings,
  statusSummary,
  visibleLines,
  withAllowed,
  type EmulationDraft,
  type StatusTone,
} from "@/lib/emulation";
import { hostPort } from "@/lib/hosts";
import { cn } from "@/lib/utils";

const POLL_MS = 10_000;
const fieldClass = "h-9 w-full rounded-md border border-input bg-background px-2 text-sm text-foreground disabled:opacity-60";
const TONE_BADGE: Record<StatusTone, "muted" | "success" | "warning" | "destructive"> = { off: "muted", ok: "success", warn: "warning", error: "destructive" };
const DESCRIPTIONS: Record<EmulationKind, string> = {
  ollama: "Clients that only speak Ollama's API (Home Assistant's Ollama integration, Ollama apps) use RMT's routing, fallback, Wake-on-LAN, access lists, quotas and logging.",
  wyoming: "One Wyoming service offering speech to text and text to speech (Home Assistant's voice pipeline), routed like /v1/audio requests.",
};

type NumberOption = { key: string; label: string; min: number; max: number; hint?: string };
const OLLAMA_NUMBERS: NumberOption[] = [
  { key: "max_connections", label: "Max connections", min: 1, max: 256, hint: "Open at once, idle ones included; more are refused." },
  { key: "max_connections_per_address", label: "Max connections per address", min: 1, max: 256 },
  { key: "max_body_mb", label: "Max request body (MB)", min: 1, max: 200, hint: "Images travel inside the JSON body." },
];
const WYOMING_NUMBERS: NumberOption[] = [
  { key: "max_audio_seconds", label: "Max audio (seconds)", min: 5, max: 600, hint: "Speech to text input, and speech per sentence." },
  { key: "max_text_chars", label: "Max text per reply (characters)", min: 100, max: 100000 },
  { key: "max_sentence_chars", label: "Max sentence (characters)", min: 50, max: 10000 },
  { key: "max_session_sentences", label: "Max sentences per reply", min: 1, max: 500 },
  { key: "idle_timeout_s", label: "Idle timeout (seconds)", min: 5, max: 600 },
  { key: "session_idle_timeout_s", label: "Idle timeout inside a streamed reply (seconds)", min: 10, max: 600, hint: "A slow local LLM may pause mid-answer, e.g. for a tool call." },
  { key: "max_connection_s", label: "Max connection time (seconds)", min: 30, max: 3600 },
  { key: "max_connections", label: "Max connections", min: 1, max: 64 },
];

/** Settings → Emulate other providers: one card per emulation, every one off until an admin turns it on. `isAdmin`:
 * the viewer may act on what the cards report (e.g. allow a refused address). */
export function EmulationSection({ reservedPorts, isAdmin = false }: { reservedPorts: number[]; isAdmin?: boolean }) {
  const [cards, setCards] = useState<Emulation[] | null>(null);
  const [users, setUsers] = useState<UserWithUsage[]>([]);
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const listing = await api.emulations.list();
      setCards(Array.isArray(listing?.emulations) ? listing.emulations : []);
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof ApiError ? err.message : "Could not load the emulations");
    }
  }, []);

  useEffect(() => {
    void refresh();
    void api.users.list().then((u) => setUsers(Array.isArray(u) ? u : []), () => setUsers([]));
    void api.keys.list().then((k) => setKeys(Array.isArray(k) ? k : []), () => setKeys([]));
    const timer = window.setInterval(() => void refresh(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [refresh]);

  if (loadError && !cards) return <p role="alert" className="text-sm text-amber-600 dark:text-amber-400">{loadError}</p>;
  if (!cards) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading emulations…
      </div>
    );
  }
  return (
    <div className="grid gap-5">
      {cards.map((card) => (
        <EmulationCard
          key={card.kind}
          card={card}
          users={users}
          keys={keys}
          reservedPorts={reservedPorts}
          isAdmin={isAdmin}
          onSaved={(saved) => setCards((all) => all?.map((c) => (c.kind === saved.kind ? saved : c)) ?? null)}
        />
      ))}
    </div>
  );
}

function EmulationCard({ card, users, keys, reservedPorts, isAdmin, onSaved }: { card: Emulation; users: UserWithUsage[]; keys: ApiKey[]; reservedPorts: number[]; isAdmin: boolean; onSaved: (card: Emulation) => void }) {
  const [draft, setDraft] = useState<EmulationDraft>(() => draftOf(card));
  const [allowing, setAllowing] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const savedVersion = useRef(card.updated_at);
  const baseline = useRef(draftOf(card));
  const id = (field: string) => `emu-${card.kind}-${field}`;

  // A save elsewhere (another admin, another browser): take it, unless this card has unsaved edits.
  useEffect(() => {
    if (card.updated_at === savedVersion.current) return;
    savedVersion.current = card.updated_at;
    const fresh = draftOf(card);
    setDraft((current) => (JSON.stringify(current) === JSON.stringify(baseline.current) ? fresh : current));
    baseline.current = fresh;
  }, [card]);

  const problems = useMemo(() => emulationProblems(draft, card, reservedPorts), [draft, card, reservedPorts]);
  const problem = (field: string) => problems.find((p) => p.field === field)?.message;
  const actingLabel = useMemo(() => {
    const [kind, value] = draft.acting.split(":");
    if (kind === "user") return `user '${users.find((u) => u.id === Number(value))?.username ?? card.acting_name ?? value}'`;
    if (kind === "key") return `API key '${keys.find((k) => k.id === Number(value))?.name ?? card.acting_name ?? value}'`;
    return null;
  }, [draft.acting, users, keys, card.acting_name]);
  const summary = statusSummary(card.status);
  const addressHint = clientAddressHint(draft, window.location.hostname);
  const set = (patch: Partial<EmulationDraft>) => {
    setSaved(false);
    setDraft((d) => ({ ...d, ...patch }));
  };
  const setOption = (key: string, value: unknown) => set({ options: { ...draft.options, [key]: value } });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (problems.length) return;
    setSaving(true);
    setError(null);
    try {
      const result = await api.emulations.update(card.kind, patchOf(draft));
      savedVersion.current = result.updated_at;
      baseline.current = draftOf(result);
      setDraft(baseline.current);
      onSaved(result);
      setSaved(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save");
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} aria-label={card.label} data-testid={`emulation-${card.kind}`} className="grid gap-4 rounded-xl border border-border bg-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <Radio className="h-4 w-4 text-muted-foreground" /> {card.label}
          </h3>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{DESCRIPTIONS[card.kind]}</p>
        </div>
        <div className="flex items-center gap-3">
          <Badge variant={TONE_BADGE[summary.tone]} data-testid={`emulation-${card.kind}-status`} className="max-w-[22rem] whitespace-normal">
            {summary.text}
          </Badge>
          <Switch id={id("enabled")} aria-label={`Enable the ${card.label} emulation`} checked={draft.enabled} onCheckedChange={(v) => set({ enabled: v })} />
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Bind address" htmlFor={id("bind")} hint={problem("bind_host")}>
          <Input id={id("bind")} className="font-mono" value={draft.bind_host} onChange={(e) => set({ bind_host: e.target.value })} placeholder="0.0.0.0" />
        </Field>
        <Field label={`Port (default ${card.default_port})`} htmlFor={id("port")} hint={problem("port")}>
          <Input id={id("port")} className="font-mono" inputMode="numeric" value={draft.port} onChange={(e) => set({ port: e.target.value })} />
        </Field>
        <Field label="Authentication" htmlFor={id("auth")} hint={problem("auth_mode")}>
          <select id={id("auth")} className={fieldClass} value={draft.auth_mode} disabled={card.auth_modes.length < 2} onChange={(e) => set({ auth_mode: e.target.value as EmulationDraft["auth_mode"] })}>
            {card.auth_modes.includes("api_key") && <option value="api_key">RMT API key required</option>}
            <option value="none">None: the allow-list decides</option>
          </select>
          {card.kind === "wyoming" && <p className="text-xs text-muted-foreground">The Wyoming protocol has no authentication, so the allow-list is what decides who may connect.</p>}
        </Field>
        <Field label="Acts as" htmlFor={id("acting")} hint={problem("acting")}>
          <select id={id("acting")} className={fieldClass} value={draft.acting} disabled={draft.auth_mode === "api_key"} onChange={(e) => set({ acting: e.target.value })}>
            <option value="">Nobody chosen</option>
            <optgroup label="Users">
              {users.map((u) => (
                <option key={`u${u.id}`} value={`user:${u.id}`}>
                  {u.username}
                  {u.role === "admin" ? " (admin: no limits)" : ""}
                </option>
              ))}
            </optgroup>
            <optgroup label="API keys">
              {keys.map((k) => (
                <option key={`k${k.id}`} value={`key:${k.id}`}>
                  {k.name}
                  {k.username ? ` (${k.username})` : ""}
                </option>
              ))}
            </optgroup>
          </select>
          <p className="text-xs text-muted-foreground">
            {draft.auth_mode === "api_key" ? "Every request brings its own key, whose access and quotas apply." : "Requests without a key run as this user or key: its model access, quotas, rate limits and logging apply."}
          </p>
          {card.identity_missing && (
            <p role="alert" className="text-xs text-amber-600 dark:text-amber-400">
              The {card.acting_kind === "key" ? "API key" : "user"} this emulation acted as was deleted: every request is refused until you choose another.
            </p>
          )}
        </Field>
      </div>

      <Field label="Allow-list (one address or network per line)" htmlFor={id("allow")} hint={problem("allow_cidrs")}>
        <textarea id={id("allow")} rows={3} className={cn(fieldClass, "h-auto py-2 font-mono")} value={draft.allow} onChange={(e) => set({ allow: e.target.value })} placeholder={"192.168.1.20\n10.0.0.0/24"} />
        <p className="text-xs text-muted-foreground">
          Checked against the connecting address before anything is read. {draft.auth_mode === "api_key"
            ? "Empty: anyone who can reach the port can connect and try keys (requests without a valid key are refused before their body is read). List your clients' addresses when you can."
            : "Required without authentication."}
        </p>
      </Field>

      <div role="note" aria-label="Effective exposure" data-testid={`emulation-${card.kind}-exposure`} className="grid gap-1.5 rounded-md border border-border bg-muted/40 p-3 text-xs leading-relaxed text-muted-foreground">
        {exposureLines(draft, card, actingLabel, actingWarning(draft.acting, users, keys)).map((line) => (
          <p key={line}>{line}</p>
        ))}
        {draft.enabled && (
          <p className="text-foreground">
            Enter in Home Assistant: <code className="break-all font-mono">{clientAddress(card, draft, window.location.hostname)}</code>
          </p>
        )}
        {draft.enabled && addressHint && <p data-testid={`emulation-${card.kind}-address-hint`}>{addressHint}</p>}
      </div>

      <VisiblePreview card={card} acting={draft.auth_mode === "api_key" ? null : draft.acting} keys={keys} id={id} />

      <StatusDetails card={card} canAllow={(r) => isAdmin && r.code === "not_allowed" && !cidrProblem(r.ip) && !allowListAdmits(draft.allow, draft.auth_mode, r.ip)} onAllow={setAllowing} />
      <ConfirmDialog
        open={allowing !== null}
        onOpenChange={(open) => !open && setAllowing(null)}
        title={`Allow ${allowing ?? ""}?`}
        description="It is added to the allow-list below. Nothing changes until you save the card."
        confirmLabel="Add to the allow-list"
        onConfirm={() => {
          if (allowing !== null) set({ allow: withAllowed(draft.allow, allowing) });
          setAllowing(null);
        }}
      >
        {allowing !== null && isDockerGateway(allowing) && (
          <p role="note" className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>
              {allowing} looks like a Docker bridge gateway. When RMT's port is published through Docker, clients can all arrive from this address, so
              allowing it admits everyone who can reach the published port. Host networking keeps every client's own address.
            </span>
          </p>
        )}
      </ConfirmDialog>

      <details className="rounded-md border border-border p-3">
        <summary className="cursor-pointer text-sm font-medium">{card.kind === "ollama" ? "Limits" : "Models, voices and limits"}</summary>
        <div className="mt-3 grid gap-4">
          {card.kind === "wyoming" && <WyomingExtras id={id} options={draft.options as unknown as WyomingOptions} setOption={setOption} />}
          <div className="grid gap-4 sm:grid-cols-2">
            {(card.kind === "ollama" ? OLLAMA_NUMBERS : WYOMING_NUMBERS).map((n) => (
              <Field key={n.key} label={n.label} htmlFor={id(n.key)}>
                <Input id={id(n.key)} type="number" min={n.min} max={n.max} value={String(draft.options[n.key] ?? "")} onChange={(e) => setOption(n.key, e.target.value === "" ? "" : Number(e.target.value))} />
                {n.hint && <p className="text-xs text-muted-foreground">{n.hint}</p>}
              </Field>
            ))}
          </div>
        </div>
      </details>

      <div className="flex flex-wrap items-center justify-end gap-3">
        {error && (
          <span role="alert" className="text-xs text-amber-600 dark:text-amber-400">
            {error}
          </span>
        )}
        {saved && !error && <span className="text-xs text-emerald-600 dark:text-emerald-400">Saved</span>}
        <SubmitBlockers problems={problems} />
        <Button type="submit" disabled={saving || problems.length > 0}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />} Save {card.label}
        </Button>
      </div>
    </form>
  );
}

function WyomingExtras({ id, options, setOption }: { id: (field: string) => string; options: WyomingOptions; setOption: (key: string, value: unknown) => void }) {
  const [speakersText, setSpeakersText] = useState(() => formatVoiceSpeakers(options.voice_speakers ?? {}));
  const warnings = speakerWarnings({ voice_speakers: parseVoiceSpeakers(speakersText), default_speaker: options.default_speaker });
  const list = (value: string) => value.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field label="Speech to text model (blank = the first one available)" htmlFor={id("stt_model")}>
        <Input id={id("stt_model")} className="font-mono" value={options.stt_model} onChange={(e) => setOption("stt_model", e.target.value)} placeholder="whisper-1" />
        <p className="text-xs text-muted-foreground">Home Assistant never names a model when it asks for a transcription.</p>
      </Field>
      <Field label="Default speaker" htmlFor={id("default_speaker")}>
        <Input id={id("default_speaker")} className="font-mono" value={options.default_speaker} onChange={(e) => setOption("default_speaker", e.target.value)} placeholder="alloy" />
        <p className="text-xs text-muted-foreground">Sent as the voice when the client names no speaker (Piper ignores it).</p>
      </Field>
      <Field label="Speech to text languages" htmlFor={id("stt_languages")}>
        <textarea id={id("stt_languages")} rows={2} className={cn(fieldClass, "h-auto py-2 font-mono text-xs")} value={(options.stt_languages ?? []).join(", ")} onChange={(e) => setOption("stt_languages", list(e.target.value))} />
      </Field>
      <Field label="Voice languages (when a voice's name does not tell)" htmlFor={id("tts_languages")}>
        <Input id={id("tts_languages")} className="font-mono" value={(options.tts_languages ?? []).join(", ")} onChange={(e) => setOption("tts_languages", list(e.target.value))} placeholder="en" />
      </Field>
      <Field label="Speakers per voice (voice: speaker, speaker)" htmlFor={id("voice_speakers")}>
        <textarea
          id={id("voice_speakers")}
          rows={3}
          className={cn(fieldClass, "h-auto py-2 font-mono text-xs")}
          value={speakersText}
          placeholder="kokoro: af_bella, am_adam"
          onChange={(e) => {
            setSpeakersText(e.target.value);
            setOption("voice_speakers", parseVoiceSpeakers(e.target.value));
          }}
        />
        <p className="text-xs text-muted-foreground">Advertised to Home Assistant; a speaker not listed for its voice gets the default speaker. Empty: every speaker is passed on.</p>
        {warnings.map((w) => (
          <p key={w} role="note" className="flex items-start gap-1 text-xs text-amber-600 dark:text-amber-400">
            <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" /> {w}
          </p>
        ))}
      </Field>
      <div className="flex items-start justify-between gap-3">
        <div>
          <Label htmlFor={id("streaming")}>Stream speech sentence by sentence</Label>
          <p className="text-xs text-muted-foreground">Home Assistant speaks the first sentence while the LLM still writes; a reply counts as one request.</p>
        </div>
        <Switch id={id("streaming")} checked={Boolean(options.synthesize_streaming)} onCheckedChange={(v) => setOption("synthesize_streaming", v)} />
      </div>
    </div>
  );
}

/** What the emulation would offer a client: as the acting identity, or (`acting` null: each request brings a key) as the
 * key picked here, which is only for this preview. Fetched again when the identity or the saved settings change. */
function VisiblePreview({ card, acting, keys, id }: { card: Emulation; acting: string | null; keys: ApiKey[]; id: (field: string) => string }) {
  const [previewKey, setPreviewKey] = useState("");
  const who = acting ?? (previewKey ? `key:${previewKey}` : "");
  const [result, setResult] = useState<{ who: string; visible: EmulationVisible | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!who) return;
    let live = true;
    api.emulations.visible(card.kind, who).then(
      (visible) => live && setResult({ who, visible, error: null }),
      (err) => live && setResult({ who, visible: null, error: err instanceof ApiError ? err.message : "Could not load what it would see" }),
    );
    return () => {
      live = false;
    };
  }, [card.kind, who, card.updated_at]);
  const shown = result?.who === who ? result : null;
  const lines = shown?.visible ? visibleLines(card.kind, shown.visible) : null;
  return (
    <div data-testid={`emulation-${card.kind}-visible`} className="grid gap-2 text-xs">
      {acting === null && (
        <div className="grid gap-1.5 sm:max-w-sm">
          <Label htmlFor={id("preview-key")}>Key Home Assistant uses</Label>
          <select id={id("preview-key")} className={fieldClass} value={previewKey} onChange={(e) => setPreviewKey(e.target.value)}>
            <option value="">Choose a key</option>
            {keys.map((k) => (
              <option key={k.id} value={String(k.id)}>
                {k.name}
                {k.username ? ` (${k.username})` : ""}
              </option>
            ))}
          </select>
          <p className="text-muted-foreground">Only for this preview: Home Assistant sends its own key.</p>
        </div>
      )}
      {!who && <p className="text-muted-foreground">{acting === null ? "Choose the key Home Assistant uses to see what it gets." : "Choose who it acts as to see what Home Assistant gets."}</p>}
      {shown?.error && <p className="text-amber-600 dark:text-amber-400">{shown.error}</p>}
      {shown?.visible?.refused && <p className="text-amber-600 dark:text-amber-400">{shown.visible.refused}</p>}
      {lines?.groups.map((group) => (
        <details key={group.title} className="rounded-md border border-border px-3 py-2">
          <summary className="cursor-pointer font-medium">{group.title}</summary>
          <ul className="mt-2 grid gap-0.5 font-mono text-muted-foreground">
            {group.names.map((name) => (
              <li key={name} className="break-all">
                {name}
              </li>
            ))}
          </ul>
        </details>
      ))}
      {lines?.warnings.map((warning) => (
        <p key={warning} role="alert" className="flex items-start gap-1.5 text-amber-600 dark:text-amber-400">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> {warning}
        </p>
      ))}
    </div>
  );
}

type Rejection = NonNullable<EmulationStatus["last_rejected"]>;

function StatusDetails({ card, canAllow, onAllow }: { card: Emulation; canAllow: (rejected: Rejection) => boolean; onAllow: (ip: string) => void }) {
  const shown = card.status.filter((s) => s.state !== "off" || s.last_rejected || card.status.length > 1);
  if (!shown.length) return null;
  return (
    <ul aria-label={`${card.label} listeners`} className="grid gap-1 text-xs">
      {shown.map((s) => (
        <li key={s.replica} data-testid={`emulation-${card.kind}-replica`} className="flex flex-wrap gap-x-3 gap-y-0.5 text-muted-foreground">
          <span className="font-mono text-foreground">{s.replica}</span>
          <span>{s.state === "listening" ? `listening on ${hostPort(s.address ?? "", s.port ?? "")}` : s.state}</span>
          {s.state === "listening" && <span>{s.active_connections} open</span>}
          {s.error && <span className="text-red-500 dark:text-red-400">{s.error}</span>}
          {s.last_rejected && (
            <span data-testid={`emulation-${card.kind}-rejected`}>
              Last rejected: {s.last_rejected.ip} ({s.last_rejected.status ? `HTTP ${s.last_rejected.status}: ` : ""}
              {s.last_rejected.reason}) at {new Date(s.last_rejected.at * 1000).toLocaleTimeString()}
            </span>
          )}
          {s.last_rejected && canAllow(s.last_rejected) && (
            <Button type="button" variant="outline" size="sm" className="h-6 px-2 text-xs" onClick={() => onAllow(s.last_rejected!.ip)}>
              Allow this address
            </Button>
          )}
        </li>
      ))}
    </ul>
  );
}

function Field({ label, htmlFor, hint, children }: { label: string; htmlFor: string; hint?: string; children: ReactNode }) {
  return (
    <div className="grid content-start gap-1.5">
      <Label htmlFor={htmlFor}>{label}</Label>
      {children}
      <FieldHint message={hint} />
    </div>
  );
}
