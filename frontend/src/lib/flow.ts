/* Flow model behind the visual builder and the IF / THEN / OTHERWISE rule builder.
 *
 * A Flow is the editable, possibly incomplete, graph for ONE routing rule:
 *   [Incoming Model Request] --Send to--> [Route to Server] --If Offline / Fails--> [Route to Server]
 *   [Incoming Model Request] --Send to--> [Race Multiple Servers] --> [Route to Server] x N  (--If none available--> [Route to Server])
 *   [Incoming Model Request] --> [Route to Server] --If Offline / Timeout--> [Timeout X s] --> [Route to Server]   ("chain")
 *   [Incoming Model Request] --> [Timeout X s] --Try Primary--> [Route to Server], --If No Response--> [Route to Server]   ("gate")
 *   [Incoming Model Request] --> [Load Balancer] --BACKENDS--> [Route to Server] x N   (least loaded answers, see BalancerBlock)
 * The trigger may be "*" (CATCH_ALL): the rule then applies to every request that has no rule of its own.
 * A `standalone` Flow has no trigger yet: it is what a Route to Server / Race Servers / Load Balancer block dropped from the palette
 * starts as, until the user wires a trigger's "Route to ➔" into it (connectAcross()).
 * compileFlow() turns a complete Flow into the RouteInput payload the API accepts; describeFlow() renders the
 * live plain-English sentence. Framework-free so it is unit tested directly.
 */
import { normalizeSettings, scrubHeaderValues, settingsProblems } from "./advanced";
import { modelNamesOf, type Backend, type Capability, type RaceStrategy, type Route, type RouteInput, type TargetSettings } from "./api";
import { CAPABILITIES, canonicalCapabilities, capabilitiesOf, CAPABILITY_META, requestTypesLabel, sameCapabilities, scopeFit, scopeFitReason, scopeLabel } from "./media";

/** Trigger value meaning "any model": the rule catches every request without a more specific rule. */
export const CATCH_ALL = "*";
export const CATCH_ALL_LABEL = "* (Any Model — Catch-All)";

/** `llama3` and `llama3:latest` name the same Ollama model. */
const sameModel = (a: string, b: string) => a === b || a.replace(/:latest$/, "") === b.replace(/:latest$/, "");

/**
 * The model a step would ask its server for (its upstream name, else the requested one) is missing from that
 * server's known model list. False when nothing can be checked: no server, a server that lists no models, or a
 * catch-all / blank model that only resolves per request.
 */
export function modelMissingOnServer(server: Pick<Backend, "discovered_models" | "manual_models"> | undefined, upstream: string, requested: string): boolean {
  const known = modelNamesOf(server);
  const wanted = upstream.trim() && upstream.trim() !== CATCH_ALL ? upstream.trim() : requested.trim();
  if (!known.length || !wanted || wanted === CATCH_ALL) return false;
  return !known.some((m) => sameModel(m, wanted));
}
/** Workspace every rule belongs to unless the user files it elsewhere. */
/** Every server of a flow that cannot serve all of what the rule applies to, with why (the engine skips it for those
 * requests; this only warns). Empty for a rule that applies to every endpoint. */
export function scopeWarnings(flow: Flow, backendsById: Map<number, Backend>): Array<{ stepKey: string; backendId: number; fit: "partial" | "none"; reason: string }> {
  if (!flow.appliesTo?.length) return [];
  const steps = [flow.primary, flow.fallback, ...flow.race, ...(flow.group?.members ?? [])].filter((s): s is FlowStep => Boolean(s && s.backend_id !== null));
  const out: Array<{ stepKey: string; backendId: number; fit: "partial" | "none"; reason: string }> = [];
  for (const step of steps) {
    const backend = backendsById.get(step.backend_id!);
    if (!backend) continue;
    const fit = scopeFit(backend, flow.appliesTo);
    if (fit.fit !== "full") out.push({ stepKey: step.key, backendId: backend.id, fit: fit.fit, reason: scopeFitReason(backend.name, fit) });
  }
  return out;
}

export const DEFAULT_WORKSPACE = "Default";

export interface Position {
  x: number;
  y: number;
}

export interface FlowStep {
  key: string;
  backend_id: number | null;
  /** Model to request on that server; "" means "same as the requested model". */
  upstream_model: string;
  /** "Wake server and wait if sleeping" (Wake-on-LAN & hold). */
  wake: boolean;
  /** Absolute canvas position chosen by the user (dragged / dropped). Undefined = automatic layout. */
  pos?: Position;
  /** Inline timeout of a primary Route to Server block whose "If Offline / Fails" port is wired: seconds. */
  timeoutSeconds?: number | null;
  /**
   * Shared block: node id of the Route to Server block (of another rule) this step is drawn as. The canvas shows
   * one block with a wire from every rule using it; its server, model and wake settings are kept in sync.
   */
  link?: string;
  /** Advanced Settings of this target (generation parameters, thinking, extra body, custom headers); null = none. */
  settings?: TargetSettings | null;
}

/** Seconds a fresh Timeout block waits for the primary. */
export const DEFAULT_TIMEOUT_SECONDS = 5;

/**
 * The "Timeout Switch (If Slow ➔ Reroute)" block. Both wirings compile to `timeout_seconds` on the rule:
 * "gate"  = trigger ➔ Timeout, whose "Try Primary ➔" port feeds server 1 and "If No Response ➔" port server 2;
 * "chain" = server 1's "If Offline / Timeout ➔" port ➔ Timeout ➔ server 2; "loose" = not wired yet.
 */
export interface TimeoutBlock {
  key: string;
  seconds: number;
  placement: "gate" | "chain" | "loose";
  pos?: Position;
}
export type TimeoutStyle = "gate" | "chain" | "inline";

/**
 * The "Group (Backup Servers)" block: a lightweight container of the servers that can serve one model (edited inside the block, no
 * wires). Each request goes to the member with the lowest current load and the best recent responsiveness that
 * hosts the model; the others are failover. The block is part of the rule once the trigger is wired into it
 * (`kind === "group"`); until then it sits on the canvas unwired.
 */
export interface GroupBlock {
  key: string;
  members: FlowStep[];
  pos?: Position;
  /** Folded to a one-line summary on the canvas. */
  collapsed?: boolean;
}

/**
 * The "Load Balancer" block (7th palette block): an action block between an Incoming Model Request and the Route to
 * Server blocks wired to its BACKENDS port (any number of them, kept in `Flow.race`). Each request goes to the
 * backend with the fewest requests in flight, fastest recent first token and lowest ping; the others are
 * failover. Compiles to a BALANCER rule whose members are stored as race targets.
 */
export interface BalancerBlock {
  pos?: Position;
}

export type FlowKind = "direct" | "race" | "group" | "balancer";

export interface Flow {
  key: string;
  routeId: number | null;
  model: string;
  kind: FlowKind;
  /** Direct target, wired from the trigger. */
  primary: FlowStep | null;
  /** Backup target, wired from the primary's (or race block's) "If Unavailable" handle. */
  fallback: FlowStep | null;
  /** Race candidates, wired from the race block. */
  race: FlowStep[];
  /** Server blocks placed on the canvas but not wired anywhere yet. */
  loose: FlowStep[];
  enabled: boolean;
  /** Workspace / group tab of the visual builder this rule is filed under (undefined = Default). */
  workspace?: string;
  /** No Incoming Model Request block yet: action blocks dropped on their own, waiting to be wired to a trigger. */
  standalone?: boolean;
  /** Absolute canvas positions of the trigger / race blocks when the user moved them. */
  triggerPos?: Position;
  racePos?: Position;
  /** Race win condition (race flows); undefined = "complete". */
  raceStrategy?: RaceStrategy;
  /** Timeout Switch block (direct flows). */
  timeout?: TimeoutBlock | null;
  /** Group block (in use when `kind === "group"`). */
  group?: GroupBlock | null;
  /** Load Balancer block (in use when `kind === "balancer"`; its backends are `race`). */
  balancer?: BalancerBlock | null;
  /**
   * "Handles": the request types this card (rule) routes. undefined = every request type and never set (the rule's
   * payload carries no `applies_to` at all, as before it existed); null = the same, set explicitly (sent as null, so a
   * scope is cleared on the server). With other cards on the same trigger, "every request type" means every type no
   * other card handles. [] = nothing (a new card until its server is picked, or every type it serves switched off or
   * handled by another card). The trigger's Request types are derived from these and the cards' servers
   * (`triggerTypes`).
   */
  appliesTo?: Capability[] | null;
  /** The card was open (no list) until a request type of its trigger was switched off, so it got a list: it is open
   * again once nothing is switched off and its list is what it would handle open (never stored on the server). */
  reopen?: boolean;
  /**
   * The flow whose Incoming Model Request block this card hangs off: one model name, several cards, one rule each
   * (`cardsOf`). Undefined = the flow has its own trigger (it may be the host of other cards).
   */
  trigger?: string;
}

let counter = 0;
export const nextKey = (prefix = "k"): string => `${prefix}${++counter}-${Date.now().toString(36)}`;

export function newStep(partial: Partial<FlowStep> = {}): FlowStep {
  return { key: nextKey("s"), backend_id: null, upstream_model: "", wake: false, ...partial };
}

export function newFlow(partial: Partial<Flow> = {}): Flow {
  return { key: nextKey("f"), routeId: null, model: "", kind: "direct", primary: null, fallback: null, race: [], loose: [], enabled: true, ...partial };
}

/** Workspace name of a flow / route (blank or missing = Default). */
export function workspaceOf(item: { workspace?: string | null }): string {
  return item.workspace?.trim() || DEFAULT_WORKSPACE;
}

/** Tab order of the visual builder: Default first, then every workspace in use or created, alphabetically. */
export function listWorkspaces(flows: Array<{ workspace?: string | null }>, extra: string[] = []): string[] {
  const names = new Set<string>([...flows.map(workspaceOf), ...extra.map((w) => w.trim()).filter(Boolean)]);
  names.delete(DEFAULT_WORKSPACE);
  return [DEFAULT_WORKSPACE, ...[...names].sort((a, b) => a.localeCompare(b))];
}

/** Flows shown on a workspace tab; `null` is the "All Flows" tab. */
export function flowsInWorkspace<T extends { workspace?: string | null }>(flows: T[], workspace: string | null): T[] {
  return workspace === null ? flows : flows.filter((f) => workspaceOf(f) === workspace);
}

/**
 * A saved rule as an editable flow. `timeoutStyle` is how the rule's timeout was drawn when it was saved
 * (`loadTimeoutStyles()`): as a Timeout block (gate / chain) or inline on the Route to Server block.
 */
export function flowFromRoute(route: Route, timeoutStyle?: TimeoutStyle): Flow {
  const flow = flowOfRoute(route, timeoutStyle);
  return route.applies_to?.length ? { ...flow, appliesTo: canonicalCapabilities(route.applies_to) } : flow;
}

function flowOfRoute(route: Route, timeoutStyle?: TimeoutStyle): Flow {
  const same = (upstream: string | null) => (upstream && upstream !== route.public_model_name ? upstream : "");
  const fallback: FlowStep | null =
    route.fallback_backend_id !== null
      ? newStep({ key: `r${route.id}-fallback`, backend_id: route.fallback_backend_id, upstream_model: same(route.fallback_upstream_model), wake: route.fallback_wake_if_sleeping, settings: route.fallback_params ?? null })
      : null;
  if (route.routing_mode === "BALANCER") {
    const backends = route.race_targets.map((t) => newStep({ key: `r${route.id}-b${t.backend_id}`, backend_id: t.backend_id, upstream_model: same(t.upstream_model_name === CATCH_ALL ? null : t.upstream_model_name), wake: t.wake_if_sleeping, settings: t.params ?? null }));
    return { key: `route-${route.id}`, routeId: route.id, model: route.public_model_name, kind: "balancer", primary: null, fallback: null, race: backends, loose: [], enabled: route.is_enabled, workspace: workspaceOf(route), balancer: {} };
  }
  if (route.routing_mode === "LOAD_BALANCE") {
    return {
      key: `route-${route.id}`,
      routeId: route.id,
      model: route.public_model_name,
      kind: "group",
      primary: null,
      fallback,
      race: [],
      loose: [],
      enabled: route.is_enabled,
      workspace: workspaceOf(route),
      group: { key: `r${route.id}-group`, members: route.race_targets.map((t) => newStep({ key: `r${route.id}-m${t.backend_id}`, backend_id: t.backend_id, upstream_model: same(t.upstream_model_name), wake: t.wake_if_sleeping, settings: t.params ?? null })) },
    };
  }
  if (route.routing_mode === "RACE_FASTEST") {
    return {
      key: `route-${route.id}`,
      routeId: route.id,
      model: route.public_model_name,
      kind: "race",
      primary: null,
      fallback,
      race: route.race_targets.map((t) => newStep({ key: `r${route.id}-t${t.backend_id}`, backend_id: t.backend_id, upstream_model: same(t.upstream_model_name), wake: t.wake_if_sleeping, settings: t.params ?? null })),
      loose: [],
      enabled: route.is_enabled,
      workspace: workspaceOf(route),
      raceStrategy: route.race_strategy ?? "complete",
    };
  }
  const primary: FlowStep | null =
    route.primary_backend_id !== null
      ? newStep({
          key: `r${route.id}-primary`,
          backend_id: route.primary_backend_id,
          upstream_model: same(route.primary_upstream_model),
          // With a fallback, "wake" on the primary means "wake it in the background while the backup answers".
          wake: route.offline_policy === "WAKE_ON_DEMAND" || (route.offline_policy === "FALLBACK_MODEL" && route.fallback_wake_primary),
          settings: route.primary_params ?? null,
        })
      : null;
  const seconds = route.timeout_seconds ?? null;
  const style: TimeoutStyle = timeoutStyle ?? (fallback ? "chain" : "inline");
  let timeout: TimeoutBlock | null = null;
  if (seconds && fallback && style !== "inline") timeout = { key: `r${route.id}-timeout`, seconds, placement: style };
  else if (seconds && primary) primary.timeoutSeconds = seconds;
  return { key: `route-${route.id}`, routeId: route.id, model: route.public_model_name, kind: "direct", primary, fallback, race: [], loose: [], enabled: route.is_enabled, workspace: workspaceOf(route), timeout };
}

/** How the timeout of a flow is drawn (remembered per saved rule so it comes back the way it was built). */
export function timeoutStyleOf(flow: Flow): TimeoutStyle | null {
  if (flow.timeout && flow.timeout.placement !== "loose") return flow.timeout.placement;
  return flow.primary?.timeoutSeconds ? "inline" : null;
}

// ------------------------------------------------------------------ block operations
export type Slot = "primary" | "fallback" | "race" | "loose";

export function findStep(flow: Flow, key: string): { step: FlowStep; slot: Slot } | null {
  if (flow.primary?.key === key) return { step: flow.primary, slot: "primary" };
  if (flow.fallback?.key === key) return { step: flow.fallback, slot: "fallback" };
  const r = flow.race.find((s) => s.key === key);
  if (r) return { step: r, slot: "race" };
  const l = flow.loose.find((s) => s.key === key);
  if (l) return { step: l, slot: "loose" };
  return null;
}

export function allSteps(flow: Flow): FlowStep[] {
  return [...(flow.primary ? [flow.primary] : []), ...(flow.fallback ? [flow.fallback] : []), ...flow.race, ...flow.loose];
}

function without(flow: Flow, key: string): Flow {
  return {
    ...flow,
    primary: flow.primary?.key === key ? null : flow.primary,
    fallback: flow.fallback?.key === key ? null : flow.fallback,
    race: flow.race.filter((s) => s.key !== key),
    loose: flow.loose.filter((s) => s.key !== key),
  };
}

