import { AlertTriangle, GitBranch, Loader2, Moon, Server, Timer, Trophy, XCircle, Zap } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ModelMissingHint } from "@/components/FormHints";
import { ModelCombobox } from "@/components/ModelCombobox";
import { ProviderIcon } from "@/components/ProviderIcon";
import { RuleSentence } from "@/components/RuleSentence";
import { StatusDot } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, modelNamesOf, RACE_STRATEGIES, type Backend, type Capability, type RaceStrategy, type Route } from "@/lib/api";
import { compileFlow, describeFlow, listWorkspaces, modelMissingOnServer, newFlow, newStep, restoreUnscoped, ruleCapabilities, scopeWarnings, servedScope, workspaceOf, type Flow, type FlowStep } from "@/lib/flow";
import { CAPABILITY_META, requestTypesLabel } from "@/lib/media";
import { cn } from "@/lib/utils";

export const NONE = "__none__";

type Otherwise = "error" | "wake" | "fallback";

export function otherwiseOf(flow: Flow): Otherwise {
  if (flow.fallback) return "fallback";
  if (flow.kind === "direct" ? Boolean(flow.primary?.wake) : flow.race.some((s) => s.wake)) return "wake";
  return "error";
}

/** Apply a Step-3 choice to the flow (the flow is the single source of truth for both builder and canvas). */
export function applyOtherwise(flow: Flow, choice: Otherwise, backendsById: Map<number, Backend>): Flow {
  const wakeable = (s: FlowStep) => s.backend_id !== null && Boolean(backendsById.get(s.backend_id)?.wol_enabled);
  const setWake = (s: FlowStep | null, wake: boolean) => (s ? { ...s, wake: wake && wakeable(s) } : s);
  if (choice === "error") return { ...flow, fallback: null, primary: setWake(flow.primary, false), race: flow.race.map((s) => setWake(s, false)!) };
  if (choice === "wake") return { ...flow, fallback: null, primary: setWake(flow.primary, true), race: flow.race.map((s) => setWake(s, true)!) };
  return { ...flow, fallback: flow.fallback ?? newStep(), primary: setWake(flow.primary, false), race: flow.race.map((s) => setWake(s, false)!) };
}

function RadioCard({ checked, onSelect, icon: Icon, title, hint, disabled, accent, children }: { checked: boolean; onSelect: () => void; icon: typeof Server; title: string; hint: string; disabled?: boolean; accent: string; children?: React.ReactNode }) {
  return (
    <div
      role="radio"
      aria-checked={checked}
      aria-disabled={disabled}
      aria-label={title}
      tabIndex={disabled ? -1 : 0}
      onClick={() => !disabled && onSelect()}
      onKeyDown={(e) => {
        if (!disabled && (e.key === "Enter" || e.key === " ")) {
          e.preventDefault();
          onSelect();
        }
      }}
      className={cn(
        "rounded-lg border p-3 text-left transition-colors",
        disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer hover:bg-accent/60",
        checked ? `${accent} ring-1` : "border-border",
      )}
    >
      <div className="flex items-start gap-3">
        <Icon className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium">{title}</div>
          <div className="text-[11px] text-muted-foreground">{hint}</div>
        </div>
        <span className={cn("mt-1 h-3.5 w-3.5 shrink-0 rounded-full border", checked ? "border-current bg-current" : "border-muted-foreground/50")} aria-hidden />
      </div>
      {checked && children && (
        <div className="mt-3 grid gap-3 border-t border-border/60 pt-3" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
          {children}
        </div>
      )}
    </div>
  );
}

