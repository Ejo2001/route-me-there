/* Pure reducer for real-time topology state. Kept framework-free so it can be unit tested. */
import type { Backend, BackendStatus, ProviderType, Stats } from "./api";

export type EdgeKind = "idle" | "stream" | "race" | "winner" | "cancelled" | "fallback" | "wol";

export interface EdgeState {
  kind: EdgeKind;
  until: number; // epoch ms when the animation should decay (Infinity while a stream is in flight; removed the moment it ends)
  label?: string;
  apiKeyId?: number | null;
  userId?: number | null;
}

export interface BackendLive {
  id: number;
  name: string;
  provider_type: ProviderType;
  status: BackendStatus;
  latency_ms: number | null;
  wol_enabled: boolean;
  mac_address: string | null;
  /** The server's picture (`/api/avatars/…`); only HTTP lists and SNAPSHOT carry it. */
  avatar_url?: string | null;
}

export interface LiveEvent {
  type: string;
  ts: number;
  [key: string]: unknown;
}

/** "request": sent, waiting for the first token (➔). "response": the server is streaming tokens back (⬅). */
export type RequestPhase = "request" | "response";

/** One request in flight, from REQUEST_STARTED (or STREAM_STARTED) until it completes, fails or its stream ends. */
export interface InFlightStream {
  requestId: string;
  /** The server answering (response phase) or the one asked last (request phase); null until routed. */
  backendId: number | null;
  /** Every server currently being asked: one normally, several while a race is undecided. */
  backendIds: number[];
  /** Every server this request touched (asked, raced, fallen back to): all their wires go dark when it ends. */
  touched?: number[];
  /** The model name the client requested. */
  model: string;
  /** The model actually running on the server (differs from `model` when a rule remaps the name). */
  upstreamModel: string;
  phase: RequestPhase;
  routingMode: string;
  apiKeyId: number | null;
  apiKeyName: string | null;
  userId: number | null;
  username: string | null;
  /** No API key and no owning user: drawn from (and counted on) the permanent "Anonymous clients" card. */
  anonymous?: boolean;
  startedAt: number; // epoch ms
  /** Last event seen for this request (epoch ms): an entry silent for too long is a ghost and gets pruned. */
  lastActivity: number;
  /**
   * Held at the gateway (REQUEST_QUEUED): the server it waits for is at its concurrency limit. Cleared by the
   * ROUTE_DECISION that follows once a slot frees; until then the request has no server and stays "Queued".
   */
  queuedAt?: number | null;
  /** Legs sent with a target's Advanced Settings, by server (each racer reports its own ROUTE_DECISION). */
  tuned?: Record<number, TunedLeg>;
  /** The endpoint it was sent to (chat, audio.speech, images.generations, ...): media legs carry an icon. */
  endpoint?: string;
  /** The emulation it came through ("ollama", "wyoming"); absent for /v1. */
  source?: string;
}

/** What a target's Advanced Settings applied to one leg: parameter names and how many custom headers (never names). */
export interface TunedLeg {
  params: string[];
  headers: number;
}

/** The Advanced Settings a ROUTE_DECISION reports (`applied_params`, `applied_headers`), or null without any. */
export function tunedLegOf(event: LiveEvent): TunedLeg | null {
  const params = Array.isArray(event.applied_params) ? event.applied_params.filter((p): p is string => typeof p === "string") : [];
  const headers = typeof event.applied_headers === "number" && event.applied_headers > 0 ? event.applied_headers : 0;
  return params.length || headers ? { params, headers } : null;
}

/** "temperature, thinking · 2 custom headers": what was tuned on a leg, for tooltips. */
export function tunedSummary(leg: TunedLeg): string {
  const headers = leg.headers ? `${leg.headers} custom header${leg.headers === 1 ? "" : "s"}` : "";
  return [leg.params.join(", "), headers].filter(Boolean).join(" · ");
}

/** CPU and memory of the machine the gateway runs on (HARDWARE frames, SNAPSHOT `hardware`). */
export interface HardwareSample {
  cpuPercent: number;
  cpuCount: number;
  memoryPercent: number;
  memoryUsedBytes: number;
  memoryTotalBytes: number;
}

export interface ClientSeen {
  id: number;
  name: string;
  count: number;
  lastSeen: number;
  userId?: number | null;
}

export interface RealtimeState {
  connected: boolean;
  now: number;
  backends: Record<number, BackendLive>;
  edges: Record<string, EdgeState>; // key: `router->${backendId}`, `client->router`, `key:${id}->router`, `user:${id}->key:${id}`
  activeStreams: number;
  /** Open streams according to the gateway itself (HEARTBEAT / SNAPSHOT / stats); null until reported. */
  serverActive: number | null;
  inFlight: Record<string, InFlightStream>;
  requestsWindow: number[]; // epoch ms of recent REQUEST_COMPLETED events (sliding 60s)
  ttftSamples: number[]; // most recent TTFT samples (ms)
  totalRequests: number; // all-time (seeded from /api/admin/stats) + live increments
  totalTokens: number; // always totalPromptTokens + totalCompletionTokens on the server side
  totalPromptTokens: number;
  totalCompletionTokens: number;
  requestsByBackend: Record<number, number>;
  keysSeen: Record<number, ClientSeen>;
  usersSeen: Record<number, ClientSeen>;
  anonymousRequests: number;
  raceWins: number;
  fallbacks: number;
  wolTriggers: number;
  errors: number;
  lastRoutingMode: string | null;
  recent: LiveEvent[];
  /** Latest reading of the gateway host; null until the socket sent one (and again once it drops). */
  hardware: HardwareSample | null;
}

