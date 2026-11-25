import { describe, expect, it } from "vitest";
import { apexSlant, ARM_HANDLE_REACH, armPath, COL, MAX_APEX_SLANT, GATEWAY_CARD_WIDTH, mergeTopologyNodes, USER_CARD_WIDTH } from "@/components/TopologyGraph";
import { ARM_TAG_LANE_STEP, armLift, armLiftFor, KIOSK_MIN_LANE_STEP, KIOSK_STACK_BUDGET, GHOST_MS, initialRealtimeState, inFlightList, modelLabel, realtimeReducer, requestArms, streamingList, streamsFor, type ArmLayout, type LiveEvent, type RealtimeState } from "@/lib/events";

const NOW = 1_700_000_000_000;
const ev = (type: string, payload: Record<string, unknown> = {}): LiveEvent => ({ type, ts: NOW / 1000, ...payload });
const apply = (state: RealtimeState, event: LiveEvent, now = NOW) => realtimeReducer(state, { type: "event", event, now });
const tags = (n: number) => ({ request_id: `r${n}`, api_key_id: 7, api_key: "Test2", user_id: 3, username: "alice" });
const REMAP = { model: "bonsai-2:27b", requested_model: "bonsai-2:27b", upstream_model: "gemma4:e4b" };

/** users + keys shown: user ➔ key ➔ gateway ➔ server */
const fullChain: ArmLayout = {
  gateway: "gateway",
  backendNode: (id) => `backend-${id}`,
  clientNode: (r) => (r.apiKeyId !== null ? `key-${r.apiKeyId}` : "anonymous"),
  userNode: (r) => (r.userId !== null && r.apiKeyId !== null ? `user-${r.userId}` : null),
};

function start(state: RealtimeState, n: number, backendId = 1): RealtimeState {
  state = apply(state, ev("REQUEST_STARTED", { ...tags(n), model: "bonsai-2:27b", routing_mode: "PRIMARY_FALLBACK" }), NOW + n);
  return apply(state, ev("ROUTE_DECISION", { ...tags(n), ...REMAP, backend_id: backendId, backend: "gpu-node-1", routing_mode: "primary" }), NOW + n);
}