/** Add a "Route to Server" block. Wired into the next free slot unless `loose` (dragged onto empty canvas). */
export function addServerBlock(flow: Flow, partial: Partial<FlowStep> = {}, loose = false): { flow: Flow; step: FlowStep } {
  const step = newStep(partial);
  if (loose) return { flow: { ...flow, loose: [...flow.loose, step] }, step };
  if (flow.kind === "race" || flow.kind === "balancer") return { flow: { ...flow, race: [...flow.race, step] }, step };
  if (!flow.primary) return { flow: { ...flow, primary: step }, step };
  if (!flow.fallback) return { flow: { ...flow, fallback: step }, step };
  return { flow: { ...flow, loose: [...flow.loose, step] }, step };
}

/** Add the "Race Servers" block: the flow becomes a race; an existing direct target becomes the first candidate. */
export function addRaceBlock(flow: Flow): Flow {
  if (flow.kind === "race") return flow;
  const race = flow.primary ? [flow.primary] : [];
  return { ...flow, kind: "race", primary: null, race };
}

/**
 * A Route to Server (or Race Servers) block on its own, exactly as dropped from the palette: no trigger attached.
 * `pos` is where the user let go of it.
 */
export function standaloneBlock(type: "server" | "race" | "timeout" | "group" | "balancer", workspace: string, pos?: Position): Flow {
  if (type === "balancer") return newFlow({ standalone: true, workspace, kind: "balancer", balancer: { pos } });
  if (type === "group") return newFlow({ standalone: true, workspace, group: { key: nextKey("g"), members: [newStep()], pos } });
  if (type === "race") return newFlow({ standalone: true, workspace, kind: "race", racePos: pos });
  if (type === "timeout") return newFlow({ standalone: true, workspace, timeout: { key: nextKey("t"), seconds: DEFAULT_TIMEOUT_SECONDS, placement: "loose", pos } });
  return newFlow({ standalone: true, workspace, primary: newStep({ pos }) });
}

/** A standalone flow whose last block was removed: nothing is left of it on the canvas. */
export function isEmptyStandalone(flow: Flow): boolean {
  return Boolean(flow.standalone) && flow.kind === "direct" && allSteps(flow).length === 0 && !flow.timeout && !flow.group;
}

// ------------------------------------------------------------------ load balancer block (between trigger and servers)
/** Add the Load Balancer block behind the trigger: an existing direct target becomes its first backend. */
export function addBalancerBlock(flow: Flow, pos?: Position): Flow {
  if (flow.kind === "balancer") return flow;
  const backends = flow.primary ? [flow.primary] : [];
  // no backup port on a load balancer: a fallback that was wired stays on the canvas, unwired
  return { ...flow, kind: "balancer", primary: null, fallback: null, race: backends, loose: [...flow.loose, ...(flow.fallback ? [flow.fallback] : [])], balancer: { ...flow.balancer, pos: pos ?? flow.balancer?.pos } };
}

/** Remove the Load Balancer block: the first backend becomes the direct target, the others are left loose. */
export function removeBalancerBlock(flow: Flow): Flow {
  if (flow.kind !== "balancer") return flow;
  const [first, ...rest] = flow.race;
  return { ...flow, kind: "direct", primary: first ?? null, race: [], loose: [...flow.loose, ...rest], balancer: null };
}

// ------------------------------------------------------------------ group block
/** Remove the Group block: the rule goes back to a plain direct rule (its members go with the block). */
export function removeGroupBlock(flow: Flow): Flow {
  if (!flow.group) return flow;
  return { ...flow, group: null, kind: flow.kind === "group" ? "direct" : flow.kind };
}

export function updateGroup(flow: Flow, patch: Partial<GroupBlock>): Flow {
  return flow.group ? { ...flow, group: { ...flow.group, ...patch } } : flow;
}

export function addGroupMember(flow: Flow, partial: Partial<FlowStep> = {}): Flow {
  return flow.group ? updateGroup(flow, { members: [...flow.group.members, newStep(partial)] }) : flow;
}

export function updateGroupMember(flow: Flow, key: string, patch: Partial<FlowStep>): Flow {
  return flow.group ? updateGroup(flow, { members: flow.group.members.map((m) => (m.key === key ? { ...m, ...patch } : m)) }) : flow;
}

export function removeGroupMember(flow: Flow, key: string): Flow {
  return flow.group ? updateGroup(flow, { members: flow.group.members.filter((m) => m.key !== key) }) : flow;
}

// ------------------------------------------------------------------ advanced settings
/** The block `key` belongs to when it has members (race, load balancer or group), with every member's step. */
export function membersOf(flow: Flow, key: string): FlowStep[] | null {
  if ((flow.kind === "race" || flow.kind === "balancer") && flow.race.some((s) => s.key === key)) return flow.race;
  if (flow.group?.members.some((m) => m.key === key)) return flow.group.members;
  return null;
}

/** "Copy to all members": every member of the race / load balancer / group block gets the settings of member `key`.
 * Stored header values travel by their ref, so they are copied without ever being shown. */
export function copySettingsToMembers(flow: Flow, key: string): Flow {
  const members = membersOf(flow, key);
  const source = members?.find((s) => s.key === key);
  if (!members || !source) return flow;
  const settings = source.settings ? (JSON.parse(JSON.stringify(source.settings)) as TargetSettings) : null;
  const copy = (s: FlowStep) => (s.key === key ? s : { ...s, settings: settings ? (JSON.parse(JSON.stringify(settings)) as TargetSettings) : null });
  if (members === flow.race) return { ...flow, race: flow.race.map(copy) };
  return updateGroup(flow, { members: flow.group!.members.map(copy) });
}

/** The step `key` of `flow` wherever it is (group members included). */
export function findAnyStep(flow: Flow, key: string): FlowStep | null {
  return findStep(flow, key)?.step ?? flow.group?.members.find((m) => m.key === key) ?? null;
}

/** Set the Advanced Settings of step `key` (a group member too). */
export function setStepSettings(flow: Flow, key: string, settings: TargetSettings | null): Flow {
  const value = normalizeSettings(settings);
  if (flow.group?.members.some((m) => m.key === key)) return updateGroupMember(flow, key, { settings: value });
  return updateStep(flow, key, { settings: value });
}

/** `flow` as kept in localStorage: header values the user typed (not yet stored, so not masked) are left out. */
export function scrubFlowSecrets(flow: Flow): Flow {
  const scrub = (s: FlowStep) => {
    const settings = scrubHeaderValues(s.settings);
    return settings === s.settings ? s : { ...s, settings };
  };
  return {
    ...flow,
    primary: flow.primary && scrub(flow.primary),
    fallback: flow.fallback && scrub(flow.fallback),
    race: flow.race.map(scrub),
    loose: flow.loose.map(scrub),
    ...(flow.group ? { group: { ...flow.group, members: flow.group.members.map(scrub) } } : {}),
  };
}

export function removeTimeoutBlock(flow: Flow): Flow {
  return flow.timeout ? { ...flow, timeout: null } : flow;
}

export function updateTimeout(flow: Flow, patch: Partial<TimeoutBlock>): Flow {
  return flow.timeout ? { ...flow, timeout: { ...flow.timeout, ...patch } } : flow;
}

/** Remove the race block: the first candidate becomes the direct target, the others are left loose. */
export function removeRaceBlock(flow: Flow): Flow {
  if (flow.kind !== "race") return flow;
  const [first, ...rest] = flow.race;
  return { ...flow, kind: "direct", primary: first ?? null, race: [], loose: [...flow.loose, ...rest] };
}

export function removeStep(flow: Flow, key: string): Flow {
  return without(flow, key);
}

export function updateStep(flow: Flow, key: string, patch: Partial<FlowStep>): Flow {
  const apply = (s: FlowStep | null) => (s && s.key === key ? { ...s, ...patch } : s);
  return { ...flow, primary: apply(flow.primary), fallback: apply(flow.fallback), race: flow.race.map((s) => apply(s)!), loose: flow.loose.map((s) => apply(s)!) };
}

export type FlowHandle = "trigger:out" | "server:unavailable" | "race:out" | "race:unavailable" | "timeout:primary" | "timeout:slow" | "group:unavailable" | "balancer:out";

/** What a wire did: the flow after it, or (`refused`) why it was not made (the flow is then unchanged). */
export interface Wired {
  flow: Flow;
  refused?: string;
  /** Something else the wire changed that the user should know about (e.g. a backup left unconnected). */
  note?: string;
}

/** The reason a trigger with a card gives when a wire would turn it into something else. */
export const HAS_CARD =
  "This trigger already has a card: wiring it into another block adds a card of its own for other request types. To race or load-balance servers, use Race with… / Load-balance with… on the card, or drag a Race or Load Balancer block in.";

/**
 * Wire two blocks. `source` is the block the wire starts from (with its handle), `targetKey` the block it lands on
 * ("race" for the race block, otherwise a step key). A wire that means nothing changes nothing and says why. Nothing is
 * ever turned into a race or a load balancer implicitly: a trigger that already has a card gets another card instead
 * (`wireCard`, done by the canvas before it gets here).
 */
export function connect(flow: Flow, source: { handle: FlowHandle; stepKey?: string }, targetKey: string): Wired {
  const no = (refused: string): Wired => ({ flow, refused });
  if (targetKey === "balancer") {
    // trigger ➔ Load Balancer: the balancer decides which of its backends answers
    if (source.handle !== "trigger:out") return no("A Load Balancer's input takes the wire of an Incoming Model Request block.");
    if (flow.kind === "balancer") return no("This Load Balancer is already wired to the trigger.");
    if (hasCard(flow) || flow.timeout) return no(HAS_CARD);
    return { flow: addBalancerBlock(flow) };
  }
  if (flow.kind === "balancer" || source.handle === "balancer:out") {
    // BACKENDS ➔ takes any number of Route to Server blocks; the trigger already feeds the balancer
    if (source.handle === "trigger:out") return no(HAS_CARD);
    if (source.handle !== "balancer:out") return no("A Load Balancer has no backup port: wire its BACKENDS ➔ port into the servers that share the load.");
    const found = findStep(flow, targetKey);
    if (!found) return no("BACKENDS ➔ goes into a Route to Server block.");
    if (found.slot === "race") return no("This server is already a backend of the Load Balancer.");
    return { flow: { ...without(flow, targetKey), race: [...flow.race, found.step] } };
  }
  if (targetKey === "group") {
    // trigger ➔ Group: the group decides which server answers
    if (source.handle !== "trigger:out") return no("A Group block's input takes the wire of an Incoming Model Request block.");
    if (!flow.group) return no("This rule has no Group block.");
    if (flow.kind === "group") return no("This Group is already wired to the trigger.");
    if (hasCard(flow) || flow.timeout) return no(HAS_CARD);
    return { flow: { ...flow, kind: "group" } };
  }
  if (source.handle === "group:unavailable") {
    // "If All Busy / Offline ➔": the backup server behind the whole group
    if (flow.kind !== "group") return no("Wire the trigger into the Group block first: its backup port works once the group is in use.");
    const found = findStep(flow, targetKey);
    if (!found) return no("The backup of a group is a Route to Server block.");
    if (found.slot === "fallback") return no("This server is already the group's backup.");
    const rest = without(flow, targetKey);
    const replaced = flow.fallback ? { note: "The previous backup is now unconnected." } : {};
    return { flow: { ...rest, fallback: found.step, loose: [...rest.loose, ...(flow.fallback ? [flow.fallback] : [])] }, ...replaced };
  }
  if (flow.kind === "group" && source.handle === "trigger:out") return no(HAS_CARD);
  if (targetKey === "timeout") {
    // Into the Timeout block: straight from the trigger ("gate") or from the primary's failure port ("chain").
    if (!flow.timeout) return no("This rule has no Timeout block.");
    if (flow.kind !== "direct") return no("A Timeout block works with Route to Server blocks, not with a race, group or load balancer.");
    if (source.handle === "trigger:out") return flow.primary ? no(HAS_CARD) : { flow: { ...flow, timeout: { ...flow.timeout, placement: "gate" } } };
    if (source.handle === "server:unavailable" && flow.primary?.key === source.stepKey) return { flow: { ...flow, timeout: { ...flow.timeout, placement: "chain" } } };
    return no("Wire the trigger's Route to ➔, or the first server's If Offline / Timeout ➔ port, into the Timeout block.");
  }
  if (source.handle === "timeout:primary") {
    if (flow.timeout?.placement !== "gate") return no("Wire the trigger into the Timeout block first: Try Primary ➔ works when the Timeout block sits in front.");
    const found = findStep(flow, targetKey);
    if (!found) return no("Try Primary ➔ goes into a Route to Server block.");
    if (found.slot === "primary") return no("This server is already the one tried first.");
    const rest = without(flow, targetKey);
    return { flow: { ...rest, primary: found.step, loose: [...rest.loose, ...(flow.primary ? [flow.primary] : [])] }, ...(flow.primary ? { note: "The server tried first before is now unconnected." } : {}) };
  }
  if (source.handle === "timeout:slow") {
    if (!flow.timeout || flow.timeout.placement === "loose") return no("Connect the Timeout block first (from the trigger, or a server's If Offline / Timeout ➔ port).");
    const found = findStep(flow, targetKey);
    if (!found) return no("If No Response ➔ goes into a Route to Server block.");
    if (found.slot === "fallback") return no("This server is already the backup.");
    if (found.slot === "primary") return no("The backup must be another server block than the one tried first.");
    const rest = without(flow, targetKey);
    return { flow: { ...rest, fallback: found.step, loose: [...rest.loose, ...(flow.fallback ? [flow.fallback] : [])] }, ...(flow.fallback ? { note: "The previous backup is now unconnected." } : {}) };
  }
  if (source.handle === "trigger:out") {
    if (targetKey === "race") return flow.kind === "race" ? no("This race is already wired to the trigger.") : no(HAS_CARD);
    const found = findStep(flow, targetKey);
    if (!found) return no("Route to ➔ goes into a Route to Server, Race, Load Balancer, Group or Timeout block.");
    if (found.slot === "primary" || found.slot === "race") return no("This block is already wired to the trigger.");
    if (hasCard(flow)) return no(HAS_CARD);
    return { flow: { ...without(flow, targetKey), primary: found.step } };
  }
  if (source.handle === "race:out") {
    if (flow.kind !== "race") return no("Wire the trigger into the Race block first.");
    const found = findStep(flow, targetKey);
    if (!found) return no("Race ➔ goes into a Route to Server block.");
    if (found.slot === "race") return no("This server already races.");
    return { flow: { ...without(flow, targetKey), race: [...flow.race, found.step] } };
  }
  // "If Unavailable" from the primary (direct) or the race block -> fallback
  if (source.handle === "server:unavailable" && (flow.kind !== "direct" || flow.primary?.key !== source.stepKey)) return no("Only the server wired to the trigger has a backup port (If Offline / Fails ➔): a backup has no backup of its own.");
  if (source.handle === "race:unavailable" && flow.kind !== "race") return no("Wire the trigger into the Race block first.");
  const found = findStep(flow, targetKey);
  if (!found) return no("A backup is a Route to Server block.");
  if (found.slot === "fallback") return no("This server is already the backup.");
  if (found.slot === "primary") return no("A server cannot be its own backup.");
  if (found.slot === "race" && flow.race.length <= 1) return no("The race's only server cannot be its backup.");
  const previous = flow.fallback ? [flow.fallback] : [];
  return { flow: { ...without(flow, targetKey), fallback: found.step, loose: [...without(flow, targetKey).loose, ...previous] }, ...(previous.length ? { note: "The previous backup is now unconnected." } : {}) };
}

/** `connect`, for callers that only want the flow (unchanged when the wire means nothing). */
export function connectBlocks(flow: Flow, source: { handle: FlowHandle; stepKey?: string }, targetKey: string): Flow {
  return connect(flow, source, targetKey).flow;
}

