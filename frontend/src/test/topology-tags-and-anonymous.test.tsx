import type { ComponentProps } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { apexSlant, ArmEdge, armPath, CableTag, cableTagGeometry, cableTagPlacement, cableTagText, cubicLength, cubicPoint, cubicTangent, cubicTangentAngle, TAG_APEX_T, TopologyGraph, uprightAngle, type TopologyGraphProps } from "@/components/TopologyGraph";
import {
  ARM_TAG_LANE_STEP,
  armLift,
  armLiftFor,
  capLanes,
  MAX_LANES_PER_HOP,
  COARSE_ELAPSED_MS,
  formatElapsed,
  inFlightList,
  initialRealtimeState,
  isAnonymousEvent,
  realtimeReducer,
  requestArms,
  TICK_MS,
  type ArmLayout,
  type BackendLive,
  type InFlightStream,
  type LiveEvent,
  type RealtimeState,
} from "@/lib/events";
import type { Stats } from "@/lib/api";

const NOW = 1_700_000_000_000;
const ev = (type: string, payload: Record<string, unknown> = {}): LiveEvent => ({ type, ts: NOW / 1000, ...payload });
const apply = (state: RealtimeState, event: LiveEvent, now = NOW) => realtimeReducer(state, { type: "event", event, now });
const layout: ArmLayout = { gateway: "gateway", backendNode: (id) => `backend-${id}`, clientNode: (r) => (r.userId !== null ? `user-${r.userId}` : "anonymous") };
const request = (n: number, over: Partial<InFlightStream> = {}): InFlightStream => ({
  requestId: `r${n}`, backendId: 1, backendIds: [1], model: "llama3", upstreamModel: "llama3", phase: "response", routingMode: "primary",
  apiKeyId: null, apiKeyName: null, userId: null, username: null, startedAt: 1000, lastActivity: 1000, ...over,
});
const backend: BackendLive = { id: 1, name: "gpu-node-1", provider_type: "ollama", status: "ONLINE", latency_ms: 12, wol_enabled: false, mac_address: null };
const base: TopologyGraphProps = {
  backends: [backend], modelsByBackend: { 1: ["llama3"] }, totalModels: 1, edges: {}, inFlight: [], now: 5000, activeStreams: 0, rpm: 0,
  totalRequests: 0, totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [{ id: 3, username: "alice" }], usersSeen: {},
  anonymousRequests: 0, showKeys: false, showUsers: true, userFilter: null,
};

describe("cable tags: exact t = 0.5 anchoring", () => {
  it("anchors every tag on the curve's own midpoint, evaluated from its control points", () => {
    for (const [sx, sy, tx, ty, offset] of [[0, 0, 400, 0, -60], [780, 120, 1000, 340, 124], [500, 300, 1000, -80, -188]]) {
      const arm = armPath(sx, sy, tx, ty, offset);
      // "M x0,y0 C x1,y1 x2,y2 x3,y3": the four points of the drawn curve
      const [p0, p1, p2, p3] = [...arm.path.matchAll(/(-?[\d.]+),(-?[\d.]+)/g)].map((m) => ({ x: Number(m[1]), y: Number(m[2]) }));
      expect([p0, p3]).toEqual([{ x: sx, y: sy }, { x: tx, y: ty }]);
      const point = cubicPoint(p0, p1, p2, p3, 0.5);
      expect(arm.midX).toBeCloseTo(point.x, 9);
      expect(arm.midY).toBeCloseTo(point.y, 9);
      // lifted by exactly `offset` from the chord's midpoint, so lanes never drift onto a node
      expect(arm.midY - (sy + ty) / 2).toBeCloseTo(offset, 9);
    }
  });
});

