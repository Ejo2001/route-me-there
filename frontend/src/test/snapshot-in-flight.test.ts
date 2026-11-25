import { describe, expect, it } from "vitest";
import { capLanes, inFlightList, initialRealtimeState, realtimeReducer, requestArms, type LiveEvent, type RealtimeState } from "@/lib/events";

const NOW = 1_700_000_000_000;
const apply = (state: RealtimeState, event: LiveEvent, now = NOW) => realtimeReducer(state, { type: "event", event, now });
const tags = (n: number) => ({ request_id: `r${n}`, api_key_id: null, api_key: null, user_id: 1, username: "admin", anonymous: false });
const BACKEND = { id: 1, name: "box", provider_type: "ollama", status: "ONLINE", latency_ms: 5, wol_enabled: false, mac_address: null };

/** What the gateway sends in SNAPSHOT `in_flight` for a request it already had running. */
const running = (n: number, streaming: boolean, ageMs: number) => ({
  request_id: `r${n}`,
  age_ms: ageMs,
  events: [
    { type: "REQUEST_STARTED", ts: 0, model: "m", routing_mode: "AUTO", ...tags(n) },
    { type: "ROUTE_DECISION", ts: 0, model: "m", upstream_model: "up", backend_id: 1, routing_mode: "primary", ...tags(n) },
    ...(streaming ? [{ type: "STREAM_STARTED", ts: 0, model: "m", upstream_model: "up", backend_id: 1, routing_mode: "primary", ...tags(n) }] : []),
  ],
});

describe("SNAPSHOT in_flight", () => {
  it("draws requests that were already running when the socket connected", () => {
    const state = apply(initialRealtimeState, { type: "SNAPSHOT", ts: 0, backends: [BACKEND], active_connections: 1, in_flight: [running(1, true, 4200), running(2, false, 800)] });
    const list = inFlightList(state);
    expect(list.map((r) => [r.requestId, r.phase, r.backendId, r.upstreamModel])).toEqual(
      expect.arrayContaining([["r1", "response", 1, "up"], ["r2", "request", 1, "up"]]),
    );
    expect(state.inFlight.r1.startedAt).toBe(NOW - 4200); // the timer continues from the gateway's age
    expect(state.activeStreams).toBe(1);
    expect(state.recent).toEqual([]); // replayed events are not new activity
  });

  it("lets the live end of a replayed request release it as usual", () => {
    let state = apply(initialRealtimeState, { type: "SNAPSHOT", ts: 0, backends: [BACKEND], active_connections: 1, in_flight: [running(1, true, 100)] });
    state = apply(state, { type: "STREAM_FINISHED", ts: 0, backend_id: 1, ...tags(1) });
    expect(state.inFlight).toEqual({});
  });

  it("ignores malformed entries and keeps requests it already tracks", () => {
    let state = apply(initialRealtimeState, { type: "REQUEST_STARTED", ts: 0, model: "m", ...tags(1) }, NOW - 1000);
    const before = state.inFlight.r1;
    state = apply(state, { type: "SNAPSHOT", ts: 0, backends: [BACKEND], in_flight: [running(1, false, 99_000), { nope: true }, null] });
    expect(state.inFlight.r1.startedAt).toBe(before.startedAt);
    expect(Object.keys(state.inFlight)).toEqual(["r1"]);
  });

  it("keeps all 10 concurrent requests: 5 lanes per hop are drawn and the outermost says +5 more", () => {
    const in_flight = Array.from({ length: 10 }, (_, i) => running(i, true, 100 * i));
    const state = apply(initialRealtimeState, { type: "SNAPSHOT", ts: 0, backends: [BACKEND], active_connections: 10, in_flight });
    const requests = inFlightList(state);
    expect(requests).toHaveLength(10);
    const { arms, overflow } = capLanes(requestArms(requests, { gateway: "gateway", backendNode: () => "backend-1", clientNode: () => "user-1" }));
    expect(arms.filter((a) => a.target === "backend-1")).toHaveLength(5);
    expect([...overflow.values()]).toEqual([5, 5]);
  });
});