/**
 * Wire a block of `into` to a block of `from`, a standalone (trigger-less) flow: every block of `from` moves into
 * `into`, keeping its place on the canvas (`positionOf` = current position by node id) and its own wiring where
 * `into` had none yet, then the wire is made. The caller drops `from`. Unchanged (with the reason) when the wire means
 * nothing. A trigger that already has a card never takes a standalone block over here: that block becomes a card of
 * its own (`wireCard`).
 */
export function connectAcrossWhy(into: Flow, source: { handle: FlowHandle; stepKey?: string }, from: Flow, targetKey: string, positionOf: (nodeId: string) => Position | undefined = () => undefined): Wired {
  const no = (refused: string): Wired => ({ flow: into, refused });
  if (into.key === from.key) return no("A block cannot be wired into itself.");
  if (!from.standalone) return no("That block belongs to another rule.");
  const pin = (step: FlowStep): FlowStep => ({ ...step, pos: positionOf(nodeId.step(from.key, step.key)) ?? step.pos });
  const racePos = from.kind === "race" ? (positionOf(nodeId.race(from.key)) ?? from.racePos) : undefined;
  const balancer = from.kind === "balancer" ? { ...from.balancer, pos: positionOf(nodeId.balancer(from.key)) ?? from.balancer?.pos } : undefined;
  const timeout = from.timeout ? { ...from.timeout, pos: positionOf(nodeId.timeout(from.key)) ?? from.timeout.pos } : null;
  const group = from.group ? { ...from.group, pos: positionOf(nodeId.group(from.key)) ?? from.group.pos } : null;
  if (targetKey === "timeout" && !timeout) return no("That block has no Timeout block.");
  if (targetKey === "timeout" && into.timeout) return no("This rule already has a Timeout block.");
  if (source.handle === "trigger:out" && hasCard(into)) return no(HAS_CARD);
  if (targetKey === "group") {
    // A trigger wired into a standalone Group block: the group (and anything else of that flow) joins this rule.
    if (source.handle !== "trigger:out") return no("A Group block's input takes the wire of an Incoming Model Request block.");
    if (!group) return no("That block has no Group block.");
    if (into.group || into.kind !== "direct" || into.timeout) return no(HAS_CARD);
    const merged: Flow = { ...into, group, loose: [...into.loose, ...allSteps(from).map(pin)] };
    const next = connect(merged, source, "group");
    return next.refused ? no(next.refused) : next;
  }
  const blank = into.kind === "direct" && !into.primary && !into.fallback && into.race.length === 0 && !into.timeout;
  if (blank) {
    // Nothing wired in `into` yet (a fresh trigger): it takes over the standalone blocks exactly as they are wired.
    if (source.handle !== "trigger:out") return no("Wire the trigger's Route to ➔ into a block first.");
    const taken: Flow = { ...into, kind: from.kind, primary: from.primary && pin(from.primary), fallback: from.fallback && pin(from.fallback), race: from.race.map(pin), loose: [...into.loose, ...from.loose.map(pin)], racePos: racePos ?? into.racePos, raceStrategy: from.raceStrategy ?? into.raceStrategy, timeout, balancer: balancer ?? into.balancer };
    // a standalone Load Balancer / Race is only joined through its own input port
    if (targetKey === "race" || targetKey === "balancer" || from.kind === "balancer") return from.kind === targetKey ? { flow: taken } : no("Wire into the block's own input port (on its left).");
    // the block wired in is the one the trigger took over as its target: done
    if (taken.primary?.key === targetKey) return { flow: taken };
    const next = connect(taken, source, targetKey);
    return next.refused ? no(next.refused) : next;
  }
  if (targetKey === "balancer" || targetKey === "race") return no(source.handle === "trigger:out" ? HAS_CARD : "A Race or Load Balancer block's input takes the wire of an Incoming Model Request block.");
  const merged: Flow = { ...into, loose: [...into.loose, ...allSteps(from).map(pin)], timeout: into.timeout ?? timeout, group: into.group ?? group };
  const next = connect(merged, source, targetKey);
  return next.refused ? no(next.refused) : next;
}

/** `connectAcrossWhy`, for callers that only want the flow. */
export function connectAcross(into: Flow, source: { handle: FlowHandle; stepKey?: string }, from: Flow, targetKey: string, positionOf: (nodeId: string) => Position | undefined = () => undefined): Flow {
  return connectAcrossWhy(into, source, from, targetKey, positionOf).flow;
}

export type FlowEdgeKind = "trigger->primary" | "primary->fallback" | "trigger->race" | "race->target" | "race->fallback" | "trigger->timeout" | "primary->timeout" | "timeout->primary" | "timeout->fallback" | "trigger->group" | "group->fallback" | "trigger->balancer" | "balancer->backend";

/** Remove a wire: the detached block stays on the canvas as a loose block (a shared block's wire just goes). */
export function disconnectEdge(flow: Flow, kind: FlowEdgeKind, stepKey?: string): Flow {
  return dropLooseLinks(detach(flow, kind, stepKey));
}

function detach(flow: Flow, kind: FlowEdgeKind, stepKey?: string): Flow {
  switch (kind) {
    case "trigger->primary":
      return flow.primary ? { ...flow, primary: null, loose: [...flow.loose, flow.primary] } : flow;
    case "primary->fallback":
    case "race->fallback":
      return flow.fallback ? { ...flow, fallback: null, loose: [...flow.loose, flow.fallback] } : flow;
    case "race->target":
    case "balancer->backend": {
      const step = flow.race.find((s) => s.key === stepKey);
      return step ? { ...flow, race: flow.race.filter((s) => s.key !== stepKey), loose: [...flow.loose, step] } : flow;
    }
    case "trigger->race":
      return removeRaceBlock(flow);
    case "trigger->balancer":
      return removeBalancerBlock(flow);
    case "trigger->timeout":
    case "primary->timeout":
      return flow.timeout ? { ...flow, timeout: { ...flow.timeout, placement: "loose" } } : flow;
    case "timeout->primary":
      return flow.primary ? { ...flow, primary: null, loose: [...flow.loose, flow.primary] } : flow;
    case "timeout->fallback":
    case "group->fallback":
      return flow.fallback ? { ...flow, fallback: null, loose: [...flow.loose, flow.fallback] } : flow;
    case "trigger->group":
      // the group stays on the canvas, unwired; a backup behind it is left loose
      return flow.kind === "group" ? { ...flow, kind: "direct", fallback: null, loose: [...flow.loose, ...(flow.fallback ? [flow.fallback] : [])] } : flow;
    default:
      return flow;
  }
}

// ------------------------------------------------------------------ cards: several rules of one model name
/** The flow whose trigger block a flow's card hangs off (itself, unless it is another card of a trigger). */
export const hostKeyOf = (flow: Pick<Flow, "key" | "trigger">): string => flow.trigger ?? flow.key;

/** The cards of the trigger `flow` belongs to: its host first, then the other cards in order. */
export function cardsOf(flows: Flow[], flow: Flow): Flow[] {
  const host = hostKeyOf(flow);
  const cards = flows.filter((f) => hostKeyOf(f) === host);
  return cards.length ? [...cards.filter((f) => f.key === host), ...cards.filter((f) => f.key !== host)] : [flow];
}

/** A card is wired to the trigger: a server, race, load balancer or group block, or a Timeout block in front. */
export function hasCard(flow: Flow): boolean {
  if (flow.standalone) return false;
  if (flow.kind !== "direct") return true;
  return Boolean(flow.primary) || flow.timeout?.placement === "gate";
}

/** The servers of a card (not its fallback): the primary, or the race / load balancer / group members. */
export function cardSteps(flow: Flow): FlowStep[] {
  if (flow.kind === "group") return flow.group?.members ?? [];
  if (flow.kind === "race" || flow.kind === "balancer") return flow.race;
  return flow.primary ? [flow.primary] : [];
}

/** What a card's servers can serve together, in CAPABILITIES order ([] while no server is picked). */
export function cardCapabilities(flow: Flow, backendsById: Map<number, Backend>): Capability[] {
  const caps = cardSteps(flow).flatMap((s) => (s.backend_id !== null && backendsById.get(s.backend_id) ? capabilitiesOf(backendsById.get(s.backend_id)!) : []));
  return canonicalCapabilities(caps);
}

/** What a rule's servers serve together, its fallback included (the servers the engine may send a request of the
 * rule to; a Load Balancer has no fallback). A rule's applies_to is only ever compiled with these. */
export function ruleCapabilities(flow: Flow, backendsById: Map<number, Backend>): Capability[] {
  const steps = [...cardSteps(flow), ...(flow.kind !== "balancer" && flow.fallback ? [flow.fallback] : [])];
  return canonicalCapabilities(steps.flatMap((s) => (s.backend_id !== null && backendsById.get(s.backend_id) ? capabilitiesOf(backendsById.get(s.backend_id)!) : [])));
}

/** A rule's "Handles" split by what its servers serve: `kept` is compiled, `left` (stored before its servers changed,
 * or picked before a server was) never is. Empty for a rule without a list. */
export function servedScope(flow: Flow, backendsById: Map<number, Backend>): { kept: Capability[]; left: Capability[] } {
  if (!flow.appliesTo?.length) return { kept: [], left: [] };
  const serves = ruleCapabilities(flow, backendsById);
  const list = canonicalCapabilities(flow.appliesTo);
  return { kept: list.filter((c) => serves.includes(c)), left: list.filter((c) => !serves.includes(c)) };
}

/** What the readout says about types a save leaves out (null when there are none). */
export function leftOutNote(left: readonly Capability[]): string | null {
  if (!left.length) return null;
  const one = left.length === 1;
  return `${requestTypesLabel(left)}: none of this rule's servers serves ${one ? "it" : "them"}, so saving leaves ${one ? "it" : "them"} out (${one ? "that type" : "those types"} then ${one ? "follows" : "follow"} the * rule or Smart Auto-Routing).`;
}

/** How a card reads in other cards' notes: its server ("the Piper card"), else its kind of block. */
export function cardName(flow: Flow, backendsById: Map<number, Backend>): string {
  const names = cardSteps(flow).map((s) => (s.backend_id !== null ? backendsById.get(s.backend_id)?.name : undefined)).filter((n): n is string => Boolean(n));
  if (flow.kind === "direct" && names[0]) return names[0];
  const kind = flow.kind === "race" ? "race" : flow.kind === "balancer" ? "load balancer" : flow.kind === "group" ? "group" : "server";
  return names.length ? `${kind} (${names.join(", ")})` : `${kind} card`;
}

// What a trigger's request types are. Nothing is stored for them: each card keeps its rule's `applies_to` (undefined
// / null = "open", every request type no other card of the trigger names; a list; [] = nothing), and the trigger's
// chips are derived from the cards and what their servers serve, so saved rules come back exactly as stored.
const explicitOf = (flow: Flow): Capability[] | null => (flow.appliesTo == null ? null : canonicalCapabilities(flow.appliesTo));

/** What a card routes. An open card: what its servers serve that no other card's list names. A list: what of it its
 * servers serve (`handles`); the rest of it (`stale`, e.g. a scope saved before its server changed) stays stored until
 * it is removed on the trigger. */
export function cardTypes(cards: Flow[], flow: Flow, backendsById: Map<number, Backend>): { handles: Capability[]; stale: Capability[] } {
  const serves = cardCapabilities(flow, backendsById);
  const list = explicitOf(flow);
  if (list === null) {
    const claimed = new Set(cards.filter((f) => f.key !== flow.key && hasCard(f)).flatMap((f) => explicitOf(f) ?? []));
    return { handles: serves.filter((c) => !claimed.has(c)), stale: [] };
  }
  return { handles: list.filter((c) => serves.includes(c)), stale: list.filter((c) => !serves.includes(c)) };
}

/** A trigger's "Request types". */
export interface TriggerTypes {
  /** A card is wired to it. */
  wired: boolean;
  /** What its cards' servers serve together (CAPABILITIES order): the only types it shows. */
  offered: Capability[];
  /** What goes to one of its cards: switched on. */
  enabled: Capability[];
  /** Offered but routed by no card: switched off (those requests follow the * rule or Smart Auto-Routing). */
  off: Capability[];
  /** Types stored on a card whose servers cannot serve them (`served`: another card's servers can). */
  stale: Array<{ type: Capability; cards: string[]; served: boolean }>;
}

export function triggerTypes(cards: Flow[], backendsById: Map<number, Backend>): TriggerTypes {
  const live = cards.filter(hasCard);
  const offered = canonicalCapabilities(live.flatMap((f) => cardCapabilities(f, backendsById)));
  const types = live.map((f) => ({ flow: f, ...cardTypes(cards, f, backendsById) }));
  const enabled = canonicalCapabilities(types.flatMap((t) => t.handles));
  const stale = canonicalCapabilities(types.flatMap((t) => t.stale)).map((type) => ({ type, cards: types.filter((t) => t.stale.includes(type)).map((t) => cardName(t.flow, backendsById)), served: offered.includes(type) }));
  return { wired: live.length > 0, offered, enabled, off: offered.filter((c) => !enabled.includes(c)), stale };
}

/** The request types a trigger routes, for its model suggestions and Test Request blocks: null (every type) while no
 * server is wired to it yet. */
export function triggerScope(cards: Flow[], backendsById: Map<number, Backend>): Capability[] | null {
  const types = triggerTypes(cards, backendsById);
  return types.offered.length ? types.enabled : null;
}

/** `flow` with the list `list` (null = open); the same object when that is what it has. An open card that gets a
 * list remembers it was open (`reopen`). */
function withList(flow: Flow, list: Capability[] | null): Flow {
  const next = list === null ? null : canonicalCapabilities(list);
  const same = next === null ? flow.appliesTo === null : flow.appliesTo != null && sameCapabilities(flow.appliesTo, next);
  if (same) return flow;
  if (next === null) {
    const { reopen: _done, ...rest } = flow;
    return { ...rest, appliesTo: null };
  }
  return { ...flow, appliesTo: next, ...(flow.appliesTo == null ? { reopen: true } : {}) };
}

/** Of `candidates`, the card a request type goes to by default: of those whose servers serve it, the most specialised
 * (its servers serve the fewest types), the first one on a tie. */
function specialist(candidates: Flow[], capability: Capability, backendsById: Map<number, Backend>): Flow | undefined {
  let best: Flow | undefined;
  let size = Infinity;
  for (const f of candidates) {
    const serves = cardCapabilities(f, backendsById);
    if (serves.includes(capability) && serves.length < size) {
      best = f;
      size = serves.length;
    }
  }
  return best;
}

/** `capability` goes to the card `to` and to no other card (an open `to` takes it once no list names it). */
function give(cards: Flow[], capability: Capability, to: string): Flow[] {
  return cards.map((f) => {
    if (!hasCard(f) || f.appliesTo == null) return f;
    if (f.key === to) return withList(f, [...f.appliesTo, capability]);
    return f.appliesTo.includes(capability) ? withList(f, f.appliesTo.filter((c) => c !== capability)) : f;
  });
}

/**
 * The lists after a change, made consistent: with a type switched off (`off`), an open card gets a list of what it
 * handles without it (open, it would still be sent that type). With none switched off, the only card of a trigger
 * that handles every type its servers serve is open again (null), so its rule is saved as it always was, and so is a
 * card that was open before (`reopen`) whose list is what it would handle open. No other card becomes open: an open
 * card is also sent the types no wired server serves.
 */