describe("cable tags: tangent rotation", () => {
  const P = (x: number, y: number) => ({ x, y });

  it("cubicTangentAngle returns the exact tangent angle and keeps text upright", () => {
    // B'(0.5) of this S-curve is (150, 150): 45°
    expect(cubicTangent(P(0, 0), P(100, 0), P(100, 100), P(200, 100), 0.5)).toEqual({ x: 150, y: 150 });
    expect(cubicTangentAngle(P(0, 0), P(100, 0), P(100, 100), P(200, 100), 0.5)).toBeCloseTo(45, 9);
    expect(cubicTangentAngle(P(0, 0), P(100, 0), P(200, 0), P(300, 0), 0.3)).toBeCloseTo(0, 9);
    // angled: B'(t) at t = 0 points straight at P1
    expect(cubicTangentAngle(P(0, 0), P(100, -100 * Math.sqrt(3)), P(200, 0), P(300, 0), 0)).toBeCloseTo(-60, 9);
    // running right to left: 180° / -135° / 135° are turned by 180° so the text never reads upside down
    expect(cubicTangentAngle(P(300, 0), P(200, 0), P(100, 0), P(0, 0), 0.5)).toBeCloseTo(0, 9);
    expect(cubicTangentAngle(P(0, 0), P(-100, -100), P(-200, -200), P(-300, -300), 0.5)).toBeCloseTo(45, 9);
    expect(cubicTangentAngle(P(0, 0), P(-100, 100), P(-200, 200), P(-300, 300), 0.5)).toBeCloseTo(-45, 9);
    expect([uprightAngle(91), uprightAngle(-91), uprightAngle(90), uprightAngle(-90)]).toEqual([-89, 89, 90, -90]);
  });

  it("straps each lane's tag onto that lane's own curve at its apex B(0.5), parallel to B'(t), arrow along the travel", () => {
    for (const [phase, lane] of [["request", 0], ["request", 1], ["response", 2], ["response", 0]] as const) {
      const lift = armLift(lane);
      const tag = cableTagPlacement(780, 120, 1000, 340, lift, phase);
      const [p0, p1, p2, p3] = armPath(780, 120, 1000, 340, phase === "response" ? lift : -lift).points;
      expect(tag.t).toBe(TAG_APEX_T);
      const at = cubicPoint(p0, p1, p2, p3, tag.t);
      expect(tag.x).toBeCloseTo(at.x, 9);
      expect(tag.y).toBeCloseTo(at.y, 9);
      expect(tag.angle).toBeCloseTo(cubicTangentAngle(p0, p1, p2, p3, tag.t), 9);
      expect(Math.abs(tag.angle)).toBeLessThanOrEqual(90);
      // the hop runs left ➔ right: requests point right, responses come back pointing left
      expect(tag.arrow).toBe(phase === "request" ? "➔" : "⬅");
    }
    // a hop drawn right ➔ left flips the text upright and the arrow with it
    expect(cableTagPlacement(1000, 0, 500, 0, 60, "request")).toMatchObject({ angle: 0, arrow: "⬅" });
  });

  it("stacks the tags of neighbouring lanes at the apex, a lane step apart across the wire with clear air between 42px tags, even on a sloped hop", () => {
    // tags are rotated along the wire, so what keeps them apart is the distance across it (normal to the apex tangent)
    const across = (lift: (lane: number) => number, phase: "request" | "response") => {
      const [p0, p1, p2, p3] = armPath(780, 120, 1000, 340, 0).points;
      const d = cubicTangent(p0, p1, p2, p3, TAG_APEX_T);
      const n = { x: -d.y / Math.hypot(d.x, d.y), y: d.x / Math.hypot(d.x, d.y) };
      const tags = Array.from({ length: 20 }, (_, lane) => cableTagPlacement(780, 120, 1000, 340, lift(lane), phase));
      return tags.slice(1).map((tag, i) => Math.abs((tag.x - tags[i].x) * n.x + (tag.y - tags[i].y) * n.y));
    };
    const slant = apexSlant(780, 120, 1000, 340);
    for (const phase of ["request", "response"] as const) {
      for (const gap of across((lane) => armLiftFor(lane, true) * slant, phase)) {
        expect(gap).toBeCloseTo(ARM_TAG_LANE_STEP, 6);
        expect(gap - 42).toBeGreaterThanOrEqual(20);
      }
      // the bug this guards against: 64px vertical lanes on this hop are only ~28px apart across the wire
      for (const gap of across((lane) => armLiftFor(lane, true), phase)) expect(gap).toBeLessThan(46);
    }
  });

  it("widens the lanes of a sloped hop in ArmEdge only while tags are shown", () => {
    const apex = (showTags: boolean) => {
      const props = { id: "arm", source: "a", target: "b", sourceX: 0, sourceY: 0, targetX: 220, targetY: 220, data: { lift: 40, lane: 0, phase: "request", requestLabel: "llama3", responseLabel: "llama3", elapsed: "1.0s", fallback: false, title: "", showTags } } as unknown as ComponentProps<typeof ArmEdge>;
      const { container, unmount } = render(<svg><ArmEdge {...props} /></svg>);
      const d = container.querySelector("path#arm")!.getAttribute("d");
      unmount();
      return d;
    };
    expect(apex(true)).toBe(armPath(0, 0, 220, 220, -40 * apexSlant(0, 0, 220, 220)).path);
    expect(apex(false)).toBe(armPath(0, 0, 220, 220, -40).path);
  });

  it("measures the tag along its own curve: centred on B(t), bent with it, upright text", () => {
    const P = (x: number, y: number) => ({ x, y });
    expect(cubicLength(P(0, 0), P(100, 0), P(200, 0), P(300, 0))).toBeCloseTo(300, 6);
    expect(cubicLength(P(0, 0), P(100, 0), P(200, 0), P(300, 0), 0.5)).toBeCloseTo(150, 6);
    for (const [phase, lane] of [["request", 0], ["request", 1], ["response", 2]] as const) {
      const lift = armLift(lane);
      const g = cableTagGeometry(780, 120, 1000, 340, lift, phase, "arm-x", 120);
      const curve = armPath(780, 120, 1000, 340, phase === "response" ? lift : -lift);
      const [p0, p1, p2, p3] = curve.points;
      expect(g.d).toBe(curve.path); // drawn on the lane's own wire, left ➔ right
      expect(g.textPathId).toBe("arm-x");
      expect(g.textD).toBeUndefined();
      expect(g.length).toBeCloseTo(cubicLength(p0, p1, p2, p3), 9);
      expect(g.center).toBeCloseTo(cubicLength(p0, p1, p2, p3, TAG_APEX_T), 9);
      expect(g.end - g.start).toBeCloseTo(120, 9);
    }
    // a wire drawn right ➔ left gets a reversed twin, so the text still reads left to right
    const flipped = cableTagGeometry(1000, 0, 500, 0, 60, "request", "arm-y", 120);
    expect(flipped.textPathId).toBe("arm-y-tag");
    expect(flipped.textD).toMatch(/^M 500,0 C /);
    expect(flipped.d).toBe(flipped.textD);
    // a tag longer than a short wire is shortened to stay on it
    const short = cableTagGeometry(0, 0, 40, 0, 60, "request", "arm-z", 500);
    expect(short.start).toBeGreaterThanOrEqual(4);
    expect(short.end).toBeLessThanOrEqual(short.length - 4 + 1e-9);
  });

  it("renders one SVG cable tag per lane on a busy hop, its text on the lane's own path", () => {
    const arms = requestArms([request(1), request(2, { phase: "request" }), request(3)], layout).filter((a) => a.source === "gateway");
    expect(arms.map((a) => a.index)).toEqual([0, 1, 2]);
    const { container } = render(
      <svg>
        {arms.map((arm) => {
          const placement = cableTagPlacement(780, 200, 1000, 260, armLift(arm.index), arm.phase);
          const text = cableTagText(placement.arrow, "6.12s", "bonsai-2:27b", undefined, 360);
          return <CableTag key={arm.id} geometry={cableTagGeometry(780, 200, 1000, 260, armLift(arm.index), arm.phase, arm.id, text.width)} arrow={placement.arrow} color="#22d3ee" elapsed="6.12s" label={text.label} direction={arm.phase} title="" />;
        })}
      </svg>,
    );
    const tags = [...container.querySelectorAll<SVGGElement>("g.cable-tag")];
    expect(tags).toHaveLength(3);
    // no rigid HTML box: every part is a dash of the curve, the text bends along it
    expect(container.querySelector("div")).toBeNull();
    expect(tags.map((t) => t.querySelector("textPath")?.getAttribute("href"))).toEqual(arms.map((a) => `#${a.id}`));
    expect(new Set(tags.map((t) => t.querySelector(".cable-tag-sleeve")?.getAttribute("d"))).size).toBe(3); // each on its own curve
    // physical marker: opaque sleeve, two zip-tie clips (one dashed stroke) around the coloured plate
    const clipDash = tags[0].querySelector(".cable-tag-clip")!.getAttribute("stroke-dasharray")!.split(" ");
    expect(clipDash).toHaveLength(6);
    expect(clipDash[2]).toBe("5");
    expect(tags[0].querySelector(".cable-tag-plate")?.getAttribute("stroke")).toBe("#22d3ee");
    expect(tags[0].querySelector(".cable-tag-sleeve")?.getAttribute("stroke-dasharray")).toMatch(/^0 [\d.]+ [\d.]+ [\d.]+$/);
    expect(tags[0]).toHaveTextContent("⬅ 6.12s · bonsai-2:27b"); // r1 is streaming back
    expect(tags[1]).toHaveTextContent("➔ 6.12s · bonsai-2:27b"); // r2 is still a request
    // and the graph itself has no stacked badge any more
    render(<TopologyGraph {...base} inFlight={[request(1), request(2), request(3)]} />);
    expect(screen.queryByTestId("stream-stack")).toBeNull();
    expect(screen.queryByText(/active streams/)).toBeNull();
  });

  it("draws bare wires without cable tags when Show Cable Labels is off", () => {
    const edge = (showTags?: boolean) => {
      const props = { id: "arm", source: "a", target: "b", sourceX: 0, sourceY: 0, targetX: 400, targetY: 0, data: { lift: 40, lane: 0, phase: "request", requestLabel: "llama3", responseLabel: "llama3", elapsed: "1.0s", fallback: false, title: "", showTags } } as unknown as ComponentProps<typeof ArmEdge>;
      return render(<svg><ArmEdge {...props} /></svg>);
    };
    const shown = edge(undefined);
    expect(shown.getAllByTestId("request-arm-label")).toHaveLength(1);
    shown.unmount();
    const hidden = edge(false);
    expect(hidden.queryAllByTestId("request-arm-label")).toHaveLength(0);
    expect(hidden.getByTestId("request-arrowhead")).toBeInTheDocument();
  });

  it("caps the drawn lanes per hop and puts '+N more' on the outermost tag", () => {
    const many = Array.from({ length: 8 }, (_, i) => request(i + 1));
    const { arms, overflow } = capLanes(requestArms(many, layout));
    const server = arms.filter((a) => a.source === "gateway");
    expect(MAX_LANES_PER_HOP).toBe(5);
    expect(server.map((a) => a.index)).toEqual([0, 1, 2, 3, 4]);
    expect([...overflow.entries()].sort()).toEqual([["arm:r5:client", 3], ["arm:r5:server-1", 3]]);
    // a hop within the cap draws everything, no suffix
    expect(capLanes(requestArms(many.slice(0, 3), layout)).overflow.size).toBe(0);
    // "Max Connection Visuals" (Settings): exactly N curves, the rest on the outermost tag
    const two = capLanes(requestArms(many, layout), 2);
    expect(two.arms.filter((a) => a.source === "gateway").map((a) => a.index)).toEqual([0, 1]);
    expect([...two.overflow.entries()].sort()).toEqual([["arm:r2:client", 6], ["arm:r2:server-1", 6]]);
    const text = cableTagText("⬅", "12.4s", "m", 3, 200);
    const { container } = render(
      <svg>
        <CableTag geometry={cableTagGeometry(0, 0, 400, 0, armLift(4), "response", "arm", text.width)} arrow="⬅" color="#34d399" elapsed="12.4s" label={text.label} more={text.more} direction="response" title="" />
      </svg>,
    );
    expect(container.querySelector(".cable-tag")).toHaveTextContent("+3 more");
    // a long model name is cut with "…" so the tag never outgrows the gap
    const long = cableTagText("➔", "6.12s", "a-really-long-model-name-that-never-fits:70b-instruct", undefined, 240);
    expect(long.label.endsWith("…")).toBe(true);
    expect(long.width).toBeLessThanOrEqual(240);
  });
});

