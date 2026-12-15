import { useEffect, useMemo, useState } from "react";
import { Copy, Eraser, KeyRound, Plus, SlidersHorizontal, X } from "lucide-react";
import { FieldHint, SubmitBlockers } from "@/components/FormHints";
import { ProviderIcon } from "@/components/ProviderIcon";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import {
  appliedSentence,
  B64_EXTRA_BODY,
  draftFromSettings,
  extraBodyPlaceholder,
  headerNameProblem,
  headerValueProblem,
  isMasked,
  listWords,
  MASK,
  MAX_HEADERS,
  MODE_HINTS,
  MODE_LABELS,
  newHeaderDraft,
  PARAM_SPECS,
  parseExtraBody,
  parseParamValue,
  partsFor,
  partsSummary,
  providerNotes,
  settingsFromDraft,
  takesChat,
  THINKING_LEVELS,
  TYPE_NOUNS,
  type HeaderDraft,
  type SettingsDraft,
  type SettingsPart,
} from "@/lib/advanced";
import type { Backend, Capability, ParamName, SettingMode, TargetSettings, ThinkingLevel } from "@/lib/api";
import { CAPABILITY_META } from "@/lib/media";
import { cn } from "@/lib/utils";

export interface AdvancedSettingsDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Which target is being tuned, e.g. "Fallback · gpu-box". */
  target: string;
  /** The target's server (its provider decides how thinking is sent and which parameters it takes). */
  backend?: Backend;
  settings: TargetSettings | null | undefined;
  onApply: (settings: TargetSettings | null) => void;
  /** A race / load balancer / group member: "Copy to all members" gives every member of the block these settings. */
  onCopyToMembers?: (settings: TargetSettings | null) => void;
  memberCount?: number;
  /** What RMT may send this target for the rule (flow.targetRequestTypes: what its card handles that its server
   * serves). The drawer shows only the sections those requests get; undefined = not known yet, every section. */
  capabilities?: Capability[];
}

const inputClass = "h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground disabled:opacity-50";

function ModeSelect({ value, onChange, label, disabled }: { value: SettingMode; onChange: (mode: SettingMode) => void; label: string; disabled?: boolean }) {
  return (
    <select aria-label={label} value={value} disabled={disabled} title={MODE_HINTS[value]} onChange={(e) => onChange(e.target.value as SettingMode)} className={cn(inputClass, "w-[6.5rem]")}>
      {(["override", "default"] as SettingMode[]).map((m) => (
        <option key={m} value={m} title={MODE_HINTS[m]}>
          {MODE_LABELS[m]}
        </option>
      ))}
    </select>
  );
}

function Section({ title, description, note, icon: Icon, children }: { title: string; description: string; note?: string | null; icon: typeof SlidersHorizontal; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="grid gap-3 rounded-xl border border-border bg-background/40 p-4">
      <div className="flex items-start gap-2.5">
        <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          <h3 className="text-sm font-semibold leading-5">{title}</h3>
          <p className="text-xs text-muted-foreground">{description}</p>
          {note && (
            <p className="mt-1 text-[11px] text-cyan-700 dark:text-cyan-300" data-testid="chat-only-note">
              {note}
            </p>
          )}
        </div>
      </div>
      {children}
    </section>
  );
}

const nouns = (types: readonly Capability[]) => listWords(types.map((t) => TYPE_NOUNS[t]));

/**
 * "Advanced Settings" of one target of a rule (the Advanced settings button of a Route to Server block or a group
 * member): generation parameters, thinking, custom headers (stored encrypted, shown masked) and an extra body. Applies
 * to the requests RMT sends to this target only, and shows only what those requests get: a target sent speech, images,
 * video or classification has no Parameters or Thinking section.
 */
