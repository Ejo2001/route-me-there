import { describe, expect, it } from "vitest";
import { averageTtft, backendLive, edgeKey, heldAtGateway, inFlightList, initialRealtimeState, isNoteworthy, keyEdgeKey, realtimeReducer, requestArms, requestsPerMinute, streamsFor, userEdgeKey, type BackendLive, type LiveEvent, type RealtimeState } from "@/lib/events";

const NOW = 1_700_000_000_000;
const ev = (type: string, payload: Record<string, unknown> = {}): LiveEvent => ({ type, ts: NOW / 1000, ...payload });
const apply = (state: RealtimeState, event: LiveEvent, now = NOW) => realtimeReducer(state, { type: "event", event, now });

describe("realtimeReducer", () => {
  it("populates backends from SNAPSHOT", () => {
    const state = apply(initialRealtimeState, ev("SNAPSHOT", { active_connections: 2, backends: [{ id: 1, name: "a", provider_type: "vllm", status: "ONLINE", latency_ms: 12.5, wol_enabled: true, mac_address: "AA:BB" }] }));
    expect(state.backends[1]).toMatchObject({ name: "a", status: "ONLINE", latency_ms: 12.5, wol_enabled: true });
    expect(state.activeStreams).toBe(2);
  });

  it("lights up race edges, then marks the winner and cancels losers", () => {
    let state = apply(initialRealtimeState, ev("RACE_STARTED", { model: "m", candidates: [{ backend_id: 1 }, { backend_id: 2 }] }));
    expect(state.edges[edgeKey(1)].kind).toBe("race");
    expect(state.edges[edgeKey(2)].kind).toBe("race");
    expect(state.lastRoutingMode).toBe("RACE_FASTEST");
    state = apply(state, ev("RACE_WINNER", { backend_id: 1, ttft_ms: 42.4 }));
    expect(state.edges[edgeKey(1)]).toMatchObject({ kind: "winner", label: "42 ms" });
    expect(state.raceWins).toBe(1);
    state = apply(state, ev("RACE_CANCELLED", { backend_ids: [2] }));
    expect(state.edges[edgeKey(2)].kind).toBe("cancelled");
  });

  it("tracks fallbacks, WoL pulses and WAKING status transitions", () => {
    let state = apply(initialRealtimeState, ev("FALLBACK", { backend_id: 3 }));
    expect(state.edges[edgeKey(3)].kind).toBe("fallback");
    expect(state.fallbacks).toBe(1);
    state = apply(state, ev("WOL_TRIGGERED", { backend_id: 4, backend: "sleepy" }));
    expect(state.edges[edgeKey(4)].kind).toBe("wol");
    expect(state.wolTriggers).toBe(1);
    state = apply(state, ev("BACKEND_STATUS", { backend_id: 4, backend: "sleepy", status: "WAKING", previous_status: "OFFLINE", changed: true }));
    expect(state.backends[4].status).toBe("WAKING");
  });

  it("counts active streams and computes rpm / ttft", () => {
    let state = apply(initialRealtimeState, ev("STREAM_STARTED", { backend_id: 1, routing_mode: "primary" }));
    expect(state.activeStreams).toBe(1);
    expect(state.edges[edgeKey(1)].kind).toBe("stream");
    state = apply(state, ev("STREAM_FINISHED", { backend_id: 1 }));
    expect(state.activeStreams).toBe(0);
    state = apply(state, ev("REQUEST_COMPLETED", { backend_id: 1, status_code: 200, ttft_ms: 100, streamed: true }));
    state = apply(state, ev("REQUEST_COMPLETED", { backend_id: 1, status_code: 502, ttft_ms: 300, streamed: true }), NOW + 1000);
    expect(requestsPerMinute(state, NOW + 1000)).toBe(2);
    expect(averageTtft(state)).toBe(200);
    expect(state.errors).toBe(1);
  });

  it("prunes expired edges and old requests on tick", () => {
    // a transient signal (fallback) decays on its own timer; a finished stream is gone at once
    let state = apply(initialRealtimeState, ev("STREAM_STARTED", { backend_id: 2, routing_mode: "primary" }));
    state = apply(state, ev("REQUEST_COMPLETED", { backend_id: 2, status_code: 200, streamed: true }));
    expect(state.edges[edgeKey(2)]).toBeUndefined();
    state = apply(state, ev("FALLBACK", { backend_id: 1 }));
    state = realtimeReducer(state, { type: "tick", now: NOW + 500 });
    expect(state.edges[edgeKey(1)]).toBeDefined();
    state = realtimeReducer(state, { type: "tick", now: NOW + 70_000 });
    expect(state.edges[edgeKey(1)]).toBeUndefined();
    expect(requestsPerMinute(state, NOW + 70_000)).toBe(0);
  });

  it("keeps a bounded recent-event log of noteworthy events only", () => {
    let state = initialRealtimeState;
    for (let i = 0; i < 250; i++) state = apply(state, ev("REQUEST_STARTED", { model: "m" }));
    expect(state.recent).toHaveLength(200);
    for (let i = 0; i < 10; i++) state = apply(state, ev("HEARTBEAT"));
    expect(state.recent.every((e) => e.type !== "HEARTBEAT")).toBe(true);
  });

  it("never logs ONLINE -> ONLINE refreshes, but applies latency updates", () => {
    let state = apply(initialRealtimeState, ev("SNAPSHOT", { backends: [{ id: 1, name: "a", provider_type: "vllm", status: "ONLINE", latency_ms: 10, wol_enabled: false, mac_address: null }] }));
    state = apply(state, ev("BACKEND_LATENCY", { backend_id: 1, backend: "a", status: "ONLINE", latency_ms: 42 }));
    expect(state.backends[1].latency_ms).toBe(42);
    expect(state.recent).toHaveLength(0);
    const unchanged = ev("BACKEND_STATUS", { backend_id: 1, backend: "a", status: "ONLINE", previous_status: "ONLINE", changed: false });
    expect(isNoteworthy(unchanged)).toBe(false);
    state = apply(state, unchanged);
    expect(state.recent).toHaveLength(0);
    const changed = ev("BACKEND_STATUS", { backend_id: 1, backend: "a", status: "OFFLINE", previous_status: "ONLINE", changed: true });
    expect(isNoteworthy(changed)).toBe(true);
    state = apply(state, changed);
    expect(state.recent).toHaveLength(1);
    expect(state.backends[1].status).toBe("OFFLINE");
  });
});