function settle(cards: Flow[], backendsById: Map<number, Backend>, off: Capability[] = triggerTypes(cards, backendsById).off): Flow[] {
  const live = cards.filter(hasCard);
  return cards.map((f) => {
    if (!hasCard(f)) return f;
    if (off.length && f.appliesTo == null) return withList(f, cardTypes(cards, f, backendsById).handles.filter((c) => !off.includes(c)));
    const serves = cardCapabilities(f, backendsById);
    if (off.length || f.appliesTo == null || !serves.length) return f;
    if (live.length === 1 && sameCapabilities(f.appliesTo, serves)) return withList(f, null);
    if (f.reopen && !live.some((o) => o !== f && o.appliesTo == null) && sameCapabilities(f.appliesTo, cardTypes(cards, { ...f, appliesTo: undefined }, backendsById).handles)) return withList(f, null);
    return f;
  });
}

/** The flows of `after` that are not the same objects in `before`. */
const changedFrom = (before: Flow[], after: Flow[]): Flow[] => after.filter((f) => !before.includes(f));

/** What switching a trigger's request types does: the cards to store, and the cards it leaves handling nothing
 * (`saved`: a saved rule whose own list named a type switched off; the builder asks before that). */
export interface TypesChange {
  changes: Flow[];
  emptied: Array<{ key: string; name: string; lost: Capability[]; saved: boolean }>;
}

/**
 * Switch request types of a trigger on or off. Off: no card handles them any more (an open card gets a list without
 * them). On: the most specialised card whose servers serve the type takes it (a list that names it on a card that
 * cannot serve it lets go). Only types the trigger offers are switched.
 */
export function setTypesEnabled(cards: Flow[], capabilities: readonly Capability[], on: boolean, backendsById: Map<number, Backend>): TypesChange {
  const { offered, enabled } = triggerTypes(cards, backendsById);
  const types = canonicalCapabilities(capabilities).filter((c) => offered.includes(c));
  let next = cards;
  if (on) {
    for (const c of types.filter((t) => !enabled.includes(t))) {
      next = next.map((f) => (hasCard(f) && f.appliesTo?.includes(c) && !cardCapabilities(f, backendsById).includes(c) ? withList(f, f.appliesTo.filter((x) => x !== c)) : f));
      const to = specialist(next.filter(hasCard), c, backendsById);
      if (to) next = give(next, c, to.key);
    }
  } else {
    // every card that serves the type lets go of it; an open one gets a list (it would take it over otherwise)
    next = next.map((f) => {
      if (!hasCard(f) || !cardCapabilities(f, backendsById).some((c) => types.includes(c))) return f;
      return withList(f, (f.appliesTo ?? cardTypes(cards, f, backendsById).handles).filter((c) => !types.includes(c)));
    });
  }
  next = settle(next, backendsById, on ? undefined : canonicalCapabilities([...triggerTypes(cards, backendsById).off, ...types]));
  const emptied: TypesChange["emptied"] = [];
  if (!on)
    for (const f of cards.filter(hasCard)) {
      const lost = cardTypes(cards, f, backendsById).handles;
      const now = next.find((n) => n.key === f.key)!;
      if (!lost.length || cardTypes(next, now, backendsById).handles.length) continue;
      emptied.push({ key: f.key, name: cardName(f, backendsById), lost, saved: f.routeId !== null && Boolean(f.appliesTo?.some((c) => types.includes(c))) });
    }
  return { changes: changedFrom(cards, next), emptied };
}

/** A card's Handles chip: a type another card can serve too moves to this card, or (when this card has it) to the most
 * specialised other card that serves it. */
export function moveType(cards: Flow[], flow: Flow, capability: Capability, backendsById: Map<number, Backend>): Flow[] {
  if (!cardCapabilities(flow, backendsById).includes(capability)) return [];
  const { handles } = cardTypes(cards, flow, backendsById);
  let next = cards;
  if (handles.includes(capability)) {
    const to = specialist(cards.filter((f) => f.key !== flow.key && hasCard(f)), capability, backendsById);
    if (!to) return [];
    // a list on `to` takes it from an open card by itself; two open cards: this one gets a list without it
    next = give(to.appliesTo == null ? next.map((f) => (f.key === flow.key && f.appliesTo == null ? withList(f, handles) : f)) : next, capability, to.key);
  } else {
    next = give(next, capability, flow.key);
  }
  return changedFrom(cards, settle(next, backendsById));
}

/** The trigger's "Remove" of stored types its cards' servers cannot serve: each list keeps what its servers serve. */
export function removeStale(cards: Flow[], backendsById: Map<number, Backend>): Flow[] {
  const serves = (f: Flow) => cardCapabilities(f, backendsById);
  return changedFrom(cards, cards.map((f) => (hasCard(f) && f.appliesTo != null ? withList(f, f.appliesTo.filter((c) => serves(f).includes(c))) : f)));
}

/**
 * Request types follow the servers: the lists of a trigger's cards once blocks were wired, unwired or given other
 * servers (`before` -> `after`, the same trigger's cards). What the user switched off stays off, except what a card
 * now serves that it did not before (wiring a server adds what it serves, switched on); a list lets go of what its card
 * served before and no longer does; every type keeps the card that has it unless a card that just got it is more
 * specialised; a type no card has goes to the most specialised card that serves it. A type no wired server serves
 * any more is simply no longer offered. Returns the flows of `after` to change (none when no card's servers changed).
 */
export function followServers(before: Flow[], after: Flow[], backendsById: Map<number, Backend>): Flow[] {
  const serving = (cards: Flow[]) => new Map(cards.filter(hasCard).map((f) => [f.key, cardCapabilities(f, backendsById)]));
  const was = serving(before);
  const now = serving(after);
  const same = was.size === now.size && [...now].every(([key, caps]) => was.has(key) && sameCapabilities(was.get(key)!, caps));
  if (same) return [];
  const added = new Map([...now].map(([key, caps]) => [key, caps.filter((c) => !(was.get(key) ?? []).includes(c))]));
  const gained = new Set([...added.values()].flat());
  const offered = canonicalCapabilities([...now.values()].flat());
  const off = triggerTypes(before, backendsById).off.filter((c) => offered.includes(c) && !gained.has(c));
  // what a card's own servers stopped serving leaves its list (a type stored stale before stays, until removed)
  let next = after.map((f) => (now.has(f.key) && f.appliesTo != null ? withList(f, f.appliesTo.filter((c) => now.get(f.key)!.includes(c) || !(was.get(f.key) ?? []).includes(c))) : f));
  for (const c of offered) {
    if (off.includes(c)) {
      next = next.map((f) => (now.has(f.key) && f.appliesTo?.includes(c) ? withList(f, f.appliesTo.filter((x) => x !== c)) : f));
      continue;
    }
    const live = next.filter(hasCard);
    const owners = live.filter((f) => cardTypes(next, f, backendsById).handles.includes(c));
    if (owners.length > 1) continue; // two cards for one type: the conflict shows, the user decides
    const owner = owners[0];
    const gainers = live.filter((f) => f !== owner && added.get(f.key)?.includes(c));
    const to = specialist(owner ? [owner, ...gainers] : gainers.length ? gainers : live, c, backendsById);
    if (to && to !== owner) next = give(next, c, to.key);
  }
  return changedFrom(after, settle(next, backendsById, off));
}

/** `after` (a trigger's cards after an edit) with the lists `followServers` gives them: every flow that is not the
 * same object in `before`. */
export function withServers(before: Flow[], after: Flow[], backendsById: Map<number, Backend>): Flow[] {
  const fixes = followServers(before, after, backendsById);
  return changedFrom(before, after.map((f) => fixes.find((x) => x.key === f.key) ?? f));
}

/** What a card handles, as the builder shows it. */
export interface CardHandles {
  /** What its servers serve ([] while none is picked). */
  serves: Capability[];
  /** What goes down its cable: what it routes that its servers serve. */
  handles: Capability[];
  /** What another card of its trigger can serve too: the only types with chips (which card gets them). */
  shared: Capability[];
  /** A shared type this card does not handle -> the card that does (none: switched off on the trigger). */
  owner: Partial<Record<Capability, string>>;
  /** Stored types its servers cannot serve (removed on the trigger). */
  stale: Capability[];
  /** Why this card cannot be saved with the others (two cards for one request type, or none for it), or null. */
  conflict: string | null;
  /** The only card of its trigger. */
  single: boolean;
}

export function cardHandles(cards: Flow[], flow: Flow, backendsById: Map<number, Backend>): CardHandles {
  const others = cards.filter((f) => f.key !== flow.key && hasCard(f));
  const { handles, stale } = cardTypes(cards, flow, backendsById);
  const serves = cardCapabilities(flow, backendsById);
  const shared = serves.filter((c) => others.some((o) => cardCapabilities(o, backendsById).includes(c)));
  const owner: Partial<Record<Capability, string>> = {};
  for (const c of shared.filter((x) => !handles.includes(x))) {
    const other = others.find((o) => cardTypes(cards, o, backendsById).handles.includes(c));
    if (other) owner[c] = cardName(other, backendsById);
  }
  const explicit = explicitOf(flow);
  const claimedBy: Partial<Record<Capability, string>> = {};
  for (const other of others) for (const c of explicitOf(other) ?? []) claimedBy[c] ??= cardName(other, backendsById);
  let conflict: string | null = null;
  if (explicit !== null && explicit.length === 0 && serves.length) conflict = NO_TYPE;
  else if (explicit === null && others.some((o) => explicitOf(o) === null)) {
    const twin = others.find((o) => explicitOf(o) === null)!;
    conflict = `The ${cardName(twin, backendsById)} card also takes every other request type: use the Handles chips to pick what each card handles.`;
  } else if (explicit) {
    const both = explicit.filter((c) => claimedBy[c]);
    if (both.length) conflict = `${both.map((c) => CAPABILITY_META[c].label).join(", ")} ${both.length === 1 ? "is" : "are"} also handled by the ${claimedBy[both[0]]} card: each request type goes to one card.`;
  }
  return { serves, handles, shared, owner, stale, conflict, single: others.length === 0 };
}

/** Why a card with a server cannot be saved while it handles no request type. */
export const NO_TYPE = "This card handles no request type: switch one on in the trigger's Request types (or remove the card).";
/** Why a card whose list names only types its servers do not serve cannot be saved. */
export const NOT_SERVED = (left: readonly Capability[]) =>
  `None of this card's servers serves ${requestTypesLabel(left)}, the only ${left.length === 1 ? "type" : "types"} it handles: switch on one they serve in the trigger's Request types (or remove the card).`;

/**
 * The request types the blocks of `flow` are sent: its card's own list; without one, what no other card of its
 * trigger names ("every other request type"); null = every request type (the only card of a trigger without a list,
 * a block on its own) or not known yet (a card that handles nothing so far).
 */
export function cardRequestTypes(cards: Flow[], flow: Flow): Capability[] | null {
  if (flow.appliesTo?.length) return canonicalCapabilities(flow.appliesTo);
  if (flow.appliesTo) return null;
  const claimed = new Set(cards.filter((f) => f.key !== flow.key && hasCard(f)).flatMap((f) => explicitOf(f) ?? []));
  return claimed.size ? CAPABILITIES.filter((c) => !claimed.has(c)) : null;
}

/** What RMT may send one target of `flow` (its server `backend`): what the card is sent that the server serves.
 * undefined while that is not known (no server picked) or when it is nothing. */
export function targetRequestTypes(cards: Flow[], flow: Flow, backend: Backend | undefined): Capability[] | undefined {
  if (!backend) return undefined;
  const handled = cardRequestTypes(cards, flow);
  const serves = capabilitiesOf(backend).filter((c) => !handled || handled.includes(c));
  return serves.length ? serves : undefined;
}

/** What goes down each cable of a trigger, one line per card: "Text to speech for en_US-lessac → piper". */
export function cableSummary(cards: Flow[], backendsById: Map<number, Backend>): Array<{ key: string; text: string }> {
  return cards.filter(hasCard).map((f) => {
    const { handles } = cardTypes(cards, f, backendsById);
    const model = f.model.trim() === CATCH_ALL ? "any model" : f.model.trim() || "…";
    return { key: f.key, text: `${handles.length ? requestTypesLabel(handles) : "Nothing yet"} for ${model} → ${cardName(f, backendsById)}` };
  });
}

/**
 * A rule that never had a scope (or a new one) goes back to having none when its card is open again (null), so its
 * payload is exactly what it always was; a saved scope that is what its servers serve comes back as saved (a type
 * switched off and on again changes nothing). Any other null clears a saved scope.
 */
export function restoreUnscoped(flow: Flow, saved: Flow | undefined, backendsById?: Map<number, Backend>): Flow {
  if (flow.appliesTo !== null) return flow;
  if (!saved?.appliesTo?.length) {
    const { appliesTo: _cleared, ...rest } = flow;
    return rest;
  }
  return backendsById && sameCapabilities(saved.appliesTo, cardCapabilities(flow, backendsById)) ? { ...flow, appliesTo: canonicalCapabilities(saved.appliesTo) } : flow;
}

/** The problems that keep a trigger's cards from being saved together (each card's own come from compileFlow). */
export function cardsProblems(cards: Flow[], backendsById: Map<number, Backend>): string[] {
  const out: string[] = [];
  for (const card of cards) {
    if (!hasCard(card) && cards.length > 1) continue; // its own compile problem says so
    const conflict = cardHandles(cards, card, backendsById).conflict;
    if (conflict && !out.includes(conflict)) out.push(conflict);
  }
  return out;
}

/**
 * Saved rules of one name come back as one trigger with a card each: within a workspace, the rules of a name hang
 * off one host (the rule for every other request type, else the oldest). A draft keeps the trigger it was wired to
 * while that card exists; a draft with a trigger of its own stays on its own until it is saved.
 */
export function groupCards(flows: Flow[]): Flow[] {
  const keys = new Set(flows.map((f) => f.key));
  const byName = new Map<string, Flow[]>();
  for (const f of flows) {
    if (f.standalone || f.routeId === null || (f.trigger && keys.has(f.trigger))) continue;
    const name = f.model.trim();
    if (!name) continue;
    const id = `${workspaceOf(f)}\u0000${name}`;
    byName.set(id, [...(byName.get(id) ?? []), f]);
  }
  const hostOf = new Map<string, string>();
  for (const members of byName.values()) {
    if (members.length < 2) continue;
    const sorted = [...members].sort((a, b) => (a.routeId ?? 0) - (b.routeId ?? 0));
    const host = sorted.find((f) => f.appliesTo == null) ?? sorted[0];
    for (const f of members) if (f !== host) hostOf.set(f.key, host.key);
  }
  return flows.map((f) => {
    const wanted = f.trigger && keys.has(f.trigger) && f.trigger !== f.key ? f.trigger : hostOf.get(f.key);
    if (wanted === f.trigger) return f;
    if (wanted) return { ...f, trigger: wanted };
    const { trigger: _gone, ...rest } = f;
    return rest;
  });
}

/** A new card of `host`'s trigger, made of `card` (a block dropped on its own, or a block moved out of a rule). It
 * handles nothing until `withServers` gives it what its servers serve. */
export function branchFrom(cards: Flow[], card: Flow): Flow {
  const host = cards[0];
  return { ...card, standalone: undefined, trigger: host.key, model: host.model, workspace: workspaceOf(host), enabled: host.enabled, triggerPos: undefined, appliesTo: [] };
}

/**
 * A trigger that already has a card, wired into another block (`target`, a node of the canvas): that block becomes
 * another card of the trigger, for what its servers serve (`followServers`: a type another card has stays there
 * unless the new card is more specialised). Never a race, and never merged into the cards there are. Returns the
 * flows to store (`changes`: the other cards that change, then the new card), or why nothing happens (`refused`).
 * `positionOf` is where a node is on screen: a block moved out of a card keeps its spot.
 */