export const initialRealtimeState: RealtimeState = {
  connected: false,
  now: 0,
  backends: {},
  edges: {},
  activeStreams: 0,
  serverActive: null,
  inFlight: {},
  requestsWindow: [],
  ttftSamples: [],
  totalRequests: 0,
  totalTokens: 0,
  totalPromptTokens: 0,
  totalCompletionTokens: 0,
  requestsByBackend: {},
  keysSeen: {},
  usersSeen: {},
  anonymousRequests: 0,
  raceWins: 0,
  fallbacks: 0,
  wolTriggers: 0,
  errors: 0,
  lastRoutingMode: null,
  recent: [],
  hardware: null,
};

export type RealtimeAction =
  | { type: "connected" }
  | { type: "disconnected" }
  | { type: "event"; event: LiveEvent; now?: number }
  | { type: "backends"; backends: BackendLive[] }
  | { type: "seed"; stats: Stats }
  | { type: "tick"; now: number };

/**
 * A server from an HTTP list as the topology shows it: `/api/admin/backends` sends `last_latency_ms`, the kiosk's
 * `/api/kiosk/topology` sends `latency_ms` and never a MAC address.
 */
export function backendLive(b: Pick<Backend, "id" | "name" | "provider_type" | "status" | "wol_enabled"> & { last_latency_ms?: number | null; latency_ms?: number | null; mac_address?: string | null; avatar_url?: string | null }): BackendLive {
  return { id: b.id, name: b.name, provider_type: b.provider_type, status: b.status, latency_ms: b.last_latency_ms ?? b.latency_ms ?? null, wol_enabled: b.wol_enabled, mac_address: b.mac_address ?? null, avatar_url: b.avatar_url ?? null };
}

export const edgeKey = (backendId: number | null | undefined): string => (backendId == null ? "client->router" : `router->${backendId}`);
export const keyEdgeKey = (apiKeyId: number | null | undefined): string => (apiKeyId == null ? "client->router" : `key:${apiKeyId}->router`);
export const userEdgeKey = (userId: number, apiKeyId: number | null | undefined): string => `user:${userId}->${apiKeyId == null ? "router" : `key:${apiKeyId}`}`;

const EDGE_TTL: Record<EdgeKind, number> = {
  idle: 0,
  stream: 1800,
  race: 6000,
  winner: 2500,
  cancelled: 1600,
  fallback: 3000,
  wol: 4000,
};
function setEdge(edges: Record<string, EdgeState>, key: string, kind: EdgeKind, now: number, extra: Partial<EdgeState> = {}, until?: number): Record<string, EdgeState> {
  return { ...edges, [key]: { kind, until: until ?? now + EDGE_TTL[kind], ...extra } };
}