describe("request / response phases and requested vs. upstream model", () => {
  it("tracks a request from REQUEST_STARTED (➔) through STREAM_STARTED (⬅) to the end", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { ...tags(1), model: "bonsai-2:27b" }));
    expect(state.inFlight.r1).toMatchObject({ phase: "request", backendId: null, backendIds: [], model: "bonsai-2:27b", upstreamModel: "bonsai-2:27b" });
    expect(state.activeStreams).toBe(0); // not streaming yet
    state = apply(state, ev("ROUTE_DECISION", { ...tags(1), ...REMAP, backend_id: 1, routing_mode: "primary" }));
    expect(state.inFlight.r1).toMatchObject({ phase: "request", backendId: 1, backendIds: [1], model: "bonsai-2:27b", upstreamModel: "gemma4:e4b" });
    expect(streamsFor(state, 1)).toHaveLength(0);
    state = apply(state, ev("STREAM_STARTED", { ...tags(1), ...REMAP, backend_id: 1, routing_mode: "primary" }), NOW + 400);
    expect(state.inFlight.r1).toMatchObject({ phase: "response", backendId: 1, upstreamModel: "gemma4:e4b", startedAt: NOW });
    expect(state.activeStreams).toBe(1);
    expect(streamingList(state)).toHaveLength(1);
    expect(modelLabel(state.inFlight.r1.model, state.inFlight.r1.upstreamModel)).toBe("bonsai-2:27b (requested) ➔ gemma4:e4b");
    expect(modelLabel("bonsai-2:27b", "gemma4:e4b", "gpu-node-1")).toBe("bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)");
    expect(modelLabel("m", "m", "gpu-node-1")).toBe("m");
    expect(modelLabel("m", "m")).toBe("m");
    state = apply(state, ev("STREAM_FINISHED", { ...tags(1), backend_id: 1 }));
    expect(inFlightList(state)).toHaveLength(0);
    expect(state.activeStreams).toBe(0);
  });

  it("ends non-streamed and failed requests, follows fallbacks and drops in-flight requests on disconnect", () => {
    let state = start(initialRealtimeState, 1);
    state = apply(state, ev("REQUEST_COMPLETED", { ...tags(1), ...REMAP, backend_id: 1, status_code: 200, streamed: false, prompt_tokens: 14, completion_tokens: 22, total_tokens: 36 }));
    expect(inFlightList(state)).toHaveLength(0);
    expect([state.totalPromptTokens, state.totalCompletionTokens, state.totalTokens]).toEqual([14, 22, 36]);

    state = start(state, 2);
    state = apply(state, ev("ROUTE_DECISION", { ...tags(2), model: "bonsai-2:27b", upstream_model: "small", backend_id: 2, routing_mode: "fallback" }));
    expect(state.inFlight.r2).toMatchObject({ backendId: 2, backendIds: [2], upstreamModel: "small", routingMode: "fallback" });
    state = apply(state, ev("REQUEST_FAILED", { ...tags(2), status_code: 502 }));
    expect(inFlightList(state)).toHaveLength(0);

    state = start(state, 3);
    state = apply(state, ev("STREAM_STARTED", { ...tags(3), ...REMAP, backend_id: 1 }));
    state = realtimeReducer(state, { type: "disconnected" });
    expect(inFlightList(state)).toHaveLength(0);
    expect(Object.values(state.edges).every((e) => e.until !== Infinity)).toBe(true);
  });

  it("asks every race candidate at once and keeps only the winner", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { ...tags(1), model: "racer" }));
    for (const bid of [1, 2, 3]) state = apply(state, ev("ROUTE_DECISION", { ...tags(1), model: "racer", upstream_model: `m${bid}`, backend_id: bid, routing_mode: "race" }));
    expect(state.inFlight.r1.backendIds).toEqual([1, 2, 3]);
    expect(requestArms(inFlightList(state), fullChain).filter((a) => a.serverSide).map((a) => a.target)).toEqual(["backend-1", "backend-2", "backend-3"]);
    state = apply(state, ev("RACE_CANCELLED", { ...tags(1), backend_ids: [1, 3] }));
    expect(state.inFlight.r1.backendIds).toEqual([2]);
    state = apply(state, ev("STREAM_STARTED", { ...tags(1), model: "racer", upstream_model: "m2", backend_id: 2, routing_mode: "race" }));
    expect(state.inFlight.r1).toMatchObject({ phase: "response", backendIds: [2], upstreamModel: "m2" });
  });

  it("seeds and accumulates prompt, completion and total tokens separately", () => {
    let state = realtimeReducer(initialRealtimeState, { type: "seed", stats: { requests_total: 5, tokens_total: 300, prompt_tokens_total: 200, completion_tokens_total: 100, requests_by_backend: {} } as never });
    expect([state.totalPromptTokens, state.totalCompletionTokens, state.totalTokens]).toEqual([200, 100, 300]);
    state = apply(state, ev("REQUEST_COMPLETED", { ...tags(1), backend_id: 1, status_code: 200, prompt_tokens: 14, completion_tokens: 22, total_tokens: 36, streamed: true }));
    expect([state.totalPromptTokens, state.totalCompletionTokens, state.totalTokens]).toEqual([214, 122, 336]);
  });
});