export function wireCard(
  flows: Flow[],
  host: Flow,
  target: { nodeId: string; flowKey: string; kind: "trigger" | "race" | "timeout" | "group" | "balancer" | "step"; stepKey?: string },
  backendsById: Map<number, Backend>,
  positionOf: (nodeId: string) => Position | undefined = () => undefined,
): { changes: Flow[]; card: Flow } | { refused: string } {
  const cards = cardsOf(flows, host);
  const other = flows.find((f) => f.key === target.flowKey);
  if (!other) return { refused: "That block is not on this canvas any more." };
  const added = (card: Flow, rest: Flow[] = cards) => {
    const changes = withServers(cards, [...rest, card], backendsById);
    const made = changes.find((f) => f.key === card.key) ?? card;
    return { changes: [...changes.filter((f) => f.key !== card.key), made], card: made };
  };
  if (other.standalone) {
    // a block dropped on its own (with whatever is wired behind it): a card as it stands, same key, same spots
    return added(branchFrom(cards, other));
  }
  const own = cards.some((c) => c.key === other.key);
  const found = target.kind === "step" ? findStep(other, target.stepKey!) : null;
  if (own) {
    if (found?.slot !== "loose") return { refused: "This block is already part of a card of this trigger." };
    // a block of these cards that is not wired: a card of its own, where it stands
    const card = branchFrom(cards, newFlow({ workspace: workspaceOf(host), primary: { ...found.step, pos: positionOf(target.nodeId) ?? found.step.pos } }));
    return added(card, cards.map((c) => (c.key === other.key ? removeStep(other, found.step.key) : c)));
  }
  if (!found || found.slot === "loose") return { refused: `That block belongs to the rule for ${other.model.trim() || "another model"}: wire a Route to Server block of it, or drop a new block.` };
  // a server block of another rule: a new card drawn as that very block (a shared block)
  const step = newStep({ backend_id: found.step.backend_id, upstream_model: found.step.upstream_model, wake: found.step.wake, settings: found.step.settings ?? null, link: target.nodeId });
  return added(branchFrom(cards, newFlow({ workspace: workspaceOf(host), primary: step })));
}

/**
 * A draft card of a trigger whose card was unwired or removed: what is left of it stands on its own again (a
 * standalone block, nothing lost), or null when nothing is left.
 */
export function looseCard(flow: Flow): Flow | null {
  const left = [...flow.loose, ...(flow.fallback ? [flow.fallback] : [])];
  if (!left.length && !flow.timeout && !flow.group) return null;
  const [primary, ...rest] = left;
  const { trigger: _trigger, appliesTo: _scope, reopen: _reopen, ...own } = flow;
  return { ...own, standalone: true, kind: "direct", primary: primary ?? null, fallback: null, race: [], loose: rest };
}

/** Every card of a trigger compiled (the trigger's own problems first), or the problems in the way. */
export function compileCards(cards: Flow[], backendsById: Map<number, Backend>): { inputs: RouteInput[] | null; problems: string[]; notes?: string[] } {
  const compiled = cards.map((f) => compileFlow(f, backendsById));
  const problems = [...compiled.flatMap((c) => c.problems), ...cardsProblems(cards, backendsById)].filter((p, i, all) => all.indexOf(p) === i);
  const notes = compiled.flatMap((c) => c.notes ?? []).filter((n, i, all) => all.indexOf(n) === i);
  return problems.length ? { inputs: null, problems } : { inputs: compiled.map((c) => c.input!), problems: [], ...(notes.length ? { notes } : {}) };
}

// ------------------------------------------------------------------ shared blocks (several rules, one block)
/** A shared step that lost its wire is not a block of its own: it is dropped instead of left loose. */
export function dropLooseLinks(flow: Flow): Flow {
  return flow.loose.some((s) => s.link) ? { ...flow, loose: flow.loose.filter((s) => !s.link) } : flow;
}

/**
 * Wire a block of `into` to a Route to Server block that already belongs to another rule (`host`, drawn as node
 * `hostId`): `into` gets its own step with the same server settings, drawn as that very block (no duplicate).
 * Returns `into` itself when the connection is meaningless.
 */
export function linkBlockWhy(into: Flow, source: { handle: FlowHandle; stepKey?: string }, host: FlowStep, hostId: string): Wired {
  if (allSteps(into).some((s) => s.link === hostId)) return { flow: into, refused: "This rule is already wired into that block." };
  const step = newStep({ backend_id: host.backend_id, upstream_model: host.upstream_model, wake: host.wake, settings: host.settings ?? null, link: hostId });
  const merged: Flow = { ...into, loose: [...into.loose, step] };
  const next = connect(merged, source, step.key);
  return next.refused ? { flow: into, refused: next.refused } : { ...next, flow: dropLooseLinks(next.flow) };
}

export function linkBlock(into: Flow, source: { handle: FlowHandle; stepKey?: string }, host: FlowStep, hostId: string): Flow {
  return linkBlockWhy(into, source, host, hostId).flow;
}

/** Server settings a shared block keeps the same in every rule wired into it (Advanced Settings included). */
export const SHARED_FIELDS = ["backend_id", "upstream_model", "wake", "settings"] as const;

// Compared by value: settings are objects that round-trip through JSON (drafts in localStorage).
const sameField = (a: FlowStep, b: FlowStep, f: (typeof SHARED_FIELDS)[number]) => (f === "settings" ? JSON.stringify(a.settings ?? null) === JSON.stringify(b.settings ?? null) : a[f] === b[f]);

/** `flow` with every step drawn as `hostId` given the host's server settings (null if nothing changed). */
export function syncLinked(flow: Flow, hostId: string, host: FlowStep): Flow | null {
  const stale = allSteps(flow).filter((s) => s.link === hostId && SHARED_FIELDS.some((f) => !sameField(s, host, f)));
  if (!stale.length) return null;
  let next = flow;
  for (const s of stale) next = updateStep(next, s.key, { backend_id: host.backend_id, upstream_model: host.upstream_model, wake: host.wake, settings: host.settings ?? null });
  return next;
}

/** `flow` without the steps drawn as `hostId` (the shared block was removed), or null if it had none. */
export function unlinkRemoved(flow: Flow, hostId: string): Flow | null {
  const gone = allSteps(flow).filter((s) => s.link === hostId);
  if (!gone.length) return null;
  return gone.reduce((f, s) => without(f, s.key), flow);
}

/** Node id -> host node id of every shared step of saved rules (browser localStorage; the server does not need it). */
export type LinkMap = Record<string, string>;
const LINKS_KEY = "rmt-flow-links";

export function loadLinks(): LinkMap {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(LINKS_KEY) ?? "{}");
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as LinkMap) : {};
  } catch {
    return {};
  }
}

export function saveLinks(links: LinkMap): void {
  try {
    window.localStorage.setItem(LINKS_KEY, JSON.stringify(links));
  } catch {
    /* ignore */
  }
}

/** Saved rules come back with their shared blocks: a stored link is used while its host still runs the same server. */
export function applyLinks(flows: Flow[], links: LinkMap): Flow[] {
  const steps = new Map<string, FlowStep>();
  for (const f of flows) for (const s of allSteps(f)) steps.set(nodeId.step(f.key, s.key), s);
  return flows.map((f) => {
    let next = f;
    for (const s of allSteps(f)) {
      const hostId = links[nodeId.step(f.key, s.key)];
      const host = hostId ? steps.get(hostId) : undefined;
      if (host && host !== s && host.backend_id === s.backend_id) next = updateStep(next, s.key, { link: hostId });
    }
    return next;
  });
}

/** Pairs of steps of a draft and the rule it was saved as (the saved rule has server-side step keys). */
export function stepPairs(from: Flow, to: Flow): Array<[FlowStep, FlowStep]> {
  const pairs: Array<[FlowStep, FlowStep]> = [];
  if (from.primary && to.primary) pairs.push([from.primary, to.primary]);
  if (from.fallback && to.fallback) pairs.push([from.fallback, to.fallback]);
  for (const candidate of from.race) {
    const saved = to.race.find((s) => s.backend_id === candidate.backend_id);
    if (saved) pairs.push([candidate, saved]);
  }
  return pairs;
}

/**
 * After `from` was saved as `to`: the shared steps of `to` are remembered, and links into blocks of `from` follow
 * them to their new node ids. Returns the node id renames (old -> new) so unsaved drafts can follow as well.
 */
export function rememberLinks(from: Flow, to: Flow): Record<string, string> {
  const links = loadLinks();
  const renamed: Record<string, string> = {};
  for (const step of [...allSteps(to)]) delete links[nodeId.step(to.key, step.key)];
  for (const [a, b] of stepPairs(from, to)) {
    const oldId = nodeId.step(from.key, a.key);
    const newId = nodeId.step(to.key, b.key);
    if (a.link) links[newId] = a.link;
    if (oldId !== newId) renamed[oldId] = newId;
  }
  for (const [id, host] of Object.entries(links)) if (renamed[host]) links[id] = renamed[host];
  saveLinks(links);
  return renamed;
}

/** `flow` with its links into renamed blocks updated (null if it has none). */
export function relink(flow: Flow, renamed: Record<string, string>): Flow | null {
  const moved = allSteps(flow).filter((s) => s.link && renamed[s.link]);
  if (!moved.length) return null;
  return moved.reduce((f, s) => updateStep(f, s.key, { link: renamed[s.link!] }), flow);
}

/**
 * Pin every block where it is on screen. Dragging one block must never move another one: blocks that were laid
 * out automatically (never placed by hand) would otherwise be re-laid around the dragged block.
 */
export function pinPositions(positions: PositionMap, onScreen: Array<{ id: string; position: Position }>, moved: Array<{ id: string; position: Position }>): PositionMap {
  const next: PositionMap = { ...positions };
  for (const n of onScreen) if (!next[n.id] && Number.isFinite(n.position.x) && Number.isFinite(n.position.y)) next[n.id] = { x: n.position.x, y: n.position.y };
  for (const n of moved) next[n.id] = { x: n.position.x, y: n.position.y };
  return next;
}

// ------------------------------------------------------------------ compile & validate
export interface CompiledFlow {
  input: RouteInput | null;
  problems: string[];
  /** What the readout says about the compiled rule: request types the save leaves out. */
  notes?: string[];
}

export function compileFlow(flow: Flow, backendsById: Map<number, Backend>): CompiledFlow {
  const problems: string[] = [];
  const model = flow.model.trim();
  const nameOf = (id: number | null) => (id !== null ? backendsById.get(id)?.name ?? `server #${id}` : "the server");
  const checkStep = (step: FlowStep, label: string) => {
    if (step.backend_id === null) problems.push(`Pick a server for the ${label} block.`);
    else if (!backendsById.has(step.backend_id)) problems.push(`The ${label} server no longer exists.`);
    else if (step.wake && !backendsById.get(step.backend_id)!.wol_enabled) problems.push(`${nameOf(step.backend_id)} has no Wake-on-LAN configured, so it cannot be woken on demand.`);
    for (const p of settingsProblems(step.settings)) problems.push(`Advanced settings of the ${label} block: ${p}`);
  };
  if (flow.standalone) return { input: null, problems: ["This block has no trigger yet: add an Incoming Model Request block and drag its Route to ➔ port onto this block."] };
  if (!model) problems.push("Choose which requested model this rule applies to.");
  if (flow.appliesTo && flow.appliesTo.length === 0 && cardCapabilities(flow, backendsById).length) problems.push(NO_TYPE);
  // only the request types its servers serve are compiled: a list of nothing else cannot be saved
  const scoped = servedScope(flow, backendsById);
  if (scoped.left.length && !scoped.kept.length && ruleCapabilities(flow, backendsById).length) problems.push(NOT_SERVED(scoped.left));
  if (flow.loose.length) problems.push(`${flow.loose.length} server block${flow.loose.length === 1 ? " is" : "s are"} not connected yet (wire or remove ${flow.loose.length === 1 ? "it" : "them"}).`);
  const timeout = flow.timeout ?? null;
  if (timeout) {
    if (flow.kind === "race") problems.push("A Timeout block works with Route to Server blocks, not with a race: remove it or the race block.");
    else if (flow.kind === "balancer") problems.push("A Timeout block works with Route to Server blocks, not with a Load Balancer: remove it.");
    else if (timeout.placement === "loose") problems.push("Connect the Timeout block: wire the trigger's Route to ➔ into it, or a server's If Offline / Timeout ➔ port.");
    else {
      if (timeout.placement === "gate" && !flow.primary) problems.push("Wire the Timeout block's Try Primary ➔ port into a Route to Server block.");
      if (!flow.fallback) problems.push("Wire the Timeout block's If No Response ➔ port into a backup Route to Server block.");
    }
    if (!(timeout.seconds > 0)) problems.push("Enter the timeout in seconds (more than 0).");
  }
  const inlineTimeout = !timeout && flow.kind === "direct" && flow.fallback ? (flow.primary?.timeoutSeconds ?? null) : null;
  if (inlineTimeout !== null && !(inlineTimeout > 0)) problems.push("The timeout on the Route to Server block must be more than 0 seconds (or empty).");
  if (flow.group && flow.kind !== "group") problems.push("Wire the trigger's Route to ➔ into the Group block, or remove the Group block.");
  if (flow.kind === "group") {
    const members = flow.group?.members ?? [];
    if (timeout) problems.push("A Timeout block works with Route to Server blocks, not with a group: remove it.");
    if (!members.length) problems.push("Add at least one server to the Group block.");
    members.forEach((s, i) => checkStep(s, `group server ${i + 1}`));
    const ids = members.map((s) => s.backend_id).filter((id): id is number => id !== null);
    if (new Set(ids).size !== ids.length) problems.push("Each server in the group must be a different server.");
    if (flow.fallback) checkStep(flow.fallback, "fallback");
  } else if (flow.kind === "direct") {
    if (!flow.primary) problems.push(timeout?.placement === "gate" || flow.group ? "" : "Connect a Route to Server block to the trigger.");
    else checkStep(flow.primary, "Route to Server");
    if (flow.fallback) {
      checkStep(flow.fallback, "fallback");
      if (flow.primary && flow.fallback.backend_id !== null && flow.fallback.backend_id === flow.primary.backend_id && (flow.fallback.upstream_model.trim() || model) === (flow.primary.upstream_model.trim() || model))
        problems.push("The fallback must be a different server or a different model than the primary.");
    }
  } else if (flow.kind === "balancer") {
    if (!flow.race.length) problems.push("Wire at least one Route to Server block into the Load Balancer's BACKENDS ➔ port.");
    flow.race.forEach((s, i) => checkStep(s, `load balancer backend ${i + 1}`));
    const ids = flow.race.map((s) => s.backend_id).filter((id): id is number => id !== null);
    if (new Set(ids).size !== ids.length) problems.push("Each load balancer backend must be a different server.");
  } else {
    if (flow.race.length < 2) problems.push("A race needs at least two Route to Server blocks connected.");
    flow.race.forEach((s, i) => checkStep(s, `race candidate ${i + 1}`));
    const ids = flow.race.map((s) => s.backend_id).filter((id): id is number => id !== null);
    if (new Set(ids).size !== ids.length) problems.push("Each race candidate must be a different server.");
    if (flow.fallback) checkStep(flow.fallback, "fallback");
  }
  const issues = problems.filter(Boolean);
  if (issues.length) return { input: null, problems: issues };

  const upstream = (step: FlowStep) => step.upstream_model.trim() || model;
  const fallback = flow.fallback;
  // Sent once the rule has (or had) a scope: null switches it back to every endpoint; a rule that never had one keeps
  // the payload it always had (the server keeps what is stored when the field is left out).
  // Only what its servers serve: a type none of them serves is left out (and the readout says so).
  const scope = flow.appliesTo === undefined ? {} : { applies_to: flow.appliesTo?.length ? scoped.kept : null };
  const left = leftOutNote(scoped.left);
  const notes = left ? { notes: [left] } : {};
  // Always sent (null = none), so removing a target's settings clears them on the server.
  const params = (step: FlowStep | null) => (step ? normalizeSettings(step.settings) : null);
  if (flow.kind === "balancer") {
    return {
      problems,
      ...notes,
      input: {
        public_model_name: model,
        routing_mode: "BALANCER",
        primary_backend_id: null,
        primary_upstream_model: null,
        fallback_backend_id: null,
        fallback_upstream_model: null,
        offline_policy: "FAIL_IMMEDIATELY",
        fallback_wake_primary: false,
        fallback_wake_if_sleeping: false,
        is_enabled: flow.enabled,
        workspace: workspaceOf(flow),
        ...scope,
        race_targets: flow.race.map((s) => ({ backend_id: s.backend_id!, upstream_model_name: upstream(s), priority_weight: 1, wake_if_sleeping: s.wake, params: params(s) })),
        race_strategy: "complete",
        timeout_seconds: null,
        primary_params: null,
        fallback_params: null,
      },
    };
  }
  if (flow.kind === "group") {
    const members = flow.group!.members;
    return {
      problems,
      ...notes,
      input: {
        public_model_name: model,
        routing_mode: "LOAD_BALANCE",
        primary_backend_id: null,
        primary_upstream_model: null,
        fallback_backend_id: fallback?.backend_id ?? null,
        fallback_upstream_model: fallback ? upstream(fallback) : null,
        offline_policy: fallback ? "FALLBACK_MODEL" : "FAIL_IMMEDIATELY",
        fallback_wake_primary: false,
        fallback_wake_if_sleeping: Boolean(fallback?.wake),
        is_enabled: flow.enabled,
        workspace: workspaceOf(flow),
        ...scope,
        // "same as requested" members keep the requested name: the server hosting it is picked at request time
        race_targets: members.map((s) => ({ backend_id: s.backend_id!, upstream_model_name: upstream(s), priority_weight: 1, wake_if_sleeping: s.wake, params: params(s) })),
        race_strategy: "complete",
        timeout_seconds: null,
        primary_params: null,
        fallback_params: params(fallback),
      },
    };
  }
  if (flow.kind === "direct") {
    const primary = flow.primary!;
    return {
      problems,
      ...notes,
      input: {
        public_model_name: model,
        routing_mode: "PRIMARY_FALLBACK",
        primary_backend_id: primary.backend_id,
        primary_upstream_model: upstream(primary),
        fallback_backend_id: fallback?.backend_id ?? null,
        fallback_upstream_model: fallback ? upstream(fallback) : null,
        offline_policy: fallback ? "FALLBACK_MODEL" : primary.wake ? "WAKE_ON_DEMAND" : "FAIL_IMMEDIATELY",
        fallback_wake_primary: Boolean(fallback && primary.wake),
        fallback_wake_if_sleeping: Boolean(fallback?.wake),
        is_enabled: flow.enabled,
        workspace: workspaceOf(flow),
        ...scope,
        race_targets: [],
        race_strategy: "complete",
        timeout_seconds: timeout ? timeout.seconds : inlineTimeout,
        primary_params: params(primary),
        fallback_params: params(fallback),
      },
    };
  }
  return {
    problems,
    ...notes,
    input: {
      public_model_name: model,
      routing_mode: "RACE_FASTEST",
      primary_backend_id: null,
      primary_upstream_model: null,
      fallback_backend_id: fallback?.backend_id ?? null,
      fallback_upstream_model: fallback ? upstream(fallback) : null,
      offline_policy: fallback ? "FALLBACK_MODEL" : flow.race.some((s) => s.wake) ? "WAKE_ON_DEMAND" : "FAIL_IMMEDIATELY",
      fallback_wake_primary: false,
      fallback_wake_if_sleeping: Boolean(fallback?.wake),
      is_enabled: flow.enabled,
      workspace: workspaceOf(flow),
      ...scope,
      race_targets: flow.race.map((s) => ({ backend_id: s.backend_id!, upstream_model_name: upstream(s), priority_weight: 1, wake_if_sleeping: s.wake, params: params(s) })),
      race_strategy: flow.raceStrategy ?? "complete",
      timeout_seconds: null,
      primary_params: null,
      fallback_params: params(fallback),
    },
  };
}