function pruneEdges(edges: Record<string, EdgeState>, now: number): Record<string, EdgeState> {
  let changed = false;
  const next: Record<string, EdgeState> = {};
  for (const [key, value] of Object.entries(edges)) {
    if (value.until > now) next[key] = value;
    else changed = true;
  }
  return changed ? next : edges;
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const id = (v: unknown): number | null => (typeof v === "number" ? v : null);
const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

function streamKind(routingMode: unknown): EdgeKind {
  return routingMode === "fallback" ? "fallback" : routingMode === "race" ? "winner" : "stream";
}

export function realtimeReducer(state: RealtimeState, action: RealtimeAction): RealtimeState {
  switch (action.type) {
    case "connected":
      return { ...state, connected: true };
    case "disconnected": {
      // Completions that happen while the socket is down are never seen: drop in-flight requests instead of
      // leaving arms on the graph forever.
      const edges = Object.fromEntries(Object.entries(state.edges).filter(([, e]) => e.until !== Infinity));
      return { ...state, connected: false, inFlight: {}, edges, hardware: null };
    }
    case "backends": {
      // Servers from an HTTP list (dashboard poll, kiosk snapshot) paint before the socket's SNAPSHOT arrives, so
      // the graph never waits for a reconnect. What the socket already reported is fresher and wins; a SNAPSHOT still
      // replaces the whole map.
      // The socket never reports a new avatar after its SNAPSHOT, so the list's avatar_url is the fresher one.
      const listed: Record<number, BackendLive> = {};
      for (const b of action.backends) listed[b.id] = b;
      const backends = { ...listed, ...state.backends };
      let changed = Object.keys(backends).length !== Object.keys(state.backends).length;
      for (const b of action.backends) {
        const current = backends[b.id];
        if ((current.avatar_url ?? null) !== (b.avatar_url ?? null)) {
          backends[b.id] = { ...current, avatar_url: b.avatar_url ?? null };
          changed = true;
        }
      }
      return changed ? { ...state, backends } : state;
    }
    case "seed": {
      // Server-side all-time counters win over whatever the session counted so far (never go backwards).
      const byBackend: Record<number, number> = { ...state.requestsByBackend };
      for (const [k, v] of Object.entries(action.stats.requests_by_backend ?? {})) byBackend[Number(k)] = Math.max(byBackend[Number(k)] ?? 0, v);
      const synced = typeof action.stats.active_connections === "number" ? syncOpenStreams(state, action.stats.active_connections, state.now || Date.now()) : state;
      return {
        ...synced,
        totalRequests: Math.max(state.totalRequests, action.stats.requests_total ?? 0),
        totalTokens: Math.max(state.totalTokens, action.stats.tokens_total ?? 0),
        totalPromptTokens: Math.max(state.totalPromptTokens, action.stats.prompt_tokens_total ?? 0),
        totalCompletionTokens: Math.max(state.totalCompletionTokens, action.stats.completion_tokens_total ?? 0),
        requestsByBackend: byBackend,
        anonymousRequests: Math.max(state.anonymousRequests, action.stats.requests_anonymous ?? 0),
      };
    }
    case "tick": {
      const edges = pruneEdges(state.edges, action.now);
      const cutoff = action.now - 60_000;
      const requestsWindow = state.requestsWindow.filter((t) => t > cutoff);
      const hasInFlight = Object.keys(state.inFlight).length > 0;
      if (edges === state.edges && requestsWindow.length === state.requestsWindow.length && !hasInFlight && state.now !== 0) {
        // Idle: no timer on screen, so the fast tick only refreshes the clock every IDLE_TICK_MS (no re-render).
        return action.now - state.now < IDLE_TICK_MS ? state : { ...state, now: action.now };
      }
      const pruned = hasInFlight ? pruneGhosts({ ...state, edges }, action.now) : { ...state, edges };
      return { ...pruned, requestsWindow, now: action.now };
    }
    case "event":
      return applyEvent(state, action.event, action.now ?? Date.now());
    default:
      return state;
  }
}

/** Elapsed timers on the topology refresh this often (ms). */
export const TICK_MS = 100;
/** With nothing in flight the clock only needs to move this often. */
const IDLE_TICK_MS = 1_000;
/** From here on, elapsed timers drop their hundredths ("12.4s") so the digits stop flickering. */
export const COARSE_ELAPSED_MS = 10_000;

/**
 * Elapsed time of a request: "2.35s" below 10 s, "12.4s" from 10 s on (no jitter at the 0.1 s tick), "1m 5s"
 * from a minute on.
 */
export function formatElapsed(ms: number): string {
  const elapsed = Math.max(0, ms);
  if (elapsed >= 60_000) {
    const seconds = Math.floor(elapsed / 1000);
    return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  }
  // floor, not round: a running timer never shows a value it has not reached yet
  return elapsed >= COARSE_ELAPSED_MS ? `${(Math.floor(elapsed / 100) / 10).toFixed(1)}s` : `${(Math.floor(elapsed / 10) / 100).toFixed(2)}s`;
}

const SILENT_EVENTS = new Set(["HEARTBEAT", "SNAPSHOT", "BACKEND_LATENCY", "HARDWARE", "EMULATIONS_CHANGED"]);

/** A hardware reading from the gateway (snake_case on the wire), or null when it is missing or malformed. */
export function hardwareOf(value: unknown): HardwareSample | null {
  if (!value || typeof value !== "object") return null;
  const v = value as Record<string, unknown>;
  const cpuPercent = num(v.cpu_percent);
  const memoryPercent = num(v.memory_percent);
  if (cpuPercent === null || memoryPercent === null) return null;
  return { cpuPercent, cpuCount: num(v.cpu_count) ?? 0, memoryPercent, memoryUsedBytes: num(v.memory_used_bytes) ?? 0, memoryTotalBytes: num(v.memory_total_bytes) ?? 0 };
}

/** Requests held at the gateway until a server at its concurrency limit has a free slot. */
export function heldAtGateway(requests: InFlightStream[]): InFlightStream[] {
  return requests.filter((s) => s.phase === "request" && s.queuedAt != null);
}

/** A request still waiting for its first token with no event for this long missed its completion: dropped. */
export const GHOST_MS = 90_000;
/** A stream reported by no event for this long is dropped whatever the gateway's counters say. */
export const STALE_STREAM_MS = 10 * 60_000;
/** Events and the gateway's stream counter race each other: a stream this young is never retired by a count. */
const STREAM_GRACE_MS = 5_000;

/** Drop in-flight entries and release their arms (requests whose end was never seen, e.g. a lost event). */
function dropInFlight(state: RealtimeState, ids: Iterable<string>, now: number): RealtimeState {
  let inFlight = state.inFlight;
  let edges = state.edges;
  for (const requestId of ids) {
    const ghost = inFlight[requestId];
    if (!ghost) continue;
    const rest = { ...inFlight };
    delete rest[requestId];
    edges = releasePath({ ...state, inFlight }, edges, ghost, { type: "GHOST", ts: now });
    inFlight = rest;
  }
  return inFlight === state.inFlight ? state : { ...state, inFlight, edges };
}

/** Age rule (every tick): requests silent for GHOST_MS before their first token, streams after STALE_STREAM_MS. */
export function pruneGhosts(state: RealtimeState, now: number): RealtimeState {
  const stale = Object.values(state.inFlight).filter((s) => now - (s.lastActivity ?? s.startedAt) > (s.phase === "request" ? GHOST_MS : STALE_STREAM_MS));
  return stale.length ? dropInFlight(state, stale.map((s) => s.requestId), now) : state;
}

/**
 * Count rule (whenever the gateway reports how many streams are open): the topology never shows more streaming
 * responses than the gateway has open. With 0 open, every streaming entry older than a few seconds is a ghost.
 */
export function syncOpenStreams(state: RealtimeState, open: number, now: number): RealtimeState {
  const streams = Object.values(state.inFlight)
    .filter((s) => s.phase === "response")
    .sort((a, b) => (b.lastActivity ?? b.startedAt) - (a.lastActivity ?? a.startedAt));
  let budget = Math.max(0, open);
  const ghosts: string[] = [];
  for (const s of streams) {
    const young = now - (s.lastActivity ?? s.startedAt) <= STREAM_GRACE_MS;
    if (young || budget > 0) budget -= 1;
    else ghosts.push(s.requestId);
  }
  return { ...dropInFlight(state, ghosts, now), serverActive: open };
}

/**
 * Keep-alive rule (HEARTBEAT / SNAPSHOT `in_flight_ids`): the gateway still has these requests open. A request queued
 * inside a busy server publishes nothing while it waits, so without this it would be pruned as a ghost after
 * GHOST_MS. Unlisted entries are left alone: with Redis fan-out the list only covers this socket's replica.
 */
export function keepAlive(state: RealtimeState, ids: unknown, now: number): RealtimeState {
  if (!Array.isArray(ids)) return state;
  let inFlight = state.inFlight;
  for (const requestId of ids) {
    const entry = typeof requestId === "string" ? inFlight[requestId] : undefined;
    if (!entry || entry.lastActivity === now) continue;
    if (inFlight === state.inFlight) inFlight = { ...inFlight };
    inFlight[entry.requestId] = { ...entry, lastActivity: now };
  }
  return inFlight === state.inFlight ? state : { ...state, inFlight };
}

/** Events worth showing in the activity feed: real changes only, never ONLINE -> ONLINE refreshes. */
export function isNoteworthy(event: LiveEvent): boolean {
  if (SILENT_EVENTS.has(event.type)) return false;
  if (event.type === "BACKEND_STATUS") return event.changed === true && event.status !== event.previous_status;
  // an emulation listener's heartbeat repeats its state; only a change (started, stopped, failed) is news
  if (event.type === "EMULATION_STATUS") return event.changed === true;
  return true;
}

/**
 * True for traffic without an API key and without an owning user. The gateway says so itself (`anonymous`); a
 * request whose identity was only hidden (kiosk privacy strips user and key) is not anonymous and never counted
 * as such. Older events without the flag: no key id and no user id.
 */
export function isAnonymousEvent(event: LiveEvent): boolean {
  if (typeof event.anonymous === "boolean") return event.anonymous;
  return "api_key_id" in event && id(event.api_key_id) === null && id(event.user_id) === null;
}

function noteClient(state: RealtimeState, event: LiveEvent, now: number): Pick<RealtimeState, "keysSeen" | "usersSeen" | "anonymousRequests"> {
  const apiKeyId = id(event.api_key_id);
  const userId = id(event.user_id);
  let keysSeen = state.keysSeen;
  let usersSeen = state.usersSeen;
  let anonymousRequests = state.anonymousRequests;
  if (apiKeyId !== null) {
    const prev = state.keysSeen[apiKeyId];
    keysSeen = { ...state.keysSeen, [apiKeyId]: { id: apiKeyId, name: str(event.api_key) ?? prev?.name ?? `key #${apiKeyId}`, count: (prev?.count ?? 0) + 1, lastSeen: now, userId } };
  } else if (isAnonymousEvent(event)) {
    anonymousRequests += 1; // its own bucket: never taken from, or added to, a named user or key
  }
  if (userId !== null) {
    const prev = state.usersSeen[userId];
    usersSeen = { ...state.usersSeen, [userId]: { id: userId, name: str(event.username) ?? prev?.name ?? `user #${userId}`, count: (prev?.count ?? 0) + 1, lastSeen: now } };
  }
  return { keysSeen, usersSeen, anonymousRequests };
}

/** Light up the whole client path: user -> key -> gateway -> server. */
function lightPath(edges: Record<string, EdgeState>, event: LiveEvent, kind: EdgeKind, now: number, until?: number): Record<string, EdgeState> {
  const apiKeyId = id(event.api_key_id);
  const userId = id(event.user_id);
  const bid = id(event.backend_id);
  const extra = { apiKeyId, userId };
  let next = setEdge(edges, "client->router", kind === "winner" ? "stream" : kind, now, extra, until);
  if (apiKeyId !== null) next = setEdge(next, keyEdgeKey(apiKeyId), kind === "winner" ? "stream" : kind, now, extra, until);
  if (userId !== null) next = setEdge(next, userEdgeKey(userId, apiKeyId), "stream", now, extra, until);
  if (bid !== null) next = setEdge(next, edgeKey(bid), kind, now, extra, until);
  return next;
}

/**
 * The moment a request ends (STREAM_FINISHED, REQUEST_COMPLETED, REQUEST_FAILED) its whole path goes dark: every
 * glow on it (stream, race, winner, cancelled, fallback, wake) stops at once, with no fade-out tail. A wire another
 * in-flight request still uses stays lit.
 */
function releasePath(state: RealtimeState, edges: Record<string, EdgeState>, finished: InFlightStream | undefined, event: LiveEvent): Record<string, EdgeState> {
  const apiKeyId = finished?.apiKeyId ?? id(event.api_key_id);
  const userId = finished?.userId ?? id(event.user_id);
  const bid = finished?.backendId ?? id(event.backend_id);
  const others = Object.values(state.inFlight).filter((s) => s.requestId !== finished?.requestId);
  const release = (key: string, stillUsed: boolean) => {
    if (!edges[key] || stillUsed) return;
    edges = { ...edges };
    delete edges[key];
  };
  const usesBackend = (s: InFlightStream, b: number) => s.backendId === b || s.backendIds.includes(b);
  release("client->router", others.length > 0);
  if (apiKeyId !== null) release(keyEdgeKey(apiKeyId), others.some((s) => s.apiKeyId === apiKeyId));
  if (userId !== null) release(userEdgeKey(userId, apiKeyId), others.some((s) => s.userId === userId && s.apiKeyId === apiKeyId));
  const servers = new Set([...(bid !== null ? [bid] : []), ...(finished?.backendIds ?? []), ...(finished?.touched ?? [])]);
  for (const b of servers) release(edgeKey(b), others.some((s) => usesBackend(s, b)));
  return edges;
}

/** `request` with these servers added to the ones it touched. */
const touch = (request: InFlightStream, ...ids: Array<number | null>): InFlightStream => {
  const add = ids.filter((b): b is number => b !== null && !(request.touched ?? []).includes(b));
  return add.length ? { ...request, touched: [...(request.touched ?? []), ...add] } : request;
};

const streamingCount = (inFlight: Record<string, InFlightStream>): number => Object.values(inFlight).filter((s) => s.phase === "response").length;

/** The in-flight entry for this event's request, created from the event's identity tags when it is new. */
function requestOf(state: RealtimeState, event: LiveEvent, now: number): InFlightStream {
  const requestId = str(event.request_id) ?? `anon-${event.ts}`;
  const model = str(event.requested_model) ?? str(event.model) ?? "";
  return (
    state.inFlight[requestId] ?? {
      requestId,
      backendId: null,
      backendIds: [],
      model,
      upstreamModel: str(event.upstream_model) ?? model,
      phase: "request",
      routingMode: String(event.routing_mode ?? "primary"),
      apiKeyId: id(event.api_key_id),
      apiKeyName: str(event.api_key),
      userId: id(event.user_id),
      username: str(event.username),
      anonymous: isAnonymousEvent(event),
      startedAt: now,
      lastActivity: now,
      ...(str(event.endpoint) ? { endpoint: String(event.endpoint) } : {}),
      ...(str(event.source) ? { source: String(event.source) } : {}),
    }
  );
}

/** In-flight requests with the event's servers marked as touched by its request (unchanged if it is not tracked). */
function touchInFlight(state: RealtimeState, event: LiveEvent, ids: Array<number | null>): Record<string, InFlightStream> {
  const requestId = str(event.request_id);
  const request = requestId ? state.inFlight[requestId] : undefined;
  if (!request) return state.inFlight;
  const touched = touch(request, ...ids);
  return touched === request ? state.inFlight : { ...state.inFlight, [request.requestId]: touched };
}

/** One request the gateway already had in flight when this socket connected (SNAPSHOT `in_flight`). */
interface SnapshotRequest {
  request_id: string;
  /** How long it has been running, by the gateway's clock (so a skewed client clock does not matter). */
  age_ms?: number;
  /** Every event published about it so far, oldest first, starting with REQUEST_STARTED. */
  events: LiveEvent[];
}

/**
 * A topology that connects mid-request missed its REQUEST_STARTED: the SNAPSHOT carries the events of every
 * request still running and they are replayed here, so those requests get their arms and timers at once.
 * Requests already tracked are left alone; the replay never reaches the activity feed.
 */
export function replayInFlight(state: RealtimeState, list: unknown, now: number): RealtimeState {
  if (!Array.isArray(list)) return state;
  let next = state;
  for (const item of list as SnapshotRequest[]) {
    const requestId = str(item?.request_id);
    if (!requestId || !Array.isArray(item.events) || next.inFlight[requestId]) continue;
    for (const event of item.events) if (event && str(event.request_id) === requestId) next = applyEvent(next, event, now);
    const entry = next.inFlight[requestId];
    const age = num(item.age_ms);
    if (entry && age !== null) next = { ...next, inFlight: { ...next.inFlight, [requestId]: { ...entry, startedAt: now - Math.max(0, age) } } };
  }
  return next === state ? state : { ...next, recent: state.recent };
}

function applyEvent(state: RealtimeState, event: LiveEvent, now: number): RealtimeState {
  const recent = isNoteworthy(event) ? [event, ...state.recent].slice(0, 200) : state.recent;
  let next: RealtimeState = { ...state, recent };
  switch (event.type) {
    case "SNAPSHOT": {
      const list = (event.backends as Array<Record<string, unknown>> | undefined) ?? [];
      const backends: Record<number, BackendLive> = {};
      for (const b of list) {
        const bid = id(b.id);
        if (bid === null) continue;
        backends[bid] = {
          id: bid,
          name: String(b.name),
          provider_type: b.provider_type as ProviderType,
          status: b.status as BackendStatus,
          latency_ms: num(b.latency_ms),
          wol_enabled: Boolean(b.wol_enabled),
          mac_address: (b.mac_address as string | null) ?? null,
          avatar_url: typeof b.avatar_url === "string" ? b.avatar_url : null,
        };
      }
      next = replayInFlight(next, event.in_flight, now);
      if ("hardware" in event) next = { ...next, hardware: hardwareOf(event.hardware) };
      next = keepAlive({ ...next, backends, activeStreams: num(event.active_connections) ?? next.activeStreams }, event.in_flight_ids, now);
      if (num(event.active_connections) !== null) next = syncOpenStreams(next, num(event.active_connections)!, now);
      break;
    }
    case "HEARTBEAT":
      next = keepAlive({ ...next, activeStreams: num(event.active_connections) ?? state.activeStreams }, event.in_flight_ids, now);
      if (num(event.active_connections) !== null) next = syncOpenStreams(next, num(event.active_connections)!, now);
      break;
    case "HARDWARE":
      next = { ...next, hardware: hardwareOf(event) ?? state.hardware };
      break;
    case "BACKEND_LATENCY": {
      const bid = id(event.backend_id);
      const existing = bid !== null ? state.backends[bid] : undefined;
      if (bid !== null && existing) {
        next = { ...next, backends: { ...state.backends, [bid]: { ...existing, latency_ms: num(event.latency_ms) ?? existing.latency_ms } } };
      }
      break;
    }
    case "BACKEND_STATUS": {
      const bid = id(event.backend_id);
      if (bid !== null) {
        const existing = state.backends[bid];
        const updated: BackendLive = {
          id: bid,
          name: String(event.backend ?? existing?.name ?? `#${bid}`),
          provider_type: existing?.provider_type ?? "openai_compat",
          status: event.status as BackendStatus,
          latency_ms: num(event.latency_ms) ?? existing?.latency_ms ?? null,
          wol_enabled: existing?.wol_enabled ?? false,
          mac_address: existing?.mac_address ?? null,
          avatar_url: existing?.avatar_url ?? null,
        };
        next = { ...next, backends: { ...state.backends, [bid]: updated } };
        if (event.status === "WAKING" && event.changed) next = { ...next, edges: setEdge(next.edges, edgeKey(bid), "wol", now) };
      }
      break;
    }
    case "REQUEST_STARTED": {
      const apiKeyId = id(event.api_key_id);
      let edges = setEdge(next.edges, "client->router", "stream", now, { apiKeyId, userId: id(event.user_id) });
      if (apiKeyId !== null) edges = setEdge(edges, keyEdgeKey(apiKeyId), "stream", now, { apiKeyId, userId: id(event.user_id) });
      // The request leg starts here (➔); events without a request id cannot be told apart, so they get no arm.
      const inFlight = str(event.request_id) ? { ...state.inFlight, [String(event.request_id)]: requestOf(state, event, now) } : state.inFlight;
      next = { ...next, edges, inFlight, lastRoutingMode: String(event.routing_mode ?? "") || state.lastRoutingMode, ...noteClient(state, event, now) };
      break;
    }
    case "ROUTE_DECISION": {
      // The gateway picked a server and the model it will actually ask for; a race asks several at once.
      const bid = id(event.backend_id);
      if (!str(event.request_id) || bid === null) break;
      const request = requestOf(state, event, now);
      const racing = event.routing_mode === "race";
      const leg = tunedLegOf(event);
      const { [bid]: _previous, ...otherLegs } = request.tuned ?? {};
      const tuned = leg ? { ...otherLegs, [bid]: leg } : otherLegs;
      const updated: InFlightStream = {
        ...touch(request, bid),
        backendId: bid,
        backendIds: racing ? [...new Set([...request.backendIds, bid])] : [bid],
        upstreamModel: str(event.upstream_model) ?? request.upstreamModel,
        routingMode: String(event.routing_mode ?? request.routingMode),
        queuedAt: null,
        tuned: Object.keys(tuned).length ? tuned : undefined,
      };
      next = { ...next, inFlight: { ...state.inFlight, [updated.requestId]: updated } };
      break;
    }
    case "REQUEST_QUEUED": {
      // Held at the gateway: the server is at its concurrency limit. There is no ROUTE_DECISION yet, so the request
      // keeps only its client ➔ gateway arm ("Queued") until a slot frees and it is routed.
      if (!str(event.request_id)) break;
      const request = requestOf(state, event, now);
      // Outside a race nothing is asked meanwhile (e.g. it failed on its primary and now waits for the fallback); a
      // race keeps the candidates that already have it.
      const held = event.routing_mode === "race" ? request : { ...request, backendId: null, backendIds: [] };
      next = { ...next, inFlight: { ...state.inFlight, [request.requestId]: { ...held, queuedAt: id(event.backend_id) } } };
      break;
    }
    case "STREAM_STARTED": {
      // First token: the response leg (⬅) from the answering server.
      const request = requestOf(state, event, now);
      const bid = id(event.backend_id);
      const stream: InFlightStream = {
        ...touch(request, bid),
        backendId: bid,
        backendIds: bid === null ? [] : [bid],
        upstreamModel: str(event.upstream_model) ?? request.upstreamModel,
        phase: "response",
        routingMode: String(event.routing_mode ?? "primary"),
      };
      const inFlight = { ...state.inFlight, [stream.requestId]: stream };
      next = {
        ...next,
        inFlight,
        activeStreams: Math.max(state.activeStreams + 1, streamingCount(inFlight)),
        edges: lightPath(next.edges, event, streamKind(event.routing_mode), now, Infinity),
      };
      break;
    }
    case "STREAM_FINISHED": {
      const requestId = str(event.request_id);
      const finished = requestId ? state.inFlight[requestId] : undefined;
      const inFlight = { ...state.inFlight };
      if (requestId) delete inFlight[requestId];
      next = { ...next, inFlight, activeStreams: Math.max(0, Math.min(state.activeStreams - 1, streamingCount(inFlight))), edges: releasePath(state, next.edges, finished, event) };
      break;
    }
    case "WAKING":
    case "WOL_TRIGGERED": {
      const bid = id(event.backend_id);
      next = { ...next, wolTriggers: event.type === "WOL_TRIGGERED" ? state.wolTriggers + 1 : state.wolTriggers, edges: setEdge(next.edges, edgeKey(bid), "wol", now), inFlight: touchInFlight(state, event, [bid]) };
      break;
    }
    case "FALLBACK": {
      const bid = id(event.backend_id);
      next = { ...next, fallbacks: state.fallbacks + 1, edges: setEdge(next.edges, edgeKey(bid), "fallback", now, { apiKeyId: id(event.api_key_id), userId: id(event.user_id) }), inFlight: touchInFlight(state, event, [bid]) };
      break;
    }
    case "RACE_STARTED": {
      let edges = next.edges;
      const candidates = ((event.candidates as Array<{ backend_id: number }> | undefined) ?? []).map((c) => c.backend_id);
      for (const b of candidates) {
        edges = setEdge(edges, edgeKey(b), "race", now, { apiKeyId: id(event.api_key_id), userId: id(event.user_id) });
      }
      next = { ...next, edges, lastRoutingMode: "RACE_FASTEST", inFlight: touchInFlight(state, event, candidates) };
      break;
    }
    case "RACE_WINNER": {
      const bid = id(event.backend_id);
      next = { ...next, raceWins: state.raceWins + 1, edges: setEdge(next.edges, edgeKey(bid), "winner", now, { apiKeyId: id(event.api_key_id), userId: id(event.user_id), label: `${Math.round(num(event.ttft_ms) ?? 0)} ms` }) };
      break;
    }
    case "RACE_CANCELLED": {
      let edges = next.edges;
      const losers = (event.backend_ids as number[] | undefined) ?? [];
      for (const bid of losers) edges = setEdge(edges, edgeKey(bid), "cancelled", now);
      const requestId = str(event.request_id);
      const request = requestId ? state.inFlight[requestId] : undefined;
      const inFlight = request ? { ...state.inFlight, [request.requestId]: { ...touch(request, ...losers), backendIds: request.backendIds.filter((b) => !losers.includes(b)) } } : state.inFlight;
      next = { ...next, edges, inFlight };
      break;
    }
    case "REQUEST_COMPLETED": {
      const bid = id(event.backend_id);
      const status = num(event.status_code) ?? 200;
      const ttft = num(event.ttft_ms);
      const requestsWindow = [...state.requestsWindow.filter((t) => t > now - 60_000), now];
      const ttftSamples = ttft !== null ? [ttft, ...state.ttftSamples].slice(0, 50) : state.ttftSamples;
      let edges = next.edges;
      let requestId = str(event.request_id);
      let inFlight = state.inFlight;
      if (!requestId && event.streamed) {
        // Older event shape without ids: the completed stream is the oldest one still in flight for this server.
        requestId = Object.values(inFlight).filter((s) => s.backendId === bid).sort((a, b) => a.startedAt - b.startedAt)[0]?.requestId ?? null;
      }
      const tracked = Boolean(requestId && inFlight[requestId]);
      if (requestId && inFlight[requestId]) {
        // A non-streamed request, or a stream that completed without a STREAM_FINISHED (e.g. the socket
        // reconnected): its arms and glow end here, at once.
        const finished = inFlight[requestId];
        inFlight = { ...inFlight };
        delete inFlight[requestId];
        edges = releasePath(state, edges, finished, event);
      }
      // Only a request that never had an arm (no request id) gets a short pulse so it is visible at all.
      if (!event.streamed && !tracked && bid !== null && status < 400) edges = lightPath(edges, event, streamKind(event.routing_mode), now);
      const requestsByBackend = bid !== null ? { ...state.requestsByBackend, [bid]: (state.requestsByBackend[bid] ?? 0) + 1 } : state.requestsByBackend;
      next = {
        ...next,
        edges,
        inFlight,
        requestsWindow,
        ttftSamples,
        totalRequests: state.totalRequests + 1,
        totalTokens: state.totalTokens + (num(event.total_tokens) ?? (num(event.prompt_tokens) ?? 0) + (num(event.completion_tokens) ?? 0)),
        totalPromptTokens: state.totalPromptTokens + (num(event.prompt_tokens) ?? 0),
        totalCompletionTokens: state.totalCompletionTokens + (num(event.completion_tokens) ?? 0),
        requestsByBackend,
        errors: status >= 400 ? state.errors + 1 : state.errors,
        ...noteClient(state, event, now),
      };
      break;
    }
    case "REQUEST_FAILED": {
      const requestId = str(event.request_id);
      let inFlight = state.inFlight;
      let edges = next.edges;
      if (requestId && inFlight[requestId]) {
        const failed = inFlight[requestId];
        inFlight = { ...inFlight };
        delete inFlight[requestId];
        edges = releasePath(state, edges, failed, event);
      }
      next = { ...next, edges, inFlight, errors: state.errors + 1, totalRequests: state.totalRequests + 1 };
      break;
    }
    default:
      break;
  }
  // Any event about a request counts as a sign of life for it.
  const touched = str(event.request_id);
  if (touched && next.inFlight[touched] && next.inFlight[touched].lastActivity !== now) next = { ...next, inFlight: { ...next.inFlight, [touched]: { ...next.inFlight[touched], lastActivity: now } } };
  return next;
}

export function requestsPerMinute(state: RealtimeState, now = Date.now()): number {
  return state.requestsWindow.filter((t) => t > now - 60_000).length;
}

export function averageTtft(state: RealtimeState): number | null {
  if (!state.ttftSamples.length) return null;
  return state.ttftSamples.reduce((a, b) => a + b, 0) / state.ttftSamples.length;
}

/** Every request in flight (request and response phase), oldest first. */
export function inFlightList(state: RealtimeState): InFlightStream[] {
  return Object.values(state.inFlight).sort((a, b) => a.startedAt - b.startedAt || a.requestId.localeCompare(b.requestId));
}

/** Requests whose server is streaming tokens back right now. */
export function streamingList(state: RealtimeState): InFlightStream[] {
  return inFlightList(state).filter((s) => s.phase === "response");
}

/** Streams in flight for a backend, optionally restricted to one user. */
export function streamsFor(state: RealtimeState, backendId: number, userId: number | null = null): InFlightStream[] {
  return streamingList(state).filter((s) => s.backendId === backendId && (userId === null || s.userId === userId));
}

/** True when a rule made the server run a different model than the one the client asked for. */
export function isRemapped(requested: string, upstream: string | null | undefined): upstream is string {
  return Boolean(upstream) && upstream !== requested;
}

/**
 * "bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)" when a rule remapped the name (the server part only when it
 * is known), else just the model.
 */
export function modelLabel(requested: string, upstream: string | null | undefined, server?: string | null): string {
  return isRemapped(requested, upstream) ? `${requested} (requested) ➔ ${upstream}${server ? ` (${server})` : ""}` : requested;
}

/** One hop of one in-flight request between two topology nodes: 1 request = 1 arm per hop. */
export interface RequestArm {
  id: string;
  requestId: string;
  source: string;
  target: string;
  /** Position among the arms sharing this node pair and how many there are (used to fan the curves out). */
  index: number;
  count: number;
  phase: RequestPhase;
  /** True on the gateway ➔ server hop, where the upstream model is what matters. */
  serverSide: boolean;
  /** The server of a gateway ➔ server hop. */
  backendId?: number;
  request: InFlightStream;
}

export interface ArmLayout {
  /** Node id of the client-side column a request enters through, or null when that node is not on the graph. */
  clientNode: (request: InFlightStream) => string | null;
  /** Node id of the user owning the request when users are drawn left of the API keys. */
  userNode?: (request: InFlightStream) => string | null;
  gateway: string;
  backendNode: (backendId: number) => string | null;
}

/**
 * Lay the in-flight requests out as arms: for every request one arm per hop of the chain
 * user ➔ key ➔ gateway ➔ server(s). Requests sharing a node pair get consecutive lane indexes, oldest first,
 * so N concurrent requests between two nodes are N separate curves, never one merged line.
 */
export function requestArms(requests: InFlightStream[], layout: ArmLayout): RequestArm[] {
  const arms: RequestArm[] = [];
  const add = (request: InFlightStream, hop: string, source: string | null, target: string | null, serverSide: boolean, backendId?: number) => {
    if (!source || !target || source === target) return;
    arms.push({ id: `arm:${request.requestId}:${hop}`, requestId: request.requestId, source, target, index: 0, count: 1, phase: request.phase, serverSide, ...(backendId !== undefined ? { backendId } : {}), request });
  };
  for (const request of requests) {
    const client = layout.clientNode(request);
    const user = layout.userNode?.(request) ?? null;
    add(request, "user", user, client, false);
    add(request, "client", client, layout.gateway, false);
    const targets = request.backendIds.length ? request.backendIds : request.backendId !== null ? [request.backendId] : [];
    for (const bid of targets) add(request, `server-${bid}`, layout.gateway, layout.backendNode(bid), true, bid);
  }
  const lanes = new Map<string, RequestArm[]>();
  for (const arm of arms) {
    const key = `${arm.source}->${arm.target}`;
    lanes.set(key, [...(lanes.get(key) ?? []), arm]);
  }
  for (const group of lanes.values()) group.forEach((arm, index) => Object.assign(arm, { index, count: group.length }));
  return arms;
}

/** Curves drawn per hop: beyond this many concurrent requests the outermost tag says "+N more". */
export const MAX_LANES_PER_HOP = 5;

/**
 * The arms that get a curve (and their own cable tag) of their own: the first `max` lanes of every hop. The
 * requests beyond them are not drawn; their number rides on the outermost drawn lane (`overflow`: arm id ➔ N).
 */
export function capLanes(arms: RequestArm[], max = MAX_LANES_PER_HOP): { arms: RequestArm[]; overflow: Map<string, number> } {
  const overflow = new Map<string, number>();
  const visible = arms.filter((arm) => arm.index < max);
  for (const arm of visible) if (arm.count > max && arm.index === max - 1) overflow.set(arm.id, arm.count - max);
  return { arms: visible, overflow };
}

/** Smallest distance (px) between an arm's arc and the straight baseline, and the extra per concurrent request. */
export const ARM_BASE_LIFT = 28;
/**
 * Lanes are this far apart at their apex: flat arcs that stay clear of the tightly packed rows. Cable tags sit at
 * the apex (`TAG_APEX_T`), where lanes are farthest apart.
 */
export const ARM_LANE_STEP = 28;

/**
 * How far (px) the arc of lane `index` bows away from the baseline between two nodes. The request arc bows up by
 * this much and the response arc down, so the two directions never share a side and concurrent requests stack
 * outwards: 28, 56, 84, … Neighbouring arcs of the same direction are therefore always 28px apart at the apex.
 */
export function armLift(index: number, base = ARM_BASE_LIFT, step = ARM_LANE_STEP): number {
  return base + Math.max(0, index) * step;
}

/** Base lift (px) while cable tags are shown: the innermost tag clears the baseline. */
export const ARM_TAG_BASE_LIFT = 46;
/** Lane step (px) while cable tags are shown: a 42px tag outline plus ~22px of air, so stacked tags never touch. */
export const ARM_TAG_LANE_STEP = 64;

/** Kiosk, bare wires: the outermost lane of a hop never lifts further than this (px), however many lanes are drawn. */
export const KIOSK_STACK_BUDGET = 130;
/** Kiosk, bare wires: lanes squeezed into the budget stay at least this far apart (px). */
export const KIOSK_MIN_LANE_STEP = 10;

/**
 * `armLift` for the topology's "Show Cable Labels" switch: wide lanes (46, 110, 174, …) when every lane wears a tag,
 * the tight 28px lanes (28, 56, 84, …) when the wires are drawn bare. `compact` (the kiosk) squeezes the bare `lanes`
 * drawn on one hop into `KIOSK_STACK_BUDGET`, never closer than `KIOSK_MIN_LANE_STEP`. Tagged lanes are never
 * squeezed: their tags cannot overlap, so a busy tagged hop keeps `ARM_TAG_LANE_STEP` and the kiosk zooms out.
 */
export function armLiftFor(index: number, showTags: boolean, lanes = 1, compact = false): number {
  const base = showTags ? ARM_TAG_BASE_LIFT : ARM_BASE_LIFT;
  const nominal = showTags ? ARM_TAG_LANE_STEP : ARM_LANE_STEP;
  if (showTags || !compact || lanes <= 1) return armLift(index, base, nominal);
  return armLift(index, base, Math.min(nominal, Math.max(KIOSK_MIN_LANE_STEP, (KIOSK_STACK_BUDGET - base) / (lanes - 1))));
}