describe("in-flight streams, totals and client paths", () => {
  const tags = { request_id: "r1", api_key_id: 7, api_key: "Test", user_id: 3, username: "bob" };

  it("keeps the whole path glowing from STREAM_START to STREAM_END, then decays", () => {
    let state = apply(initialRealtimeState, ev("STREAM_STARTED", { ...tags, backend_id: 1, model: "m", routing_mode: "primary" }));
    expect(inFlightList(state)).toHaveLength(1);
    expect(state.inFlight.r1).toMatchObject({ backendId: 1, apiKeyId: 7, apiKeyName: "Test", userId: 3, username: "bob", startedAt: NOW });
    expect(state.edges[edgeKey(1)]).toMatchObject({ kind: "stream", until: Infinity, apiKeyId: 7, userId: 3 });
    expect(state.edges[keyEdgeKey(7)]).toMatchObject({ kind: "stream", until: Infinity });
    expect(state.edges[userEdgeKey(3, 7)]).toMatchObject({ kind: "stream", until: Infinity });
    expect(state.edges["client->router"].until).toBe(Infinity);
    // a very long generation: ticks never prune in-flight edges
    state = realtimeReducer(state, { type: "tick", now: NOW + 600_000 });
    expect(state.edges[edgeKey(1)].kind).toBe("stream");
    expect(streamsFor(state, 1)).toHaveLength(1);
    expect(streamsFor(state, 1, 99)).toHaveLength(0);
    state = apply(state, ev("STREAM_FINISHED", { ...tags, backend_id: 1 }), NOW + 600_000);
    expect(inFlightList(state)).toHaveLength(0);
    // no tail: the whole path goes dark with the STREAM_FINISHED event itself, not on a later tick
    expect(state.edges[edgeKey(1)]).toBeUndefined();
    expect(state.edges[keyEdgeKey(7)]).toBeUndefined();
    expect(state.edges[userEdgeKey(3, 7)]).toBeUndefined();
    expect(state.edges["client->router"]).toBeUndefined();
    expect(state.activeStreams).toBe(0);
  });

  it("a second stream on the same server keeps the edge alive when the first one ends", () => {
    let state = apply(initialRealtimeState, ev("STREAM_STARTED", { ...tags, backend_id: 1 }));
    state = apply(state, ev("STREAM_STARTED", { ...tags, request_id: "r2", api_key_id: 8, api_key: "Other", backend_id: 1 }));
    expect(state.activeStreams).toBe(2);
    state = apply(state, ev("STREAM_FINISHED", { ...tags, backend_id: 1 }));
    expect(state.edges[edgeKey(1)].until).toBe(Infinity);
    expect(state.edges[keyEdgeKey(7)]).toBeUndefined();
    expect(state.edges[keyEdgeKey(8)].until).toBe(Infinity);
    expect(state.activeStreams).toBe(1);
  });

  it("counts total requests and tokens live, seeds from server stats and remembers keys / users seen", () => {
    let state = realtimeReducer(initialRealtimeState, { type: "seed", stats: { requests_total: 120, tokens_total: 5000, requests_by_backend: { 1: 100, 2: 20 } } as never });
    expect(state.totalRequests).toBe(120);
    expect(state.totalTokens).toBe(5000);
    state = apply(state, ev("REQUEST_COMPLETED", { ...tags, backend_id: 1, status_code: 200, total_tokens: 17, streamed: false }));
    expect(state.totalRequests).toBe(121);
    expect(state.totalTokens).toBe(5017);
    expect(state.requestsByBackend[1]).toBe(101);
    expect(state.keysSeen[7]).toMatchObject({ name: "Test", count: 1, userId: 3 });
    expect(state.usersSeen[3]).toMatchObject({ name: "bob", count: 1 });
    expect(state.edges[edgeKey(1)]).toMatchObject({ kind: "stream", apiKeyId: 7 });
    state = apply(state, ev("REQUEST_COMPLETED", { request_id: "r9", api_key_id: null, user_id: null, backend_id: 2, status_code: 200, prompt_tokens: 3, completion_tokens: 4, streamed: false }));
    expect(state.anonymousRequests).toBe(1);
    expect(state.totalTokens).toBe(5024);
    // seeding never goes backwards
    state = realtimeReducer(state, { type: "seed", stats: { requests_total: 50, tokens_total: 10, requests_by_backend: {} } as never });
    expect(state.totalRequests).toBe(122);
    state = apply(state, ev("REQUEST_FAILED", { ...tags, status_code: 503 }));
    expect(state.totalRequests).toBe(123);
    expect(state.errors).toBe(1);
  });
});

