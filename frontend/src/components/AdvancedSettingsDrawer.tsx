import { useEffect, useMemo, useState } from "react";
import { Copy, Eraser, KeyRound, Plus, SlidersHorizontal, X } from "lucide-react";
import { FieldHint, SubmitBlockers } from "@/components/FormHints";
import { ProviderIcon } from "@/components/ProviderIcon";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import {
  draftFromSettings,
  headerNameProblem,
  headerValueProblem,
  isMasked,
  MASK,
  MAX_HEADERS,
  MODE_LABELS,
  newHeaderDraft,
  PARAM_SPECS,
  parseExtraBody,
  parseParamValue,
  providerNotes,
  settingsFromDraft,
  THINKING_LEVELS,
  type HeaderDraft,
  type SettingsDraft,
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
  /** What this target is sent for the rule (its server's capabilities within the rule's "Applies to"); undefined = unknown. */
  capabilities?: Capability[];
}

/** The b64_json extra body an image target can use, so clients get images inline rather than URLs. */
export const B64_EXTRA_BODY = '{\n  "response_format": "b64_json"\n}';

const inputClass = "h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground disabled:opacity-50";

function ModeSelect({ value, onChange, label, disabled }: { value: SettingMode; onChange: (mode: SettingMode) => void; label: string; disabled?: boolean }) {
  return (
    <select aria-label={label} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as SettingMode)} className={cn(inputClass, "max-w-[15rem]")}>
      {(["override", "default"] as SettingMode[]).map((m) => (
        <option key={m} value={m}>
          {MODE_LABELS[m]}
        </option>
      ))}
    </select>
  );
}

function Section({ title, description, icon: Icon, children }: { title: string; description: string; icon: typeof SlidersHorizontal; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="grid gap-3 rounded-xl border border-border bg-background/40 p-4">
      <div className="flex items-start gap-2.5">
        <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          <h3 className="text-sm font-semibold leading-5">{title}</h3>
          <p className="text-xs text-muted-foreground">{description}</p>
        </div>
      </div>
      {children}
    </section>
  );
}

/**
 * "Advanced Settings" of one target of a rule (gear on a Route to Server block or a group member): generation
 * parameters, thinking, custom headers (stored encrypted, shown masked) and an extra body. Applies to the requests RMT
 * sends to this target only.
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
  // Parameters and thinking go to chat and completions only: a target that serves neither never gets them.
  const textTarget = !capabilities || capabilities.some((c) => c === "chat" || c === "completions");
  const serves = (capabilities ?? []).map((c) => CAPABILITY_META[c].label).join(", ");
  const imageTarget = Boolean(capabilities?.includes("image"));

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
              {target}. Applied only to the requests RMT sends to this target (chat and completions; embeddings pass unchanged).
            </span>
          </DialogDescription>
        </DialogHeader>

        <div className="grid flex-1 content-start gap-4 overflow-y-auto px-6 py-4 scrollbar-thin">
          {!textTarget && (
            <p role="note" className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-xs text-cyan-700 dark:text-cyan-300" data-testid="media-target-note">
              This target serves {serves} here: parameters and thinking apply to chat and completions only, so they are switched off. Custom headers and the extra body are sent.
            </p>
          )}
          <fieldset disabled={!textTarget} className={cn("grid gap-4", !textTarget && "opacity-50")} data-testid="chat-only-settings">
          <Section title="Parameters" icon={SlidersHorizontal} description="Switch a parameter on to send it. Override replaces what the client sent; Default only fills it in when the client sent nothing.">
            <ul className="grid gap-2">
              {PARAM_SPECS.map((spec) => {
                const p = draft.params[spec.name];
                const problem = p.on ? parseParamValue(spec, p.text).problem : null;
                const skipped = notes.unsupported.includes(spec.name);
                return (
                  <li key={spec.name} className="grid gap-1.5 rounded-lg border border-border/60 p-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Switch checked={p.on} onCheckedChange={(on) => setParam(spec.name, { on: Boolean(on) })} aria-label={`Set ${spec.label}`} className="scale-90" />
                      <span className="min-w-[8.5rem] text-xs font-medium text-foreground">{spec.label}</span>
                      {spec.kind === "stop" ? (
                        <textarea aria-label={`${spec.label} value`} disabled={!p.on} rows={2} value={p.text} placeholder={spec.placeholder} onChange={(e) => setParam(spec.name, { text: e.target.value })} className={cn(inputClass, "h-auto min-w-0 flex-1 py-1 font-mono")} />
                      ) : (
                        <input type="number" inputMode="decimal" aria-label={`${spec.label} value`} disabled={!p.on} value={p.text} step={spec.step} min={spec.min} max={spec.max} placeholder={spec.placeholder} onChange={(e) => setParam(spec.name, { text: e.target.value })} className={cn(inputClass, "w-28 font-mono")} />
                      )}
                      <ModeSelect value={p.mode} disabled={!p.on} onChange={(mode) => setParam(spec.name, { mode })} label={`${spec.label} mode`} />
                    </div>
                    <p className="pl-11 text-[11px] text-muted-foreground">
                      {spec.hint}
                      {skipped && backend && <span className="text-amber-600 dark:text-amber-400"> Not sent to {backend.name}: its provider does not take it.</span>}
                    </p>
                    <FieldHint className="pl-11" message={problem} />
                  </li>
                );
              })}
            </ul>
          </Section>

          <Section title="Thinking" icon={SlidersHorizontal} description="Switch the model's thinking off or pick a level for chat requests. RMT sends the switch this server's API understands; nothing is added to the messages.">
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
          </fieldset>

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

          <Section title="Extra body" icon={SlidersHorizontal} description="A JSON object merged into the final upstream request after translation (null removes a key). Stored in plain text: put secrets in custom headers.">
            <textarea
              aria-label="Extra body (JSON)"
              rows={6}
              value={draft.extraBody}
              placeholder={'{\n  "chat_template_kwargs": { "enable_thinking": false }\n}'}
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