describe("Slenderman arms: one arm per in-flight request", () => {
  it("draws 1, 3 and 5 separate arms for 1, 3 and 5 concurrent requests on every hop of the chain", () => {
    for (const count of [1, 3, 5]) {
      let state = initialRealtimeState;
      for (let n = 1; n <= count; n++) state = start(state, n);
      const arms = requestArms(inFlightList(state), fullChain);
      for (const [source, target] of [["user-3", "key-7"], ["key-7", "gateway"], ["gateway", "backend-1"]]) {
        const hop = arms.filter((a) => a.source === source && a.target === target);
        expect(hop).toHaveLength(count); // never collapsed into one line
        expect(hop.map((a) => a.index)).toEqual([...Array(count).keys()]);
        expect(hop.every((a) => a.count === count)).toBe(true);
        expect(new Set(hop.map((a) => a.requestId)).size).toBe(count);
      }
      expect(new Set(arms.map((a) => a.id)).size).toBe(arms.length);
    }
  });

  it("measures a hop's apex slant: 1 when level, 1/cosθ when sloped, capped when near-vertical, up or down alike", () => {
    expect(apexSlant(0, 100, 400, 100)).toBe(1);
    // a 45° chord: the handles reach ARM_HANDLE_REACH of the gap, so the apex is 1 / (1 − reach) times as steep (1.5×)
    const diagonal = Math.hypot(1, 1 / (1 - ARM_HANDLE_REACH));
    expect(diagonal).toBeCloseTo(Math.sqrt(3.25), 9);
    expect(apexSlant(780, 120, 1000, 340)).toBeCloseTo(diagonal, 9);
    expect(apexSlant(0, 0, 220, -220)).toBeCloseTo(diagonal, 9);
    // the flatter Bézier: the apex of a 45° hop used to be twice as steep as the chord (√5)
    expect(diagonal).toBeLessThan(Math.sqrt(5));
    expect(apexSlant(0, 0, 40, 900)).toBe(MAX_APEX_SLANT);
    expect(apexSlant(0, 0, 0, 0)).toBe(1);
  });

  it("spaces lanes by the Show Cable Labels switch: wide 64px lanes with tags, dense 28px lanes without", () => {
    expect([0, 1, 2, 3].map((i) => armLiftFor(i, true))).toEqual([46, 110, 174, 238]);
    expect([0, 1, 2, 3].map((i) => armLiftFor(i, false))).toEqual([28, 56, 84, 112]);
    expect([0, 1, 2, 3].map((i) => armLiftFor(i, false))).toEqual([0, 1, 2, 3].map((i) => armLift(i)));
    // with tags, neighbouring apexes leave clear air between 42px tall tags; without, they pack at 28px
    for (const [showTags, gap] of [[true, ARM_TAG_LANE_STEP], [false, 28]] as const) {
      const apexes = [0, 1, 2, 3].map((lane) => armPath(0, 0, 400, 0, -armLiftFor(lane, showTags)).midY);
      for (let i = 1; i < apexes.length; i++) expect(apexes[i - 1] - apexes[i]).toBeCloseTo(gap, 6);
    }
    expect(ARM_TAG_LANE_STEP - 42).toBeGreaterThanOrEqual(20);
  });

  it("squeezes a busy hop's bare lanes into the kiosk budget, never closer than the minimum step", () => {
    // not compact (the dashboard) or a single lane: unchanged
    for (const showTags of [true, false]) {
      expect([0, 4, 9].map((i) => armLiftFor(i, showTags, 10))).toEqual([0, 4, 9].map((i) => armLiftFor(i, showTags)));
      expect(armLiftFor(0, showTags, 1, true)).toBe(armLiftFor(0, showTags));
    }
    for (const lanes of [2, 5, 10, 20]) {
      const lifts = Array.from({ length: lanes }, (_, i) => armLiftFor(i, false, lanes, true));
      const step = lifts[1] - lifts[0];
      expect(step).toBeGreaterThanOrEqual(KIOSK_MIN_LANE_STEP - 1e-9);
      expect(step).toBeLessThanOrEqual(armLiftFor(1, false) - armLiftFor(0, false));
      // within budget unless the minimum step forbids it
      if ((KIOSK_STACK_BUDGET - lifts[0]) / (lanes - 1) >= KIOSK_MIN_LANE_STEP) expect(lifts.at(-1)!).toBeLessThanOrEqual(KIOSK_STACK_BUDGET + 1e-9);
      expect(lifts.at(-1)!).toBeLessThan(armLiftFor(lanes - 1, false) + 1e-9);
    }
  });

  it("never squeezes tagged lanes, even on the kiosk: they keep the full tag lane step", () => {
    for (const lanes of [2, 5, 10, 20]) {
      const lifts = Array.from({ length: lanes }, (_, i) => armLiftFor(i, true, lanes, true));
      expect(lifts).toEqual(Array.from({ length: lanes }, (_, i) => armLiftFor(i, true)));
      for (let i = 1; i < lanes; i++) expect(lifts[i] - lifts[i - 1]).toBe(ARM_TAG_LANE_STEP);
    }
    expect(armLiftFor(9, true, 10, true)).toBe(46 + 9 * ARM_TAG_LANE_STEP);
  });

  it("lifts every lane at least 28px off the baseline, 28px more per concurrent request, and keeps node pairs independent", () => {
    expect([0, 1, 2, 3].map((i) => armLift(i))).toEqual([28, 56, 84, 112]);
    expect(armLift(2, 10, 5)).toBe(20);
    // request arcs bow up, response arcs bow down: for any two lanes no two arcs share an apex
    const apexes = [0, 1, 2].flatMap((i) => [armPath(0, 0, 400, 0, -armLift(i)).midY, armPath(0, 0, 400, 0, armLift(i)).midY]);
    expect(apexes).toEqual([-28, 28, -56, 56, -84, 84]);
    // labels sit on the exact apex of their own curve (the cubic at t = 0.5), lanes >= 28px apart there
    for (const [sx, sy, tx, ty] of [[0, 0, 400, 0], [40, 100, 500, 320]]) {
      const ys = [0, 1, 2].map((lane) => {
        const arc = armPath(sx, sy, tx, ty, -armLift(lane));
        const [c1, c2, c3, c4] = arc.path.split(/[ ,]+/).slice(4, 8).map(Number);
        const bezierY = (sy + 3 * c2 + 3 * c4 + ty) / 8;
        const bezierX = (sx + 3 * c1 + 3 * c3 + tx) / 8;
        expect(arc.midY).toBeCloseTo(bezierY, 6);
        expect(arc.midX).toBeCloseTo(bezierX, 6);
        return arc.midY;
      });
      expect(ys[0] - ys[1]).toBeGreaterThanOrEqual(28);
      expect(ys[1] - ys[2]).toBeGreaterThanOrEqual(28);
    }
    let state = start(initialRealtimeState, 1, 1);
    state = start(state, 2, 2);
    const arms = requestArms(inFlightList(state), fullChain);
    expect(arms.filter((a) => a.serverSide).map((a) => [a.target, a.index, a.count])).toEqual([["backend-1", 0, 1], ["backend-2", 0, 1]]);
    expect(arms.filter((a) => a.target === "gateway").map((a) => a.count)).toEqual([2, 2]);
  });

  it("follows the chain that is on screen: users only, keys only, neither, and anonymous traffic", () => {
    let state = start(initialRealtimeState, 1);
    state = apply(state, ev("STREAM_STARTED", { ...tags(1), ...REMAP, backend_id: 1 }));
    const requests = inFlightList(state);
    const hops = (layout: ArmLayout) => requestArms(requests, layout).map((a) => `${a.source}>${a.target}`);
    expect(hops(fullChain)).toEqual(["user-3>key-7", "key-7>gateway", "gateway>backend-1"]);
    expect(hops({ ...fullChain, userNode: undefined })).toEqual(["key-7>gateway", "gateway>backend-1"]); // keys only
    expect(hops({ ...fullChain, userNode: undefined, clientNode: (r) => `user-${r.userId}` })).toEqual(["user-3>gateway", "gateway>backend-1"]); // users only
    expect(hops({ ...fullChain, userNode: undefined, clientNode: () => "ingress" })).toEqual(["ingress>gateway", "gateway>backend-1"]);
    // a node that is filtered out simply drops that hop
    expect(hops({ ...fullChain, backendNode: () => null })).toEqual(["user-3>key-7", "key-7>gateway"]);
    const arm = requestArms(requests, fullChain).at(-1)!;
    expect(arm).toMatchObject({ phase: "response", serverSide: true });
    expect(arm.request.upstreamModel).toBe("gemma4:e4b");

    let anon = apply(initialRealtimeState, ev("REQUEST_STARTED", { request_id: "a1", api_key_id: null, user_id: null, model: "m" }));
    anon = apply(anon, ev("ROUTE_DECISION", { request_id: "a1", api_key_id: null, user_id: null, model: "m", upstream_model: "m", backend_id: 1 }));
    expect(requestArms(inFlightList(anon), fullChain).map((a) => `${a.source}>${a.target}`)).toEqual(["anonymous>gateway", "gateway>backend-1"]);
  });

  it("bows each arm by exactly its lane offset at the midpoint while sharing both endpoints", () => {
    const straight = armPath(0, 100, 400, 100, 0);
    expect(straight.midX).toBeCloseTo(200, 9);
    expect(straight.midY).toBeCloseTo(100, 9);
    expect(straight.angle).toBe(0);
    for (const offset of [-92, -46, 46, 92]) {
      const arm = armPath(0, 100, 400, 100, offset);
      expect(arm.path.startsWith("M 0,100 C ")).toBe(true);
      expect(arm.path.endsWith(" 400,100")).toBe(true);
      expect(arm.midY).toBeCloseTo(100 + offset, 9);
      expect(arm.midX).toBeCloseTo(200, 9);
      // cubic Bézier at t = 0.5 with both control points lifted by 4/3 * offset
      const [, c1y] = arm.path.split(" C ")[1].split(" ")[0].split(",").map(Number);
      expect(0.125 * 100 + 0.375 * c1y + 0.375 * c1y + 0.125 * 100).toBeCloseTo(100 + offset, 6);
    }
    expect(new Set([-46, 0, 46].map((o) => armPath(0, 0, 400, 0, o).path)).size).toBe(3);
    // arrowheads: a request arrives at the server pointing right, a response arrives back at the client pointing left
    for (const lane of [0, 1, 2]) {
      const request = armPath(0, 0, 400, 0, -armLift(lane));
      const response = armPath(0, 0, 400, 0, armLift(lane));
      expect(Math.cos((request.endAngle * Math.PI) / 180)).toBeGreaterThan(0);
      expect(Math.cos((response.startAngle * Math.PI) / 180)).toBeLessThan(0);
    }
  });

  it("keeps the gateway, measured sizes and dragged positions when a new layout arrives", () => {
    const node = (id: string, x: number, y: number, extra: object = {}) => ({ id, position: { x, y }, data: {}, ...extra });
    const shown = [node("key-1", 460, 0, { measured: { width: 230, height: 60 } }), node("gateway", 900, 33, { measured: { width: 280, height: 220 } })];
    // a layout with broken coordinates and (hypothetically) no gateway at all
    const merged = mergeTopologyNodes(shown, [node("key-1", Number.NaN, 12), node("backend-1", 1390, Number.POSITIVE_INFINITY)]);
    expect(merged.map((n) => n.id)).toEqual(["key-1", "backend-1", "gateway"]);
    expect(merged[0]).toMatchObject({ position: { x: 460, y: 12 }, measured: { width: 230, height: 60 } });
    expect(merged[1].position).toEqual({ x: 1390, y: 0 });
    expect(merged[2]).toMatchObject({ position: { x: 900, y: 33 }, measured: { width: 280, height: 220 } });
    // a node the user dragged stays where they put it; the others follow the layout
    const dragged = mergeTopologyNodes(shown, [node("key-1", 460, 100), node("gateway", 890, 0)], new Set(["gateway"]));
    expect(dragged.map((n) => n.position)).toEqual([{ x: 460, y: 100 }, { x: 900, y: 33 }]);
    // one client column (User & Keys cards, 400px wide), then the gateway (450px): 1000px of wire per hop
    expect(Object.keys(COL)).toEqual(["clients", "gateway", "backends"]);
    for (const gap of [COL.gateway - COL.clients - USER_CARD_WIDTH, COL.backends - COL.gateway - GATEWAY_CARD_WIDTH]) {
      expect(gap).toBe(1000);
    }
  });

  it("stretches busy hops into shallow arcs instead of steep towers", () => {
    const gap = COL.backends - COL.gateway - GATEWAY_CARD_WIDTH;
    const wide = armPath(0, 0, gap, 0, -armLift(4));
    const narrow = armPath(0, 0, 220, 0, -armLift(4));
    expect(Math.abs(wide.endAngle)).toBeLessThan(60);
    expect(Math.abs(wide.endAngle)).toBeLessThan(Math.abs(narrow.endAngle));
  });
});