// ------------------------------------------------------------------ plain-English readout
const code = (s: string) => `\`${s}\``;

function stepPhrase(step: FlowStep, model: string, backendsById: Map<number, Backend>): string {
  const name = step.backend_id !== null ? backendsById.get(step.backend_id)?.name ?? `server #${step.backend_id}` : "…";
  const upstream = step.upstream_model.trim();
  let out = code(name);
  if (upstream && upstream !== model) out += ` (${code(upstream)})`;
  return out;
}

function list(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/**
 * Live sentence for a flow, e.g.
 *   If requested model == `gemma4:12b` ➔ send to `Server 2`, and if unavailable ➔ send to `Server 1` (`gemma4:e4b`).
 * Incomplete flows read naturally too ("… ➔ pick a server").
 */
export function describeFlow(flow: Flow, backendsById: Map<number, Backend>): string {
  const model = flow.model.trim();
  if (flow.standalone) {
    const steps = flow.kind === "race" || flow.kind === "balancer" ? flow.race : flow.group ? flow.group.members : flow.primary ? [flow.primary] : [];
    const named = steps.filter((s) => s.backend_id !== null).map((s) => stepPhrase(s, model, backendsById));
    return `Standalone ${flow.kind === "race" ? "Race Servers" : flow.kind === "balancer" ? "Load Balancer" : flow.group ? "Group" : "Route to Server"} block${named.length ? ` (${list(named)})` : ""}: not part of a rule yet.`;
  }
  // A rule for one kind of request says so ("If a Text to speech request asks for ..."), naming only what its servers
  // serve of its list; other rules read as always.
  const served = flow.appliesTo?.filter((c) => cardCapabilities(flow, backendsById).includes(c)) ?? [];
  const kind = flow.appliesTo?.length ? scopeLabel(served.length ? served : flow.appliesTo) : null;
  const head = kind
    ? model === CATCH_ALL
      ? `If a ${kind} request asks for any model (catch-all) ➔ `
      : `If a ${kind} request asks for ${model ? code(model) : "…"} ➔ `
    : model === CATCH_ALL
      ? "If any model is requested (catch-all) ➔ "
      : `If requested model == ${model ? code(model) : "…"} ➔ `;
  if (flow.kind === "balancer") {
    const backends = flow.race.filter((s) => s.backend_id !== null);
    if (!backends.length) return head + "wire servers into the Load Balancer's BACKENDS ➔ port.";
    return head + `load-balance across ${list(backends.map((s) => stepPhrase(s, model, backendsById)))} (fewest requests in flight, fastest recent first token, lowest ping first; the others take over if it fails).`;
  }
  if (flow.kind === "group") {
    const members = (flow.group?.members ?? []).filter((s) => s.backend_id !== null);
    if (!members.length) return head + "add servers to the group.";
    let out = head + `load-balance across ${list(members.map((s) => stepPhrase(s, model, backendsById)))} (least busy, most responsive server first; the others take over if it fails)`;
    if (flow.fallback) out += `, and if all are busy or unavailable ➔ send to ${stepPhrase(flow.fallback, model, backendsById)}${flow.fallback.wake ? ", waking it first if asleep" : ""}`;
    return out + ".";
  }
  if (flow.kind === "race") {
    if (flow.race.length === 0) return head + "connect servers to the race block.";
    const names = flow.race.map((s) => stepPhrase(s, model, backendsById));
    const wins = flow.raceStrategy === "token" ? "the first server to stream a token wins" : flow.raceStrategy === "ping" ? "the first server to answer wins" : "return the first complete answer";
    let out = head + `race ${list(names)}, ${wins}`;
    const waking = flow.race.filter((s) => s.wake && s.backend_id !== null);
    if (waking.length) out += ` (waking ${list(waking.map((s) => code(backendsById.get(s.backend_id!)?.name ?? "server")))} first if asleep)`;
    if (flow.fallback) out += `, and if none is available ➔ send to ${stepPhrase(flow.fallback, model, backendsById)}${flow.fallback.wake ? ", waking it first if asleep" : ""}`;
    return out + ".";
  }
  if (!flow.primary) return head + "connect a Route to Server block.";
  if (flow.primary.backend_id === null) return head + "pick a server.";
  let out = head + `send to ${stepPhrase(flow.primary, model, backendsById)}`;
  const seconds = flow.timeout && flow.timeout.placement !== "loose" ? flow.timeout.seconds : flow.primary.timeoutSeconds;
  if (flow.fallback) {
    if (flow.primary.wake) out += " (waking it in the background)";
    out += seconds ? `, and if it does not respond within ${seconds}s or is unavailable ➔ send to ${stepPhrase(flow.fallback, model, backendsById)}` : `, and if unavailable ➔ send to ${stepPhrase(flow.fallback, model, backendsById)}`;
    if (flow.fallback.wake) out += ", waking it first if asleep";
  } else if (flow.primary.wake) {
    out += ", waking it first if asleep";
  } else {
    out += " (error if unavailable)";
  }
  return out + ".";
}

/** Split a describeFlow() sentence into text / code segments for rendering. */
export function sentenceSegments(sentence: string): Array<{ text: string; code: boolean }> {
  return sentence
    .split("`")
    .map((text, i) => ({ text, code: i % 2 === 1 }))
    .filter((seg) => seg.text.length > 0);
}

// ------------------------------------------------------------------ canvas graph layout
export interface FlowNodeSpec {
  id: string;
  type: "trigger" | "server" | "race" | "timeout" | "group" | "balancer";
  position: { x: number; y: number };
  flowKey: string;
  stepKey?: string;
  slot?: Slot;
}
export interface FlowEdgeSpec {
  id: string;
  kind: FlowEdgeKind;
  source: string;
  sourceHandle: string;
  target: string;
  targetHandle: string;
  flowKey: string;
  stepKey?: string;
}

/** Blocks are 320px wide: columns leave a 200px corridor for the wires (and their × buttons) between them. */
export const COLUMN_X = [0, 520, 1040, 1560];
/** Vertical space between two rules stacked on the canvas (All Flows shows many of them). */
export const ROW_GAP = 200;
/** All Flows: vertical space between the bands of two workspaces (each band holds one workspace's rules). */
export const WORKSPACE_GAP = 260;
/** Height a block is assumed to take (server blocks with a model picker, wake toggle and Advanced settings row are
 * ~292px). */
export const NODE_H = 310;
export const RACE_STEP_H = 330;
/** The "If Offline / Fails" port sits bottom-right, so the backup block is placed one step lower by default. */
export const FALLBACK_DROP = 120;
/** Extra height of an expanded Group block per server inside it (server, model and Advanced settings rows). */
export const GROUP_MEMBER_H = 126;
/** Vertical space between two cards of one trigger, stacked below each other: a card's server block is taller than
 * NODE_H by its Handles chips and its Race with… / Load-balance with… row (~90px), and still keeps ~30px of air. */
export const CARD_GAP = 120;
/** Extra height of a block that is a card of its trigger (its Handles chips, and on a server its Race with… row). */
export const CARD_EXTRA_H = 90;
/** Extra height of a trigger block: its Request types chips. */
export const TRIGGER_EXTRA_H = 80;

export const nodeId = {
  trigger: (flowKey: string) => `${flowKey}:trigger`,
  race: (flowKey: string) => `${flowKey}:race`,
  timeout: (flowKey: string) => `${flowKey}:timeout`,
  group: (flowKey: string) => `${flowKey}:group`,
  balancer: (flowKey: string) => `${flowKey}:balancer`,
  step: (flowKey: string, stepKey: string) => `${flowKey}:step:${stepKey}`,
};

export function parseNodeId(id: string): { flowKey: string; kind: "trigger" | "race" | "timeout" | "group" | "balancer" | "step"; stepKey?: string } | null {
  const parts = id.split(":");
  if (parts.length === 2 && (parts[1] === "trigger" || parts[1] === "race" || parts[1] === "timeout" || parts[1] === "group" || parts[1] === "balancer")) return { flowKey: parts[0], kind: parts[1] };
  if (parts.length === 3 && parts[1] === "step") return { flowKey: parts[0], kind: "step", stepKey: parts[2] };
  return null;
}

export function flowHeight(flow: Flow): number {
  const rows = Math.max(1, flow.kind === "race" || flow.kind === "balancer" ? flow.race.length : 1) + (flow.fallback && flow.kind === "race" ? 1 : 0);
  const direct = NODE_H + (flow.kind === "direct" && flow.fallback ? (flow.timeout?.placement === "gate" ? RACE_STEP_H : FALLBACK_DROP) : 0) + (flow.group && !flow.group.collapsed ? flow.group.members.length * GROUP_MEMBER_H : 0);
  const extra = flow.loose.length + (flow.timeout?.placement === "loose" ? 1 : 0);
  const loose = extra ? rows * RACE_STEP_H + extra * 40 + NODE_H : 0;
  return Math.max(rows * RACE_STEP_H, direct, loose) + ROW_GAP;
}

/** User-chosen absolute positions keyed by node id (persisted so saved rules keep their layout). */
export type PositionMap = Record<string, Position>;

/** A block's box on the canvas. */
export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}
/** Width every block of a rule has on the canvas. */
export const BLOCK_W = 320;
/** Air kept around a block placed by RMT (a drop, a new block) so it never touches another one. */
export const BLOCK_GAP = 24;

/** The box a block is assumed to take until React Flow has measured it. */
export function blockBox(spec: Pick<FlowNodeSpec, "type" | "position" | "slot">, flow?: Flow): Box {
  const base = spec.type === "group" && flow?.group && !flow.group.collapsed ? NODE_H + flow.group.members.length * GROUP_MEMBER_H : NODE_H;
  // the first block after the trigger carries the card's Handles (and on a server its Race with… row)
  const card = flow && !flow.standalone && (spec.type === "server" ? spec.slot === "primary" && flow.kind === "direct" : spec.type !== "trigger");
  const h = base + (card ? CARD_EXTRA_H : 0) + (spec.type === "trigger" ? TRIGGER_EXTRA_H : 0);
  return { x: spec.position.x, y: spec.position.y, w: BLOCK_W, h };
}

const touches = (a: Box, b: Box, gap: number) => a.x < b.x + b.w + gap && b.x < a.x + a.w + gap && a.y < b.y + b.h + gap && b.y < a.y + a.h + gap;

/**
 * Where a block of `size` goes when it is wanted at `desired`: right there when that touches none of `taken`, else
 * the nearest spot that does (searched on a 40px grid, ring by ring around `desired`).
 */
export function freeSpot(desired: Position, size: { w: number; h: number }, taken: Box[], step = 40): Position {
  const fits = (p: Position) => !taken.some((box) => touches({ ...p, ...size }, box, BLOCK_GAP));
  if (fits(desired)) return desired;
  let best: Position | null = null;
  const distance = (p: Position) => Math.hypot(p.x - desired.x, p.y - desired.y);
  for (let ring = 1; ring <= 80; ring++) {
    for (let dx = -ring; dx <= ring; dx++) {
      for (let dy = -ring; dy <= ring; dy++) {
        if (Math.max(Math.abs(dx), Math.abs(dy)) !== ring) continue;
        const p = { x: desired.x + dx * step, y: desired.y + dy * step };
        if (fits(p) && (!best || distance(p) < distance(best))) best = p;
      }
    }
    // a ring's corners are farther out than the next ring's sides: one more ring settles the nearest spot
    if (best && distance(best) <= (ring + 1) * step) return best;
  }
  return best ?? { x: desired.x, y: Math.max(desired.y, ...taken.map((b) => b.y + b.h)) + step };
}

interface LayoutOptions {
  /** Top-left corner the automatic placement starts from. */
  origin?: Position;
  /** Ignore positions stored on the flow itself (Auto-Arrange). */
  ignoreExplicit?: boolean;
}