describe("stuck in-flight requests", () => {
  const started = (rid: string, at = NOW) => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { request_id: rid, model: "bonsai-2:9b", api_key_id: 7, api_key: "Test2" }), at);
    state = apply(state, ev("ROUTE_DECISION", { request_id: rid, backend_id: 1, model: "bonsai-2:9b" }), at);
    return state;
  };

  it("drops the request on REQUEST_COMPLETED, REQUEST_FAILED and STREAM_FINISHED, whatever phase it is in", () => {
    for (const end of ["REQUEST_COMPLETED", "REQUEST_FAILED", "STREAM_FINISHED"]) {
      const state = apply(started("r1"), ev(end, { request_id: "r1", backend_id: 1, status_code: 200 }));
      expect(state.inFlight).toEqual({});
      expect(state.edges["client->router"]).toBeUndefined();
    }
  });

  it("prunes a request that never got its completion after 90 s without activity", () => {
    let state = started("r1");
    state = realtimeReducer(state, { type: "tick", now: NOW + 60_000 });
    expect(Object.keys(state.inFlight)).toEqual(["r1"]); // a slow wake-up is still legitimate
    state = apply(state, ev("WAKING", { request_id: "r1", backend_id: 1 }), NOW + 60_000); // a sign of life
    state = realtimeReducer(state, { type: "tick", now: NOW + 120_000 });
    expect(Object.keys(state.inFlight)).toEqual(["r1"]);
    state = realtimeReducer(state, { type: "tick", now: NOW + 151_000 });
    expect(state.inFlight).toEqual({});
    expect(state.edges[edgeKey(1)]).toBeUndefined();
  });

  it("retires streaming ghosts when the gateway reports fewer open streams", () => {
    let state = apply(started("r1"), ev("STREAM_STARTED", { request_id: "r1", backend_id: 1 }));
    state = apply(state, ev("REQUEST_STARTED", { request_id: "r2", model: "m" }), NOW + 1_000);
    state = apply(state, ev("STREAM_STARTED", { request_id: "r2", backend_id: 1 }), NOW + 1_000);
    // a heartbeat right after the start never retires a fresh stream...
    state = apply(state, ev("HEARTBEAT", { active_connections: 0 }), NOW + 2_000);
    expect(Object.keys(state.inFlight).sort()).toEqual(["r1", "r2"]);
    // ...but 20 s later with one stream open, only the most recently active one stays
    state = apply(state, ev("HEARTBEAT", { active_connections: 1 }), NOW + 20_000);
    expect(Object.keys(state.inFlight)).toEqual(["r2"]);
    expect(state.serverActive).toBe(1);
    // the stats poll says nothing is open any more
    state = realtimeReducer({ ...state, now: NOW + 40_000 }, { type: "seed", stats: { active_connections: 0, requests_total: 1 } as never });
    expect(state.inFlight).toEqual({});
  });
});