describe("timer smoothness", () => {
  it("ticks every 0.1 s and drops the hundredths from 10 s on", () => {
    expect(TICK_MS).toBe(100);
    expect(COARSE_ELAPSED_MS).toBe(10_000);
    expect(formatElapsed(2349)).toBe("2.34s");
    expect(formatElapsed(9999)).toBe("9.99s");
    expect(formatElapsed(10_000)).toBe("10.0s");
    expect(formatElapsed(12_460)).toBe("12.4s");
    expect(formatElapsed(65_900)).toBe("1m 5s");
    expect(formatElapsed(-5)).toBe("0.00s");
  });

  it("does not re-render an idle topology on every fast tick", () => {
    const idle = realtimeReducer(initialRealtimeState, { type: "tick", now: NOW });
    expect(realtimeReducer(idle, { type: "tick", now: NOW + TICK_MS })).toBe(idle);
    const busy = apply(idle, ev("REQUEST_STARTED", { request_id: "r1", api_key_id: null, user_id: null, model: "m" }));
    expect(realtimeReducer(busy, { type: "tick", now: NOW + TICK_MS }).now).toBe(NOW + TICK_MS);
  });
});

describe("Anonymous clients: a permanent card and a bucket of its own", () => {
  it("counts only real anonymous traffic, never a named user's request or one whose identity a kiosk hid", () => {
    expect(isAnonymousEvent(ev("REQUEST_STARTED", { anonymous: true, api_key_id: null, user_id: null }))).toBe(true);
    // kiosk privacy stripped the key and user: still not anonymous
    expect(isAnonymousEvent(ev("REQUEST_STARTED", { anonymous: false, api_key_id: null, user_id: null }))).toBe(false);
    // older gateways without the flag: no key and no user
    expect(isAnonymousEvent(ev("REQUEST_STARTED", { api_key_id: null, user_id: null }))).toBe(true);
    expect(isAnonymousEvent(ev("REQUEST_STARTED", { api_key_id: null, user_id: 3 }))).toBe(false);

    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { request_id: "a", anonymous: true, api_key_id: null, user_id: null, model: "m" }));
    state = apply(state, ev("REQUEST_STARTED", { request_id: "u", anonymous: false, api_key_id: 7, api_key: "k", user_id: 3, username: "alice", model: "m" }));
    state = apply(state, ev("REQUEST_STARTED", { request_id: "h", anonymous: false, api_key_id: null, user_id: null, model: "m" }));
    expect(state.anonymousRequests).toBe(1);
    expect(state.usersSeen[3].count).toBe(1);
    expect(inFlightList(state).find((r) => r.requestId === "a")?.anonymous).toBe(true);
    // the stats seed fills the bucket from the database and never shrinks it
    state = realtimeReducer(state, { type: "seed", stats: { requests_anonymous: 40 } as Stats });
    expect(state.anonymousRequests).toBe(40);
    state = realtimeReducer(state, { type: "seed", stats: { requests_anonymous: 2 } as Stats });
    expect(state.anonymousRequests).toBe(40);
    expect(state.usersSeen[3].count).toBe(1);
  });

  it("always shows the Anonymous clients card in the client column, with 0 requests and next to signed-in users", () => {
    const { unmount } = render(<TopologyGraph {...base} />);
    expect(screen.getByTestId("client-node-anonymous")).toHaveTextContent("Anonymous clients");
    expect(screen.getByTestId("client-node-anonymous")).toHaveTextContent("0");
    unmount();
    render(<TopologyGraph {...base} inFlight={[request(1, { userId: 3, username: "alice" })]} anonymousRequests={12} />);
    expect(screen.getByTestId("user-keys-node-alice")).toBeInTheDocument();
    expect(screen.getByTestId("client-node-anonymous")).toHaveTextContent("12");
  });

  it("keeps the card next to the aggregated Incoming Requests card when users and keys are hidden", () => {
    render(<TopologyGraph {...base} showUsers={false} anonymousRequests={3} />);
    expect(screen.getByText("Incoming Requests")).toBeInTheDocument();
    expect(screen.getByTestId("client-node-anonymous")).toHaveTextContent("3");
  });
});

describe("kiosk", () => {
  it("hides the zoom / pan buttons but keeps wheel zoom and drag pan", () => {
    const { container, unmount } = render(<TopologyGraph {...base} />);
    expect(container.querySelector(".react-flow__controls")).not.toBeNull();
    unmount();
    const kiosk = render(<TopologyGraph {...base} kiosk />);
    expect(kiosk.container.querySelector(".react-flow__controls")).toBeNull();
    const pane = kiosk.container.querySelector(".react-flow__pane");
    expect(pane).not.toBeNull();
    fireEvent.wheel(pane!, { deltaY: -100 }); // still wired to zoom: no crash, nothing to click
  });
});