export function AdvancedSettingsDrawer({ open, onOpenChange, target, backend, settings, onApply, onCopyToMembers, memberCount, capabilities }: AdvancedSettingsDrawerProps) {
  const [draft, setDraft] = useState<SettingsDraft>(() => draftFromSettings(settings));
  // Reset only when the drawer opens: a later update of `settings` (a poll, a WebSocket event) must not wipe what
  // is being typed.
  useEffect(() => {
    if (open) setDraft(draftFromSettings(settings));
  }, [open]);
  const { settings: result, problems } = useMemo(() => settingsFromDraft(draft), [draft]);
  const notes = providerNotes(backend?.provider_type);
  // Parameters and thinking show on a target sent chat or completions; headers and the extra body where a request
  // of this target takes them (speech to text is an upload: no extra body; embeddings: nothing).
  const parts = partsFor(capabilities);
  const chat = takesChat(capabilities);
  const shown: Record<SettingsPart, boolean> = { params: chat, thinking: chat, headers: parts.has("headers"), extraBody: parts.has("extraBody") };
  const hidden = new Set((Object.keys(shown) as SettingsPart[]).filter((part) => !shown[part]));
  const unsent = partsSummary(result, hidden);
  const serves = listWords((capabilities ?? []).map((c) => CAPABILITY_META[c].label));
  // A target sent chat and media: the chat-only sections say which of its requests never get them.
  const media = (capabilities ?? []).filter((c) => c !== "chat" && c !== "completions" && c !== "embeddings");
  const notChat = (capabilities ?? []).filter((c) => c !== "chat" && c !== "embeddings");
  const paramsNote = chat && media.length ? `Chat and completions only: this target's ${nouns(media)} requests never get them.` : null;
  const thinkingNote = chat && (media.length || (capabilities?.includes("completions") && !capabilities.includes("chat"))) ? `Chat only: this target's ${nouns(notChat)} requests never get it.` : null;
  const imageTarget = Boolean(capabilities?.includes("image"));
  const clearHidden = () =>
    setDraft((d) => ({
      params: hidden.has("params") ? draftFromSettings(null).params : d.params,
      thinking: hidden.has("thinking") ? { level: "", mode: "override" } : d.thinking,
      headers: hidden.has("headers") ? [] : d.headers,
      extraBody: hidden.has("extraBody") ? "" : d.extraBody,
    }));

  const setParam = (name: ParamName, patch: Partial<SettingsDraft["params"][ParamName]>) => setDraft((d) => ({ ...d, params: { ...d.params, [name]: { ...d.params[name], ...patch } } }));
  const setHeader = (id: string, patch: Partial<HeaderDraft>) => setDraft((d) => ({ ...d, headers: d.headers.map((h) => (h.id === id ? { ...h, ...patch } : h)) }));
  const renameHeader = (h: HeaderDraft, name: string) =>
    // a stored value belongs to its header name: a renamed header needs its value entered again
    setHeader(h.id, isMasked(h.value) ? { name, value: "", ref: null } : { name });
  const extra = parseExtraBody(draft.extraBody);
  const blockers = problems.map((message, i) => ({ field: `p${i}`, message }));
  const apply = () => {
    onApply(result);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        aria-describedby="advanced-settings-description"
        className="left-auto right-0 top-0 flex h-screen max-h-screen w-full max-w-xl translate-x-0 translate-y-0 flex-col gap-0 rounded-none rounded-l-xl border-y-0 border-r-0 p-0 data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right data-[state=closed]:zoom-out-100 data-[state=open]:zoom-in-100"
        data-testid="advanced-settings"
      >
        <DialogHeader className="border-b border-border px-6 py-4">
          <DialogTitle className="flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4" /> Advanced Settings
          </DialogTitle>
          <DialogDescription id="advanced-settings-description" className="flex items-center gap-2">
            {backend && <ProviderIcon provider={backend.provider_type} className="h-5 w-5 shrink-0 text-[9px]" />}
            <span>
              {target}. {appliedSentence(capabilities)}
            </span>
          </DialogDescription>
        </DialogHeader>

        <div className="grid flex-1 content-start gap-4 overflow-y-auto px-6 py-4 scrollbar-thin">
          {!chat && (
            <div role="note" className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-xs text-cyan-700 dark:text-cyan-300" data-testid="media-target-note">
              {shown.headers ? (
                <>
                  This target serves {serves} here: parameters and thinking apply to chat and completions only, so they are not shown.
                  {!shown.extraBody && " Speech-to-text requests are uploads, so the extra body is not shown either."}
                  <details className="mt-1" data-testid="media-why">
                    <summary className="cursor-pointer select-none font-medium">Why?</summary>
                    <p className="mt-1">
                      Temperature, Top P, stop sequences and the thinking switch steer how a language model writes text. Speech, transcription, image, video and classification APIs have no such fields, so RMT never adds them. Custom headers
                      reach every one of these requests and the extra body every JSON one (not uploads such as speech to text or image edits), so a field this server&apos;s API takes can still be set there.
                    </p>
                  </details>
                </>
              ) : (
                `This target serves ${serves} here, and embeddings requests pass unchanged: none of these settings are applied, so none are shown.`
              )}
            </div>
          )}
          {unsent.length > 0 && (
            <p className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300" data-testid="hidden-settings">
              <span>Also stored here but never sent to this target: {unsent.join(", ")}.</span>
              <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={clearHidden}>
                Clear them
              </Button>
            </p>
          )}
          {shown.params && (
            <Section title="Parameters" icon={SlidersHorizontal} note={paramsNote} description="Switch a parameter on to send it. Override replaces what the client sent; Default only fills it in when the client sent nothing.">
              <ul className="grid gap-1.5">
                {PARAM_SPECS.map((spec) => {
                  const p = draft.params[spec.name];
                  const problem = p.on ? parseParamValue(spec, p.text).problem : null;
                  const skipped = notes.unsupported.includes(spec.name);
                  return (
                    <li key={spec.name} className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-border/60 px-2 py-1.5" data-testid="param-row">
                      <Switch checked={p.on} onCheckedChange={(on) => setParam(spec.name, { on: Boolean(on) })} aria-label={`Set ${spec.label}`} className="scale-90" />
                      <span className="min-w-[7.5rem] flex-1 leading-tight" title={spec.hint}>
                        <span className="block text-xs font-medium text-foreground">{spec.label}</span>
                        <span className="block text-[10px] text-muted-foreground">{spec.range}</span>
                      </span>
                      {spec.kind === "stop" ? (
                        <textarea aria-label={`${spec.label} value`} disabled={!p.on} rows={2} value={p.text} placeholder={spec.placeholder} onChange={(e) => setParam(spec.name, { text: e.target.value })} className={cn(inputClass, "h-auto w-36 py-1 font-mono")} />
                      ) : (
                        <input type="number" inputMode="decimal" aria-label={`${spec.label} value`} disabled={!p.on} value={p.text} step={spec.step} min={spec.min} max={spec.max} placeholder={spec.placeholder} onChange={(e) => setParam(spec.name, { text: e.target.value })} className={cn(inputClass, "w-20 font-mono")} />
                      )}
                      <ModeSelect value={p.mode} disabled={!p.on} onChange={(mode) => setParam(spec.name, { mode })} label={`${spec.label} mode`} />
                      {skipped && backend && <p className="basis-full pl-11 text-[11px] text-amber-600 dark:text-amber-400">Not sent to {backend.name}: its provider does not take it.</p>}
                      <FieldHint className="basis-full pl-11" message={problem} />
                    </li>
                  );
                })}
              </ul>
            </Section>
          )}

          {shown.thinking && (
            <Section title="Thinking" icon={SlidersHorizontal} note={thinkingNote} description="Switch the model's thinking off or pick a level for chat requests. RMT sends the switch this server's API understands; nothing is added to the messages.">
              <div className="flex flex-wrap items-center gap-2">
                <select aria-label="Thinking level" value={draft.thinking.level} onChange={(e) => setDraft((d) => ({ ...d, thinking: { ...d.thinking, level: e.target.value as ThinkingLevel | "" } }))} className={cn(inputClass, "w-36")}>
                  <option value="">Not set</option>
                  {THINKING_LEVELS.map((l) => (
                    <option key={l.value} value={l.value}>
                      {l.label}
                    </option>
                  ))}
                </select>
                <ModeSelect value={draft.thinking.mode} disabled={!draft.thinking.level} onChange={(mode) => setDraft((d) => ({ ...d, thinking: { ...d.thinking, mode } }))} label="Thinking mode" />
              </div>
              <p className="text-[11px] text-muted-foreground" data-testid="thinking-note">
                {notes.thinking} A model may still ignore it; the extra body below can send whatever it needs.
              </p>
            </Section>
          )}

          {shown.headers && (
            <Section title="Custom headers" icon={KeyRound} description={`Up to ${MAX_HEADERS}, sent after RMT's own headers. Values are stored encrypted and never shown again. Authentication and framing headers cannot be replaced.`}>
              {draft.headers.length > 0 && (
                <ul className="grid gap-2">
                  {draft.headers.map((h, i) => {
                    const nameProblem = h.name ? headerNameProblem(h.name) : null;
                    const valueProblem = h.name && !isMasked(h.value) ? headerValueProblem(h.value) : null;
                    return (
                      <li key={h.id} className="grid gap-1" data-testid="custom-header">
                        <div className="flex items-center gap-2">
                          <input aria-label={`Header ${i + 1} name`} value={h.name} placeholder="X-Tenant" onChange={(e) => renameHeader(h, e.target.value)} className={cn(inputClass, "w-40 font-mono")} spellCheck={false} autoComplete="off" />
                          {isMasked(h.value) ? (
                            <span className="flex min-w-0 flex-1 items-center gap-2">
                              <span className="min-w-0 flex-1 truncate rounded-md border border-dashed border-border px-2 py-1.5 font-mono text-xs text-muted-foreground" aria-label={`Header ${i + 1} value`}>
                                {MASK} stored
                              </span>
                              <Button type="button" variant="outline" size="sm" className="h-8 text-xs" onClick={() => setHeader(h.id, { value: "", ref: null })}>
                                Replace
                              </Button>
                            </span>
                          ) : (
                            <input type="password" aria-label={`Header ${i + 1} value`} value={h.value} placeholder="value" onChange={(e) => setHeader(h.id, { value: e.target.value })} className={cn(inputClass, "min-w-0 flex-1 font-mono")} autoComplete="new-password" spellCheck={false} />
                          )}
                          <button type="button" aria-label={`Remove header ${i + 1}`} className="rounded p-1 text-muted-foreground hover:bg-red-500/10 hover:text-red-500" onClick={() => setDraft((d) => ({ ...d, headers: d.headers.filter((x) => x.id !== h.id) }))}>
                            <X className="h-3.5 w-3.5" />
                          </button>
                        </div>
                        <FieldHint message={nameProblem ?? valueProblem} />
                      </li>
                    );
                  })}
                </ul>
              )}
              <Button type="button" variant="outline" size="sm" className="h-8 justify-self-start border-dashed text-xs" disabled={draft.headers.length >= MAX_HEADERS} onClick={() => setDraft((d) => ({ ...d, headers: [...d.headers, newHeaderDraft()] }))}>
                <Plus className="h-3.5 w-3.5" /> Add header
              </Button>
            </Section>
          )}

          {shown.extraBody && (
            <Section title="Extra body" icon={SlidersHorizontal} description="A JSON object merged into the final upstream request after translation (null removes a key). Stored in plain text: put secrets in custom headers.">
              <textarea
                aria-label="Extra body (JSON)"
                rows={6}
                value={draft.extraBody}
                placeholder={extraBodyPlaceholder(capabilities, backend?.provider_type)}
                onChange={(e) => setDraft((d) => ({ ...d, extraBody: e.target.value }))}
                className={cn(inputClass, "h-auto w-full py-2 font-mono leading-relaxed")}
                spellCheck={false}
              />
              <FieldHint message={extra.problem} />
              {imageTarget && !draft.extraBody.includes("response_format") && (
                <p className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground" data-testid="b64-suggestion">
                  Image target: <code className="font-mono">{'{"response_format": "b64_json"}'}</code> returns images inline, so clients never get URLs into your network.
                  {!draft.extraBody.trim() && (
                    <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={() => setDraft((d) => ({ ...d, extraBody: B64_EXTRA_BODY }))}>
                      Use it
                    </Button>
                  )}
                </p>
              )}
            </Section>
          )}
        </div>

        <div className="grid gap-2 border-t border-border px-6 py-4">
          <SubmitBlockers problems={blockers} />
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={() => setDraft(draftFromSettings(null))}>
              <Eraser className="h-3.5 w-3.5" /> Clear all
            </Button>
            {onCopyToMembers && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={problems.length > 0}
                title="Give every member of this block these settings (stored header values included, never shown)"
                onClick={() => {
                  onCopyToMembers(result);
                  onOpenChange(false);
                }}
              >
                <Copy className="h-3.5 w-3.5" /> Copy to all members{memberCount ? ` (${memberCount})` : ""}
              </Button>
            )}
            <span className="ml-auto flex gap-2">
              <Button type="button" variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="button" size="sm" disabled={problems.length > 0} onClick={apply}>
                Apply
              </Button>
            </span>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