describe("servers from an HTTP list (painted before the socket's SNAPSHOT)", () => {
  const listed = (id: number, status: BackendLive["status"] = "ONLINE"): BackendLive => backendLive({ id, name: `S${id}`, provider_type: "ollama", status, wol_enabled: false, last_latency_ms: 4, mac_address: null });

  it("shows the listed servers while the socket has not delivered anything", () => {
    const state = realtimeReducer(initialRealtimeState, { type: "backends", backends: [listed(1), listed(2)] });
    expect(Object.keys(state.backends)).toEqual(["1", "2"]);
    expect(state.backends[1]).toEqual({ id: 1, name: "S1", provider_type: "ollama", status: "ONLINE", latency_ms: 4, wol_enabled: false, mac_address: null, avatar_url: null });
  });

  it("never overwrites what the socket reported, and a SNAPSHOT still replaces the whole map", () => {
    let state = apply(initialRealtimeState, ev("SNAPSHOT", { backends: [{ id: 1, name: "a", provider_type: "ollama", status: "OFFLINE" }] }));
    state = realtimeReducer(state, { type: "backends", backends: [listed(1, "ONLINE"), listed(2)] });
    expect(state.backends[1]).toMatchObject({ name: "a", status: "OFFLINE" }); // the live entry wins
    expect(state.backends[2]).toMatchObject({ name: "S2" }); // a server the socket has not named yet is added
    // a poll that brings nothing new leaves the state untouched (no re-render)
    expect(realtimeReducer(state, { type: "backends", backends: [listed(1), listed(2)] })).toBe(state);
    state = apply(state, ev("SNAPSHOT", { backends: [{ id: 2, name: "b", provider_type: "ollama", status: "ONLINE" }] }));
    expect(Object.keys(state.backends)).toEqual(["2"]);
  });

  it("reads the kiosk's list too (latency_ms, never a MAC address)", () => {
    expect(backendLive({ id: 3, name: "K", provider_type: "vllm", status: "ONLINE", wol_enabled: true, latency_ms: 9 })).toEqual({ id: 3, name: "K", provider_type: "vllm", status: "ONLINE", latency_ms: 9, wol_enabled: true, mac_address: null, avatar_url: null });
  });

  it("carries server avatars: SNAPSHOT sets them, status events keep them, a later list refreshes them", () => {
    const pic = `/api/avatars/backend-${"a".repeat(32)}.png`;
    const next = `/api/avatars/backend-${"b".repeat(32)}.webp`;
    let state = apply(initialRealtimeState, ev("SNAPSHOT", { backends: [{ id: 1, name: "a", provider_type: "ollama", status: "ONLINE", avatar_url: pic }, { id: 2, name: "b", provider_type: "ollama", status: "ONLINE" }] }));
    expect(state.backends[1].avatar_url).toBe(pic);
    expect(state.backends[2].avatar_url).toBeNull();
    state = apply(state, ev("BACKEND_STATUS", { backend_id: 1, backend: "a", status: "OFFLINE", previous_status: "ONLINE", changed: true }));
    expect(state.backends[1]).toMatchObject({ status: "OFFLINE", avatar_url: pic });
    // the socket never reports a new picture: the HTTP list's avatar wins, the live status stays
    state = realtimeReducer(state, { type: "backends", backends: [{ ...listed(1), avatar_url: next }, listed(2)] });
    expect(state.backends[1]).toMatchObject({ status: "OFFLINE", avatar_url: next });
    expect(realtimeReducer(state, { type: "backends", backends: [{ ...listed(1), avatar_url: next }, listed(2)] })).toBe(state);
    state = realtimeReducer(state, { type: "backends", backends: [listed(1), listed(2)] });
    expect(state.backends[1].avatar_url).toBeNull();
  });
});