/**
 * Nodes and edges for one flow. Every block sits where the user put it (`positions`, node id -> absolute canvas
 * position, or the `pos` it was dropped at); only blocks that were never placed get a column next to the origin.
 * Wiring never moves a block.
 */
export function layoutFlow(flow: Flow, originY: number, positions: PositionMap = {}, options: LayoutOptions = {}): { nodes: FlowNodeSpec[]; edges: FlowEdgeSpec[] } {
  const nodes: FlowNodeSpec[] = [];
  const edges: FlowEdgeSpec[] = [];
  const ox = options.origin?.x ?? 0;
  const oy = options.origin?.y ?? originY;
  const at = (column: number, dy = 0): Position => ({ x: ox + COLUMN_X[column], y: oy + dy });
  const place = (id: string, fallback: Position, explicit?: Position): Position => positions[id] ?? (options.ignoreExplicit ? undefined : explicit) ?? fallback;
  // Another card of a trigger has no trigger block of its own: its wire comes from its host's.
  const t = nodeId.trigger(hostKeyOf(flow));
  // A standalone flow has no trigger block and therefore no wire coming from one.
  const triggered = !flow.standalone;
  if (triggered && !flow.trigger) nodes.push({ id: t, type: "trigger", position: place(t, at(0), flow.triggerPos), flowKey: flow.key });
  const timeout = flow.kind === "direct" ? (flow.timeout ?? null) : null;
  const tid = nodeId.timeout(flow.key);
  const gid = nodeId.group(flow.key);
  if (flow.kind === "balancer") {
    // trigger ➔ Load Balancer ➔ BACKENDS ➔ server x N
    const b = nodeId.balancer(flow.key);
    nodes.push({ id: b, type: "balancer", position: place(b, at(flow.standalone ? 0 : 1), flow.balancer?.pos), flowKey: flow.key });
    if (triggered) edges.push({ id: `${flow.key}:e:trigger-balancer`, kind: "trigger->balancer", source: t, sourceHandle: "out", target: b, targetHandle: "in", flowKey: flow.key });
    flow.race.forEach((s, i) => {
      const id = nodeId.step(flow.key, s.key);
      nodes.push({ id, type: "server", position: place(id, at(flow.standalone ? 1 : 2, i * RACE_STEP_H), s.pos), flowKey: flow.key, stepKey: s.key, slot: "race" });
      edges.push({ id: `${flow.key}:e:balancer-${s.key}`, kind: "balancer->backend", source: b, sourceHandle: "out", target: id, targetHandle: "in", flowKey: flow.key, stepKey: s.key });
    });
  } else if (flow.kind === "group" && flow.group) {
    // trigger ➔ Group (its servers live inside the block) ➔ If All Busy / Offline ➔ backup
    nodes.push({ id: gid, type: "group", position: place(gid, at(1), flow.group.pos), flowKey: flow.key });
    if (triggered) edges.push({ id: `${flow.key}:e:trigger-group`, kind: "trigger->group", source: t, sourceHandle: "out", target: gid, targetHandle: "in", flowKey: flow.key });
    if (flow.fallback) {
      const id = nodeId.step(flow.key, flow.fallback.key);
      nodes.push({ id, type: "server", position: place(id, at(2, FALLBACK_DROP), flow.fallback.pos), flowKey: flow.key, stepKey: flow.fallback.key, slot: "fallback" });
      edges.push({ id: `${flow.key}:e:group-fallback`, kind: "group->fallback", source: gid, sourceHandle: "unavailable", target: id, targetHandle: "in", flowKey: flow.key, stepKey: flow.fallback.key });
    }
  } else if (flow.kind === "race") {
    const r = nodeId.race(flow.key);
    nodes.push({ id: r, type: "race", position: place(r, at(1), flow.racePos), flowKey: flow.key });
    if (triggered) edges.push({ id: `${flow.key}:e:trigger-race`, kind: "trigger->race", source: t, sourceHandle: "out", target: r, targetHandle: "in", flowKey: flow.key });
    flow.race.forEach((s, i) => {
      const id = nodeId.step(flow.key, s.key);
      nodes.push({ id, type: "server", position: place(id, at(2, i * RACE_STEP_H), s.pos), flowKey: flow.key, stepKey: s.key, slot: "race" });
      edges.push({ id: `${flow.key}:e:race-${s.key}`, kind: "race->target", source: r, sourceHandle: "out", target: id, targetHandle: "in", flowKey: flow.key, stepKey: s.key });
    });
    if (flow.fallback) {
      const id = nodeId.step(flow.key, flow.fallback.key);
      nodes.push({ id, type: "server", position: place(id, at(1, Math.max(1, flow.race.length) * RACE_STEP_H), flow.fallback.pos), flowKey: flow.key, stepKey: flow.fallback.key, slot: "fallback" });
      edges.push({ id: `${flow.key}:e:race-fallback`, kind: "race->fallback", source: r, sourceHandle: "unavailable", target: id, targetHandle: "in", flowKey: flow.key, stepKey: flow.fallback.key });
    }
  } else if (timeout?.placement === "gate") {
    // trigger ➔ Timeout ➔ (Try Primary ➔ server 1 | If No Response ➔ server 2)
    nodes.push({ id: tid, type: "timeout", position: place(tid, at(1), timeout.pos), flowKey: flow.key });
    if (triggered) edges.push({ id: `${flow.key}:e:trigger-timeout`, kind: "trigger->timeout", source: t, sourceHandle: "out", target: tid, targetHandle: "in", flowKey: flow.key });
    if (flow.primary) {
      const id = nodeId.step(flow.key, flow.primary.key);
      nodes.push({ id, type: "server", position: place(id, at(2), flow.primary.pos), flowKey: flow.key, stepKey: flow.primary.key, slot: "primary" });
      edges.push({ id: `${flow.key}:e:timeout-primary`, kind: "timeout->primary", source: tid, sourceHandle: "primary", target: id, targetHandle: "in", flowKey: flow.key, stepKey: flow.primary.key });
    }
    if (flow.fallback) {
      const fid = nodeId.step(flow.key, flow.fallback.key);
      nodes.push({ id: fid, type: "server", position: place(fid, at(2, RACE_STEP_H), flow.fallback.pos), flowKey: flow.key, stepKey: flow.fallback.key, slot: "fallback" });
      edges.push({ id: `${flow.key}:e:timeout-fallback`, kind: "timeout->fallback", source: tid, sourceHandle: "slow", target: fid, targetHandle: "in", flowKey: flow.key, stepKey: flow.fallback.key });
    }
  } else {
    const chain = timeout?.placement === "chain";
    if (flow.primary) {
      const id = nodeId.step(flow.key, flow.primary.key);
      nodes.push({ id, type: "server", position: place(id, at(1), flow.primary.pos), flowKey: flow.key, stepKey: flow.primary.key, slot: "primary" });
      if (triggered) edges.push({ id: `${flow.key}:e:trigger-primary`, kind: "trigger->primary", source: t, sourceHandle: "out", target: id, targetHandle: "in", flowKey: flow.key, stepKey: flow.primary.key });
      if (chain) {
        // server 1 ➔ If Offline / Timeout ➔ Timeout ➔ server 2
        nodes.push({ id: tid, type: "timeout", position: place(tid, at(2, FALLBACK_DROP), timeout.pos), flowKey: flow.key });
        edges.push({ id: `${flow.key}:e:primary-timeout`, kind: "primary->timeout", source: id, sourceHandle: "unavailable", target: tid, targetHandle: "in", flowKey: flow.key });
      }
      if (flow.fallback) {
        const fid = nodeId.step(flow.key, flow.fallback.key);
        nodes.push({ id: fid, type: "server", position: place(fid, at(chain ? 3 : 2, FALLBACK_DROP), flow.fallback.pos), flowKey: flow.key, stepKey: flow.fallback.key, slot: "fallback" });
        if (chain) edges.push({ id: `${flow.key}:e:timeout-fallback`, kind: "timeout->fallback", source: tid, sourceHandle: "slow", target: fid, targetHandle: "in", flowKey: flow.key, stepKey: flow.fallback.key });
        else edges.push({ id: `${flow.key}:e:primary-fallback`, kind: "primary->fallback", source: id, sourceHandle: "unavailable", target: fid, targetHandle: "in", flowKey: flow.key, stepKey: flow.fallback.key });
      }
    } else if (flow.fallback) {
      // fallback kept while the primary was detached: show it where it belongs, unwired
      const fid = nodeId.step(flow.key, flow.fallback.key);
      nodes.push({ id: fid, type: "server", position: place(fid, at(2, FALLBACK_DROP), flow.fallback.pos), flowKey: flow.key, stepKey: flow.fallback.key, slot: "fallback" });
    }
    if (timeout && !(chain && flow.primary)) nodes.push({ id: tid, type: "timeout", position: place(tid, at(flow.standalone ? 0 : 1, flow.standalone ? 0 : RACE_STEP_H), timeout.pos), flowKey: flow.key });
    // a Group block that is not wired yet
    if (flow.group) nodes.push({ id: gid, type: "group", position: place(gid, at(flow.standalone ? 0 : 1, flow.standalone ? 0 : RACE_STEP_H), flow.group.pos), flowKey: flow.key });
  }
  const below = (flow.kind === "race" || flow.kind === "balancer" ? Math.max(1, flow.race.length) : 1) * RACE_STEP_H + (flow.timeout?.placement === "loose" ? 40 : 0);
  flow.loose.forEach((s, i) => {
    const id = nodeId.step(flow.key, s.key);
    nodes.push({ id, type: "server", position: place(id, { x: ox + COLUMN_X[1] + 40, y: oy + below + i * 40 }, s.pos), flowKey: flow.key, stepKey: s.key, slot: "loose" });
  });
  return { nodes, edges };
}

/** Node ids of a flow paired with the position the flow itself stores for them (dropped / pinned blocks). */
function explicitPositions(flow: Flow): Array<[string, Position | undefined]> {
  return [
    [nodeId.trigger(flow.key), flow.triggerPos],
    [nodeId.race(flow.key), flow.racePos],
    [nodeId.timeout(flow.key), flow.timeout?.pos],
    [nodeId.group(flow.key), flow.group?.pos],
    [nodeId.balancer(flow.key), flow.balancer?.pos],
    ...allSteps(flow).map((s): [string, Position | undefined] => [nodeId.step(flow.key, s.key), s.pos]),
  ];
}

/** True when the user placed at least one block of this flow (dragged, dropped, or arranged). */
export function isArranged(flow: Flow, positions: PositionMap = {}): boolean {
  return explicitPositions(flow).some(([id, pos]) => Boolean(positions[id] ?? pos));
}

/**
 * All flows of a view. A flow the user arranged keeps every block exactly where it was put (absolute canvas
 * coordinates: nothing is pushed or snapped). Only flows nobody has placed yet are auto-spaced, stacked one band
 * each below everything else. `autoArrange()` re-tidies a whole view on request.
 */
export interface FlowsLayout {
  nodes: FlowNodeSpec[];
  edges: FlowEdgeSpec[];
  originYByFlow: Record<string, number>;
  /** All Flows (`bands`): how far each flow was moved from its stored positions into its workspace's band. */
  offsetByFlow: Record<string, Position>;
  /** All Flows (`bands`): top-left corner of every workspace band, for its label. */
  bands: Array<{ workspace: string; x: number; y: number }>;
}

/**
 * All flows of a view. With `bands` (the All Flows tab) every workspace gets its own horizontal band, stacked with
 * WORKSPACE_GAP between them: blocks placed independently on two workspace tabs never land on top of each other.
 * Positions stay stored per workspace (a drag in All Flows stores `position - offsetByFlow[flow]`).
 */
export function layoutFlows(input: Flow[], positions: PositionMap = {}, options: { ignoreExplicit?: boolean; bands?: boolean } = {}): FlowsLayout {
  // A card whose trigger is not in this view (another workspace tab) is drawn with a trigger of its own.
  const keys = new Set(input.map((f) => f.key));
  const flows = input.map((f) => (f.trigger && !keys.has(f.trigger) ? { ...f, trigger: undefined } : f));
  if (!options.bands) {
    const laid = layoutBand(flows, positions, options);
    return { ...shareBlocks(flows, laid.nodes, laid.edges), originYByFlow: laid.originYByFlow, offsetByFlow: {}, bands: [] };
  }
  const nodes: FlowNodeSpec[] = [];
  const edges: FlowEdgeSpec[] = [];
  const originYByFlow: Record<string, number> = {};
  const offsetByFlow: Record<string, Position> = {};
  const bands: FlowsLayout["bands"] = [];
  let cursor = 0;
  for (const workspace of listWorkspaces(flows)) {
    const members = flowsInWorkspace(flows, workspace);
    if (!members.length) continue;
    const laid = layoutBand(members, positions, options);
    if (!laid.nodes.length) continue;
    const top = Math.min(...laid.nodes.map((n) => n.position.y));
    const bottom = Math.max(...laid.nodes.map((n) => n.position.y));
    const dy = bands.length ? cursor - top : 0;
    for (const f of members) {
      offsetByFlow[f.key] = { x: 0, y: dy };
      originYByFlow[f.key] = laid.originYByFlow[f.key] + dy;
    }
    nodes.push(...laid.nodes.map((n) => (dy ? { ...n, position: { x: n.position.x, y: n.position.y + dy } } : n)));
    edges.push(...laid.edges);
    bands.push({ workspace, x: Math.min(...laid.nodes.map((n) => n.position.x)), y: top + dy });
    cursor = bottom + dy + NODE_H + WORKSPACE_GAP;
  }
  return { ...shareBlocks(flows, nodes, edges), originYByFlow, offsetByFlow, bands };
}

function layoutBand(flows: Flow[], positions: PositionMap = {}, options: { ignoreExplicit?: boolean } = {}): { nodes: FlowNodeSpec[]; edges: FlowEdgeSpec[]; originYByFlow: Record<string, number> } {
  const nodes: FlowNodeSpec[] = [];
  const edges: FlowEdgeSpec[] = [];
  const originYByFlow: Record<string, number> = {};
  // The cards of one trigger are laid out together: the host's blocks first, every other card stacked below them.
  const flowsByKey = new Map(flows.map((f) => [f.key, f]));
  const groups = new Map<string, Flow[]>();
  for (const f of flows) groups.set(hostKeyOf(f), [...(groups.get(hostKeyOf(f)) ?? []), f]);
  const ordered = [...groups.entries()].map(([host, members]) => [...members.filter((f) => f.key === host), ...members.filter((f) => f.key !== host)]);
  const arranged = options.ignoreExplicit ? [] : ordered.filter((members) => members.some((f) => isArranged(f, positions)));
  const automatic = ordered.filter((members) => !arranged.includes(members));
  const cardHeight = (f: Flow) => flowHeight(f) - ROW_GAP + CARD_GAP;
  let bottom = -Infinity;
  for (const members of arranged) {
    // Blocks of these flows that were never placed (just wired in) appear next to the trigger, or the topmost block.
    const host = members[0];
    const pinned = members.flatMap((f) => explicitPositions(f).map(([id, pos]) => positions[id] ?? pos)).filter((p): p is Position => Boolean(p));
    const trigger = positions[nodeId.trigger(host.key)] ?? host.triggerPos;
    const origin = trigger ?? { x: Math.min(...pinned.map((p) => p.x)) - (host.standalone ? 0 : COLUMN_X[1]), y: Math.min(...pinned.map((p) => p.y)) };
    let dy = 0;
    for (const flow of members) {
      const at = { x: origin.x, y: origin.y + dy };
      const laid = layoutFlow(flow, at.y, positions, { origin: at });
      originYByFlow[flow.key] = at.y;
      // A block of an arranged flow that was never placed (a Race block just put in front of a server, a block just
      // wired in) never lands on a placed one: it takes the nearest free spot.
      const placed = new Set(explicitPositions(flow).filter(([id, pos]) => positions[id] ?? pos).map(([id]) => id));
      const fixed = [...nodes, ...laid.nodes.filter((n) => placed.has(n.id))].map((n) => blockBox(n, flowsByKey.get(n.flowKey)));
      for (const node of laid.nodes) {
        if (placed.has(node.id)) continue;
        const box = blockBox(node, flow);
        node.position = freeSpot(node.position, box, fixed);
        fixed.push(blockBox(node, flow));
      }
      nodes.push(...laid.nodes);
      edges.push(...laid.edges);
      bottom = Math.max(bottom, ...laid.nodes.map((n) => n.position.y + NODE_H));
      dy += cardHeight(flow);
    }
  }
  let y = Number.isFinite(bottom) ? bottom + ROW_GAP : 0;
  for (const members of automatic) {
    let lowest = y;
    let dy = 0;
    for (const flow of members) {
      const laid = layoutFlow(flow, y + dy, options.ignoreExplicit ? {} : positions, { ignoreExplicit: options.ignoreExplicit });
      originYByFlow[flow.key] = y + dy;
      nodes.push(...laid.nodes);
      edges.push(...laid.edges);
      lowest = Math.max(lowest, y + dy + flowHeight(flow), Math.max(...laid.nodes.map((n) => n.position.y)) + NODE_H + ROW_GAP);
      dy += cardHeight(flow);
    }
    y = lowest;
  }
  return { nodes, edges, originYByFlow };
}