describe("queued requests (waiting for their first token)", () => {
  const tick = (state: RealtimeState, now: number) => realtimeReducer(state, { type: "tick", now });

  it("draws a request queued at the gateway as client ➔ gateway, and adds gateway ➔ server once it is routed", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { ...tags(1), model: "bonsai-2:27b" }));
    const hops = () => requestArms(inFlightList(state), fullChain).map((a) => `${a.source}>${a.target}:${a.phase}`);
    expect(hops()).toEqual(["user-3>key-7:request", "key-7>gateway:request"]);
    state = apply(state, ev("ROUTE_DECISION", { ...tags(1), ...REMAP, backend_id: 1 }));
    expect(hops()).toEqual(["user-3>key-7:request", "key-7>gateway:request", "gateway>backend-1:request"]);
  });

  it("keeps a request waiting in a busy server's queue alive while the gateway's heartbeat lists it", () => {
    let state = start(start(initialRealtimeState, 1), 2);
    // r1 streams; r2 waits silently in the server's queue for far longer than the ghost age
    state = apply(state, ev("STREAM_STARTED", { ...tags(1), ...REMAP, backend_id: 1 }), NOW + 10);
    for (let t = 20_000; t <= GHOST_MS * 3; t += 20_000) {
      state = apply(state, ev("HEARTBEAT", { active_connections: 1, in_flight_ids: ["r1", "r2", "unknown"] }), NOW + t);
      state = tick(state, NOW + t + 1);
    }
    expect(state.inFlight.r2).toMatchObject({ phase: "request", backendId: 1 });
    expect(requestArms(inFlightList(state), fullChain).filter((a) => a.phase === "request")).toHaveLength(3);
    // without the gateway vouching for it, a silent request is still dropped as a ghost
    const silent = tick(start(initialRealtimeState, 3), NOW + GHOST_MS + 10);
    expect(silent.inFlight.r3).toBeUndefined();
  });
});