function ServerPicker({ id, step, backends, exclude, onChange, requestedModel, label = "Server" }: { id: string; step: FlowStep; backends: Backend[]; exclude?: number[]; onChange: (patch: Partial<FlowStep>) => void; requestedModel: string; label?: string }) {
  const backend = step.backend_id !== null ? backends.find((b) => b.id === step.backend_id) : undefined;
  const missing = modelMissingOnServer(backend, step.upstream_model, requestedModel);
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <div className="grid gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor={`${id}-server`}>{label}</Label>
          {missing && <ModelMissingHint server={backend?.name} model={step.upstream_model.trim() || requestedModel} />}
        </div>
        <Select value={step.backend_id === null ? NONE : String(step.backend_id)} onValueChange={(v) => onChange({ backend_id: v === NONE ? null : Number(v), upstream_model: "" })}>
          <SelectTrigger id={`${id}-server`} aria-label={label}>
            <SelectValue placeholder="Pick a server" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>— pick a server —</SelectItem>
            {backends.map((b) => (
              <SelectItem key={b.id} value={String(b.id)} disabled={exclude?.includes(b.id)}>
                {b.name}
                {b.wol_enabled ? " · WoL" : ""}
                {b.is_enabled === false ? " · disabled" : ""}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor={`${id}-model`}>Model on that server</Label>
        <ModelCombobox
          id={`${id}-model`}
          value={step.upstream_model}
          onChange={(v) => onChange({ upstream_model: v })}
          options={modelNamesOf(backend)}
          emptyOptionLabel={`Same as requested model${requestedModel ? ` (${requestedModel})` : ""}`}
          placeholder={requestedModel || "same as requested model"}
          aria-label={`${label} model`}
        />
      </div>
    </div>
  );
}

export interface RuleBuilderModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Flow to edit (routeId set) or a prefilled new flow; null starts blank. */
  initial: Flow | null;
  backends: Backend[];
  allModels: string[];
  /** Workspace tabs the rule can be filed under (the flow's own one is always offered). */
  workspaces?: string[];
  onSaved: (route: Route) => void;
}

/** Guided IF / THEN / OTHERWISE rule builder. Produces exactly the same RouteInput as the canvas (via compileFlow). */
export function RuleBuilderModal({ open, onOpenChange, initial, backends, allModels, workspaces = [], onSaved }: RuleBuilderModalProps) {
  const [flow, setFlow] = useState<Flow>(() => initial ?? newFlow());
  const [errors, setErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  /** What picking a server took out of Handles (shown until the dialog closes). */
  const [pruned, setPruned] = useState<string | null>(null);
  const byId = useMemo(() => new Map(backends.map((b) => [b.id, b])), [backends]);

  useEffect(() => {
    if (open) {
      setFlow(initial ?? newFlow());
      setErrors([]);
      setPruned(null);
    }
  }, [open, initial]);

  // Handles only ever names what the picked servers serve: a server that does not serve a ticked type takes it out.
  const { left } = servedScope(flow, byId);
  const serves = ruleCapabilities(flow, byId);
  useEffect(() => {
    if (!open || !left.length || !serves.length) return;
    const names = [flow.primary, flow.fallback, ...flow.race].map((s) => (s?.backend_id != null ? byId.get(s.backend_id)?.name : undefined)).filter((n): n is string => Boolean(n));
    const one = left.length === 1;
    setPruned(`${requestTypesLabel(left)} ${one ? "was" : "were"} taken out of Handles: ${names.join(", ")} ${names.length === 1 ? "does" : "do"} not serve ${one ? "it" : "them"}.`);
    setFlow((f) => ({ ...f, appliesTo: (f.appliesTo ?? []).filter((c) => serves.includes(c)) }));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs when what the servers serve (or the list) changes
  }, [open, left.join(), serves.join()]);

  const otherwise = otherwiseOf(flow);
  const isEdit = flow.routeId !== null;
  const primary = flow.primary;
  const wakeTargets = flow.kind === "direct" ? (primary ? [primary] : []) : flow.race;
  const wakeAvailable = wakeTargets.some((s) => s.backend_id !== null && byId.get(s.backend_id)?.wol_enabled);
  const sentence = describeFlow(flow, byId);

  const patchStep = (key: string, patch: Partial<FlowStep>) =>
    setFlow((f) => {
      const apply = (s: FlowStep | null) => (s && s.key === key ? { ...s, ...patch } : s);
      return { ...f, primary: apply(f.primary), fallback: apply(f.fallback), race: f.race.map((s) => apply(s)!) };
    });

  const setKind = (kind: Flow["kind"]) =>
    setFlow((f) => {
      if (f.kind === kind) return f;
      if (kind === "race") return { ...f, kind, primary: null, race: f.primary && f.primary.backend_id !== null ? [f.primary] : f.race };
      return { ...f, kind, race: [], primary: f.race[0] ?? f.primary ?? newStep() };
    });

  const toggleRace = (backend: Backend, enabled: boolean) =>
    setFlow((f) => ({
      ...f,
      race: enabled ? (f.race.some((s) => s.backend_id === backend.id) ? f.race : [...f.race, newStep({ backend_id: backend.id })]) : f.race.filter((s) => s.backend_id !== backend.id),
    }));

  const submit = async () => {
    const compiled = compileFlow(flow, byId);
    if (!compiled.input) {
      setErrors(compiled.problems);
      return;
    }
    setSaving(true);
    setErrors([]);
    try {
      const input = { ...compiled.input, workspace: workspaceOf(flow) };
      const saved = flow.routeId !== null ? await api.routes.update(flow.routeId, input) : await api.routes.create(input);
      onSaved(saved);
      onOpenChange(false);
    } catch (err) {
      setErrors([err instanceof ApiError ? err.message : "Unexpected error while saving."]);
    } finally {
      setSaving(false);
    }
  };

  // make sure a direct flow always has a primary step to edit
  useEffect(() => {
    if (open && flow.kind === "direct" && !flow.primary) setFlow((f) => (f.primary ? f : { ...f, primary: newStep() }));
  }, [open, flow.kind, flow.primary]);

  const step = (n: number, title: string) => (
    <div className="flex items-center gap-2">
      <span className="flex h-6 w-6 items-center justify-center rounded-full bg-emerald-500 text-xs font-bold text-zinc-950">{n}</span>
      <h3 className="text-sm font-semibold uppercase tracking-wide">{title}</h3>
    </div>
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{isEdit ? `Edit rule for ${flow.model}` : "New routing rule"}</DialogTitle>
          <DialogDescription>Three short steps. The matching blocks appear on the visual builder when you save.</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-6"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          {/* STEP 1 */}
          <section className="grid gap-3">
            {step(1, "IF client requests model")}
            <ModelCombobox
              id="rb-model"
              value={flow.model}
              onChange={(v) => setFlow((f) => ({ ...f, model: v }))}
              options={allModels}
              placeholder="pick a discovered model or type a custom name, e.g. my-custom-model"
              aria-label="Requested model"
              autoFocus={!isEdit}
            />
          </section>

          {/* STEP 2 */}
          <section className="grid gap-3">
            {step(2, "THEN route the request to")}
            <div role="radiogroup" aria-label="Routing target" className="grid gap-2">
              <RadioCard checked={flow.kind === "direct"} onSelect={() => setKind("direct")} icon={Server} title="Send to a specific server" hint="Pick the server and (optionally) a different model name on that server." accent="border-emerald-500/60 bg-emerald-500/10 ring-emerald-500/40 text-emerald-600 dark:text-emerald-300">
                {primary && <ServerPicker id="rb-primary" step={primary} backends={backends} onChange={(patch) => patchStep(primary.key, patch)} requestedModel={flow.model.trim()} />}
              </RadioCard>
              <RadioCard checked={flow.kind === "race"} onSelect={() => setKind("race")} icon={Trophy} title="Race multiple servers — fastest answer wins" hint="Send the request to 2+ servers concurrently, return the winner (see Win Condition) and cancel the rest." accent="border-violet-500/60 bg-violet-500/10 ring-violet-500/40 text-violet-600 dark:text-violet-300" disabled={backends.length < 2}>
                <div className="divide-y divide-border rounded-lg border border-border">
                  {backends.map((b) => {
                    const target = flow.race.find((s) => s.backend_id === b.id);
                    const missing = Boolean(target) && modelMissingOnServer(b, target?.upstream_model ?? "", flow.model);
                    return (
                      <div key={b.id} className={cn("grid gap-2 p-3 sm:grid-cols-[auto_1fr_1.3fr] sm:items-center", target && "bg-violet-500/5")}>
                        <Checkbox id={`rb-race-${b.id}`} checked={Boolean(target)} onCheckedChange={(v) => toggleRace(b, Boolean(v))} aria-label={`Race ${b.name}`} />
                        <label htmlFor={`rb-race-${b.id}`} className="flex min-w-0 items-center gap-2 text-sm">
                          <ProviderIcon provider={b.provider_type} className="h-6 w-6" />
                          <span className="truncate">{b.name}</span>
                          <StatusDot status={b.status} wolEnabled={b.wol_enabled} />
                          {missing && <ModelMissingHint server={b.name} model={target?.upstream_model.trim() || flow.model.trim()} />}
                        </label>
                        <ModelCombobox
                          id={`rb-race-model-${b.id}`}
                          value={target?.upstream_model ?? ""}
                          onChange={(v) => target && patchStep(target.key, { upstream_model: v })}
                          options={modelNamesOf(b)}
                          emptyOptionLabel="Same as requested model"
                          placeholder={flow.model.trim() || "same as requested model"}
                          disabled={!target}
                          aria-label={`Model on ${b.name}`}
                        />
                      </div>
                    );
                  })}
                </div>
                <div className={cn("text-xs", flow.race.length >= 2 ? "text-emerald-500" : "text-muted-foreground")}>{flow.race.length} selected · minimum 2</div>
                <label className="grid gap-1 text-sm">
                  <span className="font-medium">Win Condition</span>
                  <select aria-label="Win condition" value={flow.raceStrategy ?? "complete"} onChange={(e) => setFlow((f) => ({ ...f, raceStrategy: e.target.value as RaceStrategy }))} className="h-9 rounded-md border border-input bg-background px-2 text-sm">
                    {RACE_STRATEGIES.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                  <span className="text-xs text-muted-foreground">{RACE_STRATEGIES.find((o) => o.value === (flow.raceStrategy ?? "complete"))?.hint}</span>
                </label>
              </RadioCard>
            </div>
          </section>

          {/* STEP 3 */}
          <section className="grid gap-3">
            {step(3, "IF the server is sleeping or unavailable")}
            <div role="radiogroup" aria-label="Unavailable behavior" className="grid gap-2">
              <RadioCard checked={otherwise === "error"} onSelect={() => setFlow((f) => applyOtherwise(f, "error", byId))} icon={XCircle} title="Return error immediately" hint="Nothing is woken and nothing falls back. Clients get an error right away." accent="border-zinc-500/60 bg-zinc-500/10 ring-zinc-500/40" />
              <RadioCard
                checked={otherwise === "wake"}
                onSelect={() => setFlow((f) => applyOtherwise(f, "wake", byId))}
                icon={Zap}
                title="Wake server up (WoL), wait for it to go online, then answer"
                hint={wakeAvailable ? "RMT sends the magic packet / webhook, holds the request until the server is online and then forwards it." : "Needs Wake-on-LAN on the chosen server(s)."}
                disabled={!wakeAvailable}
                accent="border-amber-500/60 bg-amber-500/10 ring-amber-500/40 text-amber-600 dark:text-amber-300"
              />
              <RadioCard checked={otherwise === "fallback"} onSelect={() => setFlow((f) => applyOtherwise(f, "fallback", byId))} icon={GitBranch} title="Let another server/model answer instead (Fallback)" hint="e.g. let Server 2 answer with gemma4:e4b while the primary is down." accent="border-orange-500/60 bg-orange-500/10 ring-orange-500/40 text-orange-600 dark:text-orange-300">
                {flow.fallback && (
                  <>
                    <ServerPicker id="rb-fallback" step={flow.fallback} backends={backends} onChange={(patch) => patchStep(flow.fallback!.key, patch)} requestedModel={flow.model.trim()} label="Backup server" />
                    <div className="grid gap-2 text-xs">
                      {flow.fallback.backend_id !== null && byId.get(flow.fallback.backend_id)?.wol_enabled && (
                        <label className="flex items-center gap-2">
                          <Checkbox checked={flow.fallback.wake} onCheckedChange={(v) => patchStep(flow.fallback!.key, { wake: Boolean(v) })} aria-label="Wake the backup server if it is sleeping" />
                          <Moon className="h-3.5 w-3.5 text-indigo-400" /> If the backup is sleeping, wake it and wait
                        </label>
                      )}
                      {flow.kind === "direct" && primary && (
                        <label className="flex flex-wrap items-center gap-2">
                          <Timer className="h-3.5 w-3.5 text-amber-500" /> Also switch to the backup when the primary has not answered within
                          <input
                            type="number"
                            min={0.5}
                            step={0.5}
                            value={(flow.timeout ? flow.timeout.seconds : primary.timeoutSeconds) ?? ""}
                            placeholder="off"
                            aria-label="Timeout (seconds)"
                            onChange={(e) => {
                              const value = e.target.value === "" ? null : Number(e.target.value);
                              setFlow((f) => (f.timeout ? (value === null ? { ...f, timeout: null } : { ...f, timeout: { ...f.timeout, seconds: value } }) : { ...f, primary: f.primary && { ...f.primary, timeoutSeconds: value } }));
                            }}
                            className="h-7 w-20 rounded-md border border-input bg-background px-1.5 text-right font-mono"
                          />
                          seconds
                        </label>
                      )}
                      {flow.kind === "direct" && primary?.backend_id !== null && primary && byId.get(primary.backend_id!)?.wol_enabled && (
                        <label className="flex items-center gap-2">
                          <Checkbox checked={primary.wake} onCheckedChange={(v) => patchStep(primary.key, { wake: Boolean(v) })} aria-label="Also wake the primary server in the background" />
                          <Zap className="h-3.5 w-3.5 text-amber-400" /> Also wake {byId.get(primary.backend_id!)?.name} in the background so the next request lands there
                        </label>
                      )}
                    </div>
                  </>
                )}
              </RadioCard>
            </div>
          </section>

          <div className="grid gap-3 rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide text-emerald-600 dark:text-emerald-400">Live rule</div>
            <RuleSentence sentence={sentence} />
            <label className="flex items-center justify-between gap-3 text-sm">
              <span>Rule enabled</span>
              <Switch checked={flow.enabled} onCheckedChange={(v) => setFlow((f) => ({ ...f, enabled: v }))} aria-label="Rule enabled" />
            </label>
            <label className="flex items-center justify-between gap-3 text-sm" title="The workspace tab of the Visual builder this rule shows up on">
              <span>Workspace</span>
              <select aria-label="Workspace" value={workspaceOf(flow)} onChange={(e) => setFlow((f) => ({ ...f, workspace: e.target.value }))} className="h-8 min-w-[10rem] max-w-[16rem] rounded-md border border-input bg-background px-2 text-sm text-foreground">
                {listWorkspaces([flow], workspaces).map((w) => (
                  <option key={w} value={w}>
                    {w}
                  </option>
                ))}
              </select>
            </label>
            {/* every type ticked again on a rule that never had a list: no list, so it saves exactly as before (a rule
                that had one sends null, which clears it) */}
            <HandlesField flow={flow} serves={serves} onChange={(appliesTo) => setFlow((f) => (initial?.appliesTo?.length ? { ...f, appliesTo } : restoreUnscoped({ ...f, appliesTo }, initial ?? undefined, byId)))} />
            {pruned && (
              <p role="note" data-testid="handles-pruned" className="flex items-start gap-1.5 text-[11px] text-amber-700 dark:text-amber-300">
                <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" /> {pruned}
              </p>
            )}
            {scopeWarnings(flow, byId).map((w) => (
              <p key={w.stepKey} role="note" data-testid="scope-warning" className="flex items-start gap-1.5 text-[11px] text-amber-700 dark:text-amber-300">
                <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" /> {w.reason}
              </p>
            ))}
          </div>

          {errors.length > 0 && (
            <ul className="flex flex-col gap-1 rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-500" role="alert">
              {errors.map((e) => (
                <li key={e} className="flex items-center gap-2">
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" /> {e}
                </li>
              ))}
            </ul>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving}>
              {saving && <Loader2 className="h-4 w-4 animate-spin" />}
              {isEdit ? "Save rule" : "Create rule"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/**
 * "Handles" in the form: the request types this rule routes, as toggle chips of what its servers serve (nothing to
 * pick before a server is). All of them = every request type (no applies_to, as rules always were); another rule of
 * the same name may handle the other types (the server refuses an overlap and says which rule has it).
 */
function HandlesField({ flow, serves, onChange }: { flow: Flow; serves: Capability[]; onChange: (appliesTo: Capability[] | null) => void }) {
  const options = serves;
  // no list: every request type; an emptied list: none yet (it has to name one)
  const on = new Set(flow.appliesTo == null ? options : flow.appliesTo);
  const toggle = (capability: Capability) => {
    const next = options.filter((c) => (c === capability ? !on.has(c) : on.has(c)));
    onChange(next.length === options.length ? null : next);
  };
  return (
    <div className="grid gap-1.5 text-sm" title="The request types this rule routes; a name can have one rule per request type">
      <div className="flex items-center justify-between gap-3">
        <span>Handles</span>
        <span className="text-[11px] text-muted-foreground" data-testid="handles-mode">
          {flow.appliesTo == null ? "every request type" : `${flow.appliesTo.length} request type${flow.appliesTo.length === 1 ? "" : "s"}`}
        </span>
      </div>
      {options.length === 0 && (
        <p className="text-[11px] text-muted-foreground" data-testid="handles-pick-server">
          Pick a server first: the request types it serves are offered here.
        </p>
      )}
      <div className="flex flex-wrap gap-1" role="group" aria-label="Request types this rule handles">
        {options.map((c) => (
          <button
            key={c}
            type="button"
            aria-pressed={on.has(c)}
            title={CAPABILITY_META[c].endpoints}
            onClick={() => toggle(c)}
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] transition-colors ${on.has(c) ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" : "border-dashed border-border text-muted-foreground hover:text-foreground"}`}
          >
            <span aria-hidden>{CAPABILITY_META[c].icon}</span>
            {CAPABILITY_META[c].label}
          </button>
        ))}
      </div>
      {flow.appliesTo?.length === 0 && <p className="text-[11px] text-red-500">Pick at least one request type.</p>}
    </div>
  );
}