/**
 * Shared blocks: a step linked to a block of another rule has no node of its own; its wires end (and start) at the
 * host block instead. A link whose host is not on the canvas (deleted, or another workspace) is drawn on its own.
 */
function shareBlocks(flows: Flow[], nodes: FlowNodeSpec[], edges: FlowEdgeSpec[]): { nodes: FlowNodeSpec[]; edges: FlowEdgeSpec[] } {
  const byFlow = new Map(flows.map((f) => [f.key, f]));
  const ids = new Set(nodes.map((n) => n.id));
  const linkOf = (node: FlowNodeSpec): string | undefined => {
    const flow = byFlow.get(node.flowKey);
    return node.type === "server" && node.stepKey && flow ? findStep(flow, node.stepKey)?.step.link : undefined;
  };
  const hosts = new Map(nodes.map((n) => [n.id, n]));
  const alias: Record<string, string> = {};
  for (const node of nodes) {
    const link = linkOf(node);
    const host = link ? hosts.get(link) : undefined;
    // only a plain block of another rule can host (a host that is itself drawn elsewhere would chain)
    const hostLink = host && linkOf(host);
    if (host && host.type === "server" && host.flowKey !== node.flowKey && !(hostLink && ids.has(hostLink))) alias[node.id] = host.id;
  }
  if (!Object.keys(alias).length) return { nodes, edges };
  return {
    nodes: nodes.filter((n) => !alias[n.id]),
    edges: edges.map((e) => (alias[e.source] || alias[e.target] ? { ...e, source: alias[e.source] ?? e.source, target: alias[e.target] ?? e.target } : e)),
  };
}

/** "Auto-Arrange": a tidy, non-overlapping layout of these flows, as positions to store for every block. */
export function autoArrange(flows: Flow[]): PositionMap {
  const out: PositionMap = {};
  for (const node of layoutFlows(flows, {}, { ignoreExplicit: true }).nodes) out[node.id] = node.position;
  return out;
}

/**
 * A draft saved under a new key (route-N, with server-side step keys) keeps the layout the user built: every
 * block's stored position moves to the node id it has in the saved flow.
 */
export function migratePositions(positions: PositionMap, from: Flow, to: Flow): PositionMap {
  const out: PositionMap = { ...positions };
  const move = (fromId: string, toId: string, explicit?: Position) => {
    const pos = positions[fromId] ?? explicit;
    if (fromId !== toId) delete out[fromId];
    if (pos) out[toId] = pos;
  };
  move(nodeId.trigger(from.key), nodeId.trigger(to.key), from.triggerPos);
  if (from.kind === "race" && to.kind === "race") move(nodeId.race(from.key), nodeId.race(to.key), from.racePos);
  if (from.timeout && to.timeout) move(nodeId.timeout(from.key), nodeId.timeout(to.key), from.timeout.pos);
  if (from.kind === "balancer" && to.kind === "balancer") move(nodeId.balancer(from.key), nodeId.balancer(to.key), from.balancer?.pos);
  if (from.group && to.group) move(nodeId.group(from.key), nodeId.group(to.key), from.group.pos);
  else if (from.timeout && to.primary?.timeoutSeconds) delete out[nodeId.timeout(from.key)];
  for (const [a, b] of stepPairs(from, to)) move(nodeId.step(from.key, a.key), nodeId.step(to.key, b.key), a.pos);
  return out;
}

const POSITIONS_KEY = "rmt-flow-positions";
const TIMEOUT_STYLES_KEY = "rmt-flow-timeout-styles";

/** Node positions of saved rules survive reloads (browser localStorage; purely cosmetic). */
export function loadPositions(): PositionMap {
  try {
    const raw = window.localStorage.getItem(POSITIONS_KEY);
    const parsed = raw ? (JSON.parse(raw) as PositionMap) : {};
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export function savePositions(positions: PositionMap): void {
  try {
    window.localStorage.setItem(POSITIONS_KEY, JSON.stringify(positions));
  } catch {
    /* ignore */
  }
}

/** How each saved rule's timeout was drawn (route id -> style), so it comes back as built. Cosmetic only. */
export function loadTimeoutStyles(): Record<string, TimeoutStyle> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(TIMEOUT_STYLES_KEY) ?? "{}");
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, TimeoutStyle>) : {};
  } catch {
    return {};
  }
}

export function rememberTimeoutStyle(routeId: number, style: TimeoutStyle | null): void {
  try {
    const styles = loadTimeoutStyles();
    if (style) styles[routeId] = style;
    else delete styles[routeId];
    window.localStorage.setItem(TIMEOUT_STYLES_KEY, JSON.stringify(styles));
  } catch {
    /* ignore */
  }
}

export function isDirty(flow: Flow, original: Flow | undefined, backendsById: Map<number, Backend>): boolean {
  if (!original) return true;
  const a = compileFlow(flow, backendsById);
  const b = compileFlow(original, backendsById);
  // compiled, a stored type its servers do not serve is left out on both sides: taking it off the list (Remove) is
  // still a change to save
  const scope = (f: Flow) => (f.appliesTo == null ? null : canonicalCapabilities(f.appliesTo).join());
  if (a.input && b.input) return JSON.stringify(a.input) !== JSON.stringify(b.input) || scope(flow) !== scope(original);
  return JSON.stringify({ ...flow, key: "", loose: flow.loose.map((s) => ({ ...s, key: "" })) }) !== JSON.stringify({ ...original, key: "", loose: original.loose.map((s) => ({ ...s, key: "" })) });
}

// ------------------------------------------------------------------ live test request (flow simulator)
/** The card of a trigger a request of `capability` follows: the one that names it, else the one for every other
 * request type (as the engine picks a rule of a name). */
export function cardFor(cards: Flow[], capability: Capability | null): Flow | null {
  const named = capability ? cards.find((f) => f.appliesTo?.includes(capability)) : undefined;
  return named ?? cards.find((f) => f.appliesTo == null) ?? (capability ? null : (cards[0] ?? null));
}

/** The rule a request for `model` follows: its own enabled rule (for that request type), else the catch-all, else
 * none (auto-routing). */
export function matchFlow(flows: Flow[], model: string, capability: Capability | null = null): Flow | null {
  const name = model.trim();
  const usable = flows.filter((f) => f.enabled && f.routeId !== null);
  return cardFor(usable.filter((f) => f.model.trim() === name), capability) ?? cardFor(usable.filter((f) => f.model.trim() === CATCH_ALL), capability);
}

/** Model a Test Request block asks for: the connected trigger's model, or the typed one for an Any Model (*) / unwired block. */
export function testModelFor(connected: Flow | null, typed: string): { model: string; locked: boolean } {
  const own = connected?.model.trim() ?? "";
  return own && own !== CATCH_ALL ? { model: own, locked: true } : { model: typed.trim(), locked: false };
}

export interface TestPlan {
  model: string;
  /** The flow whose blocks light up while the request runs. */
  flow: Flow | null;
  /** The connected flow as a rule payload: the engine follows it even when it is an unsaved draft. */
  route: RouteInput | null;
  /** Why the test cannot be sent yet. */
  error: string | null;
}

/**
 * What "Run Test" sends. Wired to an Incoming Model Request block: that flow exactly as it is on the canvas (saved
 * or still a draft) with the trigger's model. Not wired: a plain request that follows the saved rules.
 */
export function planTestRun(wired: Flow | null, typed: string, flows: Flow[], backendsById: Map<number, Backend>, capability: Capability | null = null): TestPlan {
  const { model } = testModelFor(wired, typed);
  if (!wired) return { model, flow: model ? matchFlow(flows, model, capability) : null, route: null, error: model ? null : "Pick or type the model to request first." };
  // A trigger with several cards: the request goes through the card for its request type.
  const cards = cardsOf(flows, wired);
  const connected = cards.length > 1 ? (cardFor(cards, capability) ?? wired) : wired;
  if (cards.length > 1 && !cardFor(cards, capability) && capability) {
    return { model, flow: wired, route: null, error: `No card of this trigger handles ${CAPABILITY_META[capability].label} requests.` };
  }
  const plan = { model, flow: connected, route: null };
  if (!connected.model.trim()) return { ...plan, error: "Give the connected Incoming Model Request block a model first." };
  if (!model) return { ...plan, error: "The connected block accepts Any Model (*): pick the model to test with." };
  const compiled = compileFlow(connected, backendsById);
  if (!compiled.input) return { ...plan, error: `The connected flow is not complete yet: ${compiled.problems[0] ?? "wire Route to ➔ into a Route to Server block."}` };
  return { ...plan, route: compiled.input, error: null };
}

/** How a block / wire is lit while a test request runs through a flow. */
/** "done": the request is over; its path stays lit, without any animation. */
export type SimTone = "request" | "response" | "fallback" | "failed" | "done";

export interface SimEvent {
  type: string;
  backend_id?: number | null;
  routing_mode?: unknown;
  status_code?: unknown;
  [key: string]: unknown;
}

export interface FlowSimulation {
  flowKey: string;
  nodes: Record<string, SimTone>;
  edges: Record<string, SimTone>;
  /** False once the request completed, failed or its stream ended: every glow and moving dot stops at once. */
  live: boolean;
}

/** The finished state of a simulation: lit paths stay lit (failures red), but nothing moves or pulses any more. */
export function settleSimulation(sim: FlowSimulation): FlowSimulation {
  const settle = (tones: Record<string, SimTone>) => Object.fromEntries(Object.entries(tones).map(([k, t]) => [k, t === "failed" ? "failed" : "done"])) as Record<string, SimTone>;
  return { ...sim, nodes: settle(sim.nodes), edges: settle(sim.edges), live: false };
}

/**
 * Replay the engine events of a test request onto a flow's canvas graph: the trigger lights up, every
 * ROUTE_DECISION lights the wire into the server block being asked, a FALLBACK marks the block that failed and
 * lights the "If Offline / Fails" wire, STREAM_STARTED turns the answering path green and a failure turns it red.
 */
export function simulateFlow(flow: Flow, events: SimEvent[]): FlowSimulation {
  const graph = layoutFlow(flow, 0);
  let sim: FlowSimulation = { flowKey: flow.key, nodes: {}, edges: {}, live: true };
  const trigger = nodeId.trigger(hostKeyOf(flow)); // another card of a trigger lights its host's trigger block
  const stepNode = (step: FlowStep | null | undefined) => (step ? nodeId.step(flow.key, step.key) : null);
  const edgeInto = (node: string) => graph.edges.filter((e) => e.target === node);
  let current: string | null = null;
  const light = (node: string | null, tone: SimTone) => {
    if (!node) return;
    sim.nodes[node] = tone;
    for (const edge of edgeInto(node)) {
      sim.edges[edge.id] = tone;
      // the race / timeout / load balancer block sits between the trigger (or the primary) and the servers behind it
      if (edge.source === nodeId.race(flow.key) || edge.source === nodeId.timeout(flow.key) || edge.source === nodeId.balancer(flow.key)) {
        sim.nodes[edge.source] = sim.nodes[edge.source] === "response" ? "response" : tone === "failed" ? "request" : tone;
        for (const upstream of edgeInto(edge.source)) sim.edges[upstream.id] = sim.nodes[edge.source];
      }
    }
  };
  const targetOf = (event: SimEvent): string | null => {
    const bid = event.backend_id;
    if (bid == null) return null;
    // a group's servers live inside the Group block: the block itself lights up (the backup has its own block)
    if (flow.kind === "group" && flow.group?.members.some((m) => m.backend_id === bid) && event.routing_mode !== "fallback") return nodeId.group(flow.key);
    const fallbackFirst = event.type === "FALLBACK" || event.routing_mode === "fallback";
    const candidates = fallbackFirst ? [flow.fallback, flow.primary, ...flow.race] : [flow.primary, ...flow.race, flow.fallback];
    return stepNode(candidates.find((s) => s?.backend_id === bid));
  };
  for (const event of events) {
    switch (event.type) {
      case "REQUEST_STARTED":
        sim.nodes[trigger] = "request";
        break;
      case "ROUTE_DECISION": {
        const node = targetOf(event);
        if (!node) break;
        sim.nodes[trigger] = sim.nodes[trigger] ?? "request";
        light(node, node === stepNode(flow.fallback) ? "fallback" : "request");
        current = node;
        break;
      }
      case "FALLBACK": {
        // whatever was being asked before did not answer
        for (const [asked, tone] of Object.entries(sim.nodes)) if (tone === "request" && asked !== trigger && asked !== nodeId.race(flow.key) && asked !== nodeId.timeout(flow.key) && asked !== nodeId.balancer(flow.key)) light(asked, "failed");
        const node = targetOf(event);
        light(node, "fallback");
        current = node ?? current;
        break;
      }
      case "TIMEOUT":
        sim.nodes[nodeId.timeout(flow.key)] = "fallback";
        light(targetOf(event), "failed");
        break;
      case "RACE_CANCELLED":
        for (const bid of (event.backend_ids as number[] | undefined) ?? []) light(stepNode(flow.race.find((s) => s.backend_id === bid)), "failed");
        break;
      case "STREAM_STARTED": {
        const node: string | null = targetOf(event) ?? current;
        light(node, "response");
        sim.nodes[trigger] = "response";
        current = node;
        break;
      }
      case "REQUEST_COMPLETED":
        if (typeof event.status_code === "number" && event.status_code >= 400) {
          for (const lit of Object.keys(sim.nodes)) if (sim.nodes[lit] !== "failed") light(lit, "failed");
          sim.nodes[trigger] = "failed";
        } else {
          const node: string | null = targetOf(event) ?? current;
          light(node, "response");
          sim.nodes[trigger] = "response";
        }
        sim = settleSimulation(sim);
        break;
      case "STREAM_FINISHED":
        sim = settleSimulation(sim);
        break;
      case "REQUEST_FAILED":
        for (const lit of Object.keys(sim.nodes)) if (sim.nodes[lit] !== "failed") light(lit, "failed");
        sim.nodes[trigger] = "failed";
        sim = settleSimulation(sim);
        break;
      default:
        break;
    }
  }
  // events arriving after the end (e.g. REQUEST_COMPLETED after STREAM_FINISHED) never restart an animation
  return sim.live ? sim : settleSimulation(sim);
}