describe("gateway hardware and requests held at the gateway", () => {
  const GIB = 1024 ** 3;
  const sample = { cpu_percent: 23.4, cpu_count: 8, memory_percent: 41, memory_used_bytes: 6 * GIB, memory_total_bytes: 16 * GIB };

  it("keeps the latest reading from SNAPSHOT and HARDWARE frames, never in the activity feed, and drops it offline", () => {
    let state = apply(initialRealtimeState, ev("SNAPSHOT", { backends: [], hardware: sample }));
    expect(state.hardware).toEqual({ cpuPercent: 23.4, cpuCount: 8, memoryPercent: 41, memoryUsedBytes: 6 * GIB, memoryTotalBytes: 16 * GIB });
    state = apply(state, ev("HARDWARE", { ...sample, cpu_percent: 88 }));
    expect(state.hardware?.cpuPercent).toBe(88);
    expect(state.recent).toEqual([]);
    expect(isNoteworthy(ev("HARDWARE", sample))).toBe(false);
    state = apply(state, ev("HARDWARE", { cpu_percent: "busy" })); // malformed: the last good reading stays
    expect(state.hardware?.cpuPercent).toBe(88);
    state = realtimeReducer(state, { type: "disconnected" });
    expect(state.hardware).toBeNull(); // no stale numbers while the socket is down
  });

  it("draws a request waiting for a free slot at the gateway until it is routed", () => {
    const layout = { clientNode: () => "client", gateway: "gateway", backendNode: (b: number) => `backend-${b}` };
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { request_id: "q1", model: "m", api_key_id: null, user_id: null }));
    state = apply(state, ev("REQUEST_QUEUED", { request_id: "q1", model: "m", backend_id: 4, backend: "strata", position: 1, active: 1, limit: 1 }));
    expect(state.inFlight.q1).toMatchObject({ phase: "request", backendId: null, backendIds: [], queuedAt: 4 });
    expect(heldAtGateway(inFlightList(state)).map((s) => s.requestId)).toEqual(["q1"]);
    expect(requestArms(inFlightList(state), layout).map((a) => a.target)).toEqual(["gateway"]); // client ➔ gateway only
    expect(state.recent[0].type).toBe("REQUEST_QUEUED");
    state = apply(state, ev("ROUTE_DECISION", { request_id: "q1", model: "m", backend_id: 4 }));
    expect(state.inFlight.q1).toMatchObject({ backendId: 4, queuedAt: null });
    expect(heldAtGateway(inFlightList(state))).toEqual([]);
    expect(requestArms(inFlightList(state), layout).map((a) => a.target)).toEqual(["gateway", "backend-4"]);
  });

  it("pulls a request back to the gateway when it waits for the fallback's slot after its primary failed", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { request_id: "q2", model: "m" }));
    state = apply(state, ev("ROUTE_DECISION", { request_id: "q2", model: "m", backend_id: 1, routing_mode: "primary" }));
    state = apply(state, ev("FALLBACK", { request_id: "q2", backend_id: 2 }));
    state = apply(state, ev("REQUEST_QUEUED", { request_id: "q2", model: "m", backend_id: 2, routing_mode: "fallback", position: 1 }));
    expect(state.inFlight.q2).toMatchObject({ backendId: null, backendIds: [], queuedAt: 2 });
    expect(state.inFlight.q2.touched).toEqual([1, 2]); // both wires still go dark when it ends
  });
});

describe("emulated providers in the realtime state", () => {
  it("keeps the emulation a request came through, and none for /v1", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { request_id: "r1", model: "llama3", source: "ollama", endpoint: "chat" }));
    state = apply(state, ev("REQUEST_STARTED", { request_id: "r2", model: "m" }));
    expect(state.inFlight.r1.source).toBe("ollama");
    expect("source" in state.inFlight.r2).toBe(false);
  });

  it("shows an emulation listener's changes in the activity feed, never its heartbeat or a settings ping", () => {
    expect(isNoteworthy(ev("EMULATION_STATUS", { kind: "ollama", state: "listening", changed: true }))).toBe(true);
    expect(isNoteworthy(ev("EMULATION_STATUS", { kind: "ollama", state: "listening" }))).toBe(false);
    expect(isNoteworthy(ev("EMULATIONS_CHANGED", { replica: "rmt-a" }))).toBe(false);
  });
});
