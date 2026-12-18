import { render } from "@testing-library/react";
import { type Node, type Rect } from "@xyflow/react";
import { describe, expect, it } from "vitest";
import { anonymousCardHeight, armExtents, BACKEND_CARD_WIDTH, balanceLayout, COL, DRAG_PIN_DISTANCE, frameBounds, GATEWAY_CARD_WIDTH, GATEWAY_SHIFT_STEP, HOP_STRETCH_PER_LANE, INGRESS_CARD_HEIGHT, isRealDrag, isValidRect, layoutFrame, MAX_HOP_STRETCH, mergeTopologyNodes, TopologyGraph, USER_CARD_WIDTH, type ArmSpan, type BalanceFrame, type HopLoad, type TopologyGraphProps } from "@/components/TopologyGraph";
import { armLiftFor, type BackendLive, type InFlightStream } from "@/lib/events";

const server = (id: number): BackendLive => ({ id, name: `S${id}`, provider_type: "ollama" as const, status: "ONLINE", latency_ms: 1, wol_enabled: false, mac_address: null });
const base: TopologyGraphProps = {
  backends: [server(1), server(2), server(3)], modelsByBackend: {}, totalModels: 0, edges: {}, inFlight: [], now: 5000, activeStreams: 0,
  rpm: 0, totalRequests: 0, totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {},
  anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null,
};
const queued = (n: number, backend: number): InFlightStream => ({ requestId: `r${n}`, backendId: null, backendIds: [backend], model: "llama3", upstreamModel: "llama3", phase: "request", routingMode: "primary", apiKeyId: null, apiKeyName: null, userId: null, username: null, anonymous: true, startedAt: 1000, lastActivity: 1000 });
/** Requests on one hop that slide its column out by the full MAX_HOP_STRETCH. */
const FULL = Math.ceil(MAX_HOP_STRETCH / HOP_STRETCH_PER_LANE) + 1;
const fullQueued = (backend: number) => Array.from({ length: FULL }, (_, i) => queued(i, backend));

/** Rendered node positions (React Flow's transform on each node), by node id. */
function positions(props: TopologyGraphProps): Record<string, { x: number; y: number }> {
  const { container, unmount } = render(<TopologyGraph {...props} />);
  const out: Record<string, { x: number; y: number }> = {};
  for (const node of container.querySelectorAll<HTMLElement>(".react-flow__node")) {
    const [, x, y] = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/.exec(node.style.transform) ?? [];
    out[node.getAttribute("data-id") ?? ""] = { x: Number(x), y: Number(y) };
  }
  unmount();
  return out;
}

const frame: BalanceFrame = { showTags: true, top: -260, bottom: 1380, gatewayTop: 325, gatewayBottom: 795 };
/** gateway (centre 560) ➔ the top server (centre 0): a steep hop */
const steep = (requests: number, lift = armLiftFor(requests - 1, true)): HopLoad => ({ side: "backend", sourceY: 560, targetY: 0, up: lift, down: 0, requests });

describe("balanceLayout: the layout makes room for the arms in flight", () => {
  it("leaves an idle layout exactly where it is", () => {
    expect(balanceLayout([], frame)).toEqual({ gatewayDy: 0, clientShiftX: 0, backendShiftX: 0 });
    expect(balanceLayout([], { ...frame, showTags: false })).toEqual({ gatewayDy: 0, clientShiftX: 0, backendShiftX: 0 });
  });

  it("slides a busy side's column outward per request beyond the first, never past MAX_HOP_STRETCH", () => {
    // wide enough to fill an ultrawide canvas: 120px per request, up to 1500px per side (reached at 14 requests)
    expect({ perRequest: HOP_STRETCH_PER_LANE, cap: MAX_HOP_STRETCH, full: FULL }).toEqual({ perRequest: 120, cap: 1500, full: 14 });
    expect(balanceLayout([steep(1)], frame)).toMatchObject({ clientShiftX: 0, backendShiftX: 0 });
    expect(balanceLayout([steep(2)], frame)).toMatchObject({ clientShiftX: 0, backendShiftX: HOP_STRETCH_PER_LANE });
    // just below the cap, then at it
    expect(balanceLayout([steep(FULL - 1)], frame)).toMatchObject({ clientShiftX: 0, backendShiftX: (FULL - 2) * HOP_STRETCH_PER_LANE });
    for (const hops of [[steep(FULL)], [steep(FULL + 6)], [{ ...steep(FULL), targetY: -2000 }], [steep(3), steep(FULL)]]) expect(balanceLayout(hops, frame)).toMatchObject({ clientShiftX: 0, backendShiftX: MAX_HOP_STRETCH });
    // the client column slides left, by its own busiest hop
    const client = (requests: number): HopLoad => ({ side: "client", sourceY: 0, targetY: 560, up: armLiftFor(requests - 1, true), down: 0, requests });
    expect(balanceLayout([client(3)], frame)).toMatchObject({ clientShiftX: -2 * HOP_STRETCH_PER_LANE, backendShiftX: 0 });
    expect(balanceLayout([client(2), steep(4)], frame)).toMatchObject({ clientShiftX: -HOP_STRETCH_PER_LANE, backendShiftX: 3 * HOP_STRETCH_PER_LANE });
  });

  it("moves the gateway down under a queued stack that towers over the columns, never out of their span", () => {
    // gateway ➔ a server level with the top of the columns: queued arcs bow up over everything
    const tower: HopLoad = { side: "backend", sourceY: 300, targetY: 0, up: 400, down: 0, requests: 5 };
    const bare = { ...frame, showTags: false, top: -260, bottom: 760, gatewayTop: 65, gatewayBottom: 535 };
    const { gatewayDy } = balanceLayout([tower], bare);
    expect(gatewayDy).toBeGreaterThan(0);
    expect(gatewayDy % GATEWAY_SHIFT_STEP).toBe(0);
    expect(bare.gatewayBottom + gatewayDy).toBeLessThanOrEqual(bare.bottom);
    // a response stack below pulls it the other way
    const below: HopLoad = { side: "backend", sourceY: 300, targetY: 500, up: 0, down: 400, requests: 5 };
    expect(balanceLayout([below], bare).gatewayDy).toBeLessThan(0);
  });

  it("moves the gateway away from a tagged queued stack on a steep hop: the wide hop is nearly level, lowering the overhang is shorter", () => {
    for (const requests of [10, FULL]) {
      const { gatewayDy } = balanceLayout([steep(requests)], frame);
      expect(gatewayDy).toBeGreaterThan(0);
      expect(gatewayDy % GATEWAY_SHIFT_STEP).toBe(0);
      expect(frame.gatewayBottom + gatewayDy).toBeLessThanOrEqual(frame.bottom);
    }
  });

  it("respects nodes dragged by hand: a dragged gateway stays put (the columns still slide out), a dragged node keeps its drop spot", () => {
    expect(balanceLayout([steep(FULL)], { ...frame, gatewayPinned: true })).toEqual({ gatewayDy: 0, clientShiftX: 0, backendShiftX: MAX_HOP_STRETCH });
    // the merge keeps a dragged node where it was dropped while the others take the rebalanced layout
    const node = (id: string, x: number, y: number) => ({ id, position: { x, y }, data: {} });
    const merged = mergeTopologyNodes([node("gateway", 900, 33), node("backend-1", 1690, 0)], [node("gateway", 840, 145), node("backend-1", 1690, 40)], new Set(["gateway"]));
    expect(merged.map((n) => n.position)).toEqual([{ x: 900, y: 33 }, { x: 1690, y: 40 }]);
    // a node under the pointer stays there, pinned or not, until it is dropped
    const held = mergeTopologyNodes<Node>([{ ...node("backend-1", 1700, 40), dragging: true }], [node("backend-1", 1690, 0)]);
    expect(held[0].position).toEqual({ x: 1700, y: 40 });
  });
});

describe("TopologyGraph rebalances its nodes while arms scale", () => {
  it("keeps the idle layout on its columns", () => {
    const idle = positions(base);
    expect(idle.ingress.x).toBe(COL.clients);
    expect(idle.gateway.x).toBe(COL.gateway);
    expect(idle["backend-1"].x).toBe(COL.backends);
  });

  it("puts the gateway in the exact centre between the client and server columns", () => {
    const clientGap = COL.gateway - (COL.clients + USER_CARD_WIDTH);
    const backendGap = COL.backends - (COL.gateway + GATEWAY_CARD_WIDTH);
    expect(clientGap).toBe(backendGap);
    // 1000px per hop: the resting graph is already wide enough for 16:9 to 32:9 walls
    expect(clientGap).toBe(1000);
    expect(COL).toEqual({ clients: 40, gateway: 1440, backends: 2890 });
  });

  it("pins a node only after a real drag, never after a jittery click", () => {
    const spot = { x: COL.backends, y: 40 };
    expect(isRealDrag({ x: spot.x + 1, y: spot.y }, spot)).toBe(false);
    expect(isRealDrag({ x: spot.x + 3, y: spot.y + 4 }, spot)).toBe(false);
    expect(isRealDrag({ x: spot.x + DRAG_PIN_DISTANCE, y: spot.y }, spot)).toBe(true);
    expect(isRealDrag({ x: spot.x + 300, y: spot.y - 90 }, spot)).toBe(true);
  });

  for (const [label, props] of [["kiosk, bare wires", { ...base, kiosk: true, showTags: false, maxLanes: 10 }], ["kiosk, tags", { ...base, kiosk: true, showTags: true, maxLanes: 10 }], ["dashboard, tags", { ...base, showTags: true, maxLanes: 10 }]] as const) {
    it(`${label}: queued lanes slide the outer columns outward, capped at MAX_HOP_STRETCH, rows unchanged`, () => {
      const idle = positions(props);
      for (const target of [1, 2]) {
        for (const [lanes, stretch] of [[2, HOP_STRETCH_PER_LANE], [FULL, MAX_HOP_STRETCH]] as const) {
          const busy = positions({ ...props, inFlight: Array.from({ length: lanes }, (_, i) => queued(i, target)) });
          // whole columns move together, sideways only
          for (const id of ["ingress", "anonymous"]) expect(busy[id]).toEqual({ x: COL.clients - stretch, y: idle[id].y });
          for (const id of ["backend-1", "backend-2", "backend-3"]) expect(busy[id]).toEqual({ x: COL.backends + stretch, y: idle[id].y });
          expect(busy.gateway.x).toBe(COL.gateway);
        }
      }
    });
  }

  it("tags shown: a queued stack on the top server pushes the gateway down, away from the overhang, while the columns slide out", () => {
    const idle = positions({ ...base, showTags: true, maxLanes: 10 });
    const busy = positions({ ...base, showTags: true, maxLanes: 10, inFlight: fullQueued(1) });
    expect(busy.gateway.y).toBeGreaterThan(idle.gateway.y);
    // never out of the columns' span: the 470px gateway card ends above the lowest 520px server card's bottom
    expect(busy.gateway.y + 470).toBeLessThanOrEqual(idle["backend-3"].y + 520);
    // both shifts in one layout: the gateway keeps its x, the outer columns move out
    expect(busy.gateway.x).toBe(COL.gateway);
    expect(busy.anonymous.x).toBe(COL.clients - MAX_HOP_STRETCH);
    expect(busy["backend-1"].x).toBe(COL.backends + MAX_HOP_STRETCH);
  });

  it("counts every request on a hop, the +N more beyond the drawn lanes included", () => {
    // the default Max Connection Visuals draws 5 lanes per hop
    const five = positions({ ...base, inFlight: Array.from({ length: 5 }, (_, i) => queued(i, 1)) });
    expect(five.anonymous.x).toBe(COL.clients - 4 * HOP_STRETCH_PER_LANE);
    expect(five["backend-1"].x).toBe(COL.backends + 4 * HOP_STRETCH_PER_LANE);
    // FULL requests, still 5 lanes drawn: the full spread
    const full = positions({ ...base, inFlight: fullQueued(1) });
    expect(full.anonymous.x).toBe(COL.clients - MAX_HOP_STRETCH);
    for (const id of ["backend-1", "backend-2", "backend-3"]) expect(full[id].x).toBe(COL.backends + MAX_HOP_STRETCH);
  });
});

describe("kiosk framing", () => {
  // the laid-out card sizes (ingress, anonymous, gateway, backend)
  const size: Record<string, { width: number; height: number }> = {
    ingress: { width: 400, height: INGRESS_CARD_HEIGHT }, anonymous: { width: 400, height: anonymousCardHeight(false) }, gateway: { width: 450, height: 470 },
    "backend-1": { width: 500, height: 520 }, "backend-2": { width: 500, height: 520 }, "backend-3": { width: 500, height: 520 },
  };
  const contains = (outer: Rect, inner: Rect) => {
    expect(outer.x).toBeLessThanOrEqual(inner.x + 1e-6);
    expect(outer.y).toBeLessThanOrEqual(inner.y + 1e-6);
    expect(outer.x + outer.width).toBeGreaterThanOrEqual(inner.x + inner.width - 1e-6);
    expect(outer.y + outer.height).toBeGreaterThanOrEqual(inner.y + inner.height - 1e-6);
  };

  for (const showTags of [true, false]) {
    it(`frames every card's bottom and every arc with the gateway shifted (tags ${showTags ? "on" : "off"})`, () => {
      const at = positions({ ...base, kiosk: true, showTags, maxLanes: 10, inFlight: fullQueued(3) });
      const rectOf = (id: string): Rect | undefined => (at[id] ? { ...at[id], ...size[id] } : undefined);
      const arms: ArmSpan[] = Array.from({ length: 10 }, (_, i) => [
        { source: "anonymous", target: "gateway", lift: armLiftFor(i, showTags, 10, true), showTags, phase: "response" as const },
        { source: "gateway", target: "backend-3", lift: armLiftFor(i, showTags, 10, true), showTags, phase: "response" as const },
      ]).flat();
      const bounds = frameBounds(Object.keys(at), rectOf, arms)!;
      for (const id of Object.keys(at)) contains(bounds, rectOf(id)!);
      contains(bounds, armExtents(arms, rectOf)!);
      // the lowest card's bottom edge is in the frame
      expect(bounds.y + bounds.height).toBeGreaterThanOrEqual(Math.max(...Object.keys(at).map((id) => at[id].y + size[id].height)));
    });
  }

  it("frames a card whose size the caller reports from layout, not a zero-height measurement", () => {
    const rects: Record<string, Rect> = { a: { x: 0, y: 0, width: 400, height: 300 }, b: { x: 900, y: 600, width: 500, height: 520 } };
    const bounds = frameBounds(["a", "b", "gone"], (id) => rects[id], [])!;
    // exactly the nodes' span, down to the lowest card's bottom edge
    expect(bounds).toEqual({ x: 0, y: 0, width: 1400, height: 1120 });
    expect(frameBounds([], () => undefined, [])).toBeNull();
  });

  it("spans the nodes where the layout put them: slid-out columns widen it, a server's right edge is never cropped", () => {
    const rects: Record<string, Rect> = {
      anonymous: { x: COL.clients - MAX_HOP_STRETCH, y: 0, width: USER_CARD_WIDTH, height: 130 },
      gateway: { x: COL.gateway, y: 100, width: GATEWAY_CARD_WIDTH, height: 470 },
      // not measured yet and no laid-out size: the frame still reaches the card's right edge
      "backend-1": { x: COL.backends + MAX_HOP_STRETCH, y: 0, width: 0, height: 520 },
    };
    const ids = Object.keys(rects);
    expect(frameBounds(ids, (id) => rects[id], [])).toEqual({ x: COL.clients - MAX_HOP_STRETCH, y: 0, width: COL.backends + BACKEND_CARD_WIDTH - COL.clients + 2 * MAX_HOP_STRETCH, height: 570 });
    // no static column span: the gateway alone is framed alone
    expect(frameBounds(["gateway"], (id) => rects[id], [])).toEqual(rects.gateway);
    rects.dragged = { x: COL.backends + MAX_HOP_STRETCH + 400, y: -50, width: BACKEND_CARD_WIDTH, height: 520 };
    const wide = frameBounds([...ids, "dragged"], (id) => rects[id], [])!;
    expect(wide.x + wide.width).toBe(COL.backends + MAX_HOP_STRETCH + 400 + BACKEND_CARD_WIDTH);
    expect(wide.y).toBe(-50);
  });

  it("ignores NaN, Infinity and negative sizes instead of handing the camera a broken frame", () => {
    const rects: Record<string, Rect> = {
      a: { x: COL.clients, y: 0, width: 400, height: 300 },
      nan: { x: Number.NaN, y: 0, width: 400, height: 300 },
      inf: { x: 0, y: -Infinity, width: 400, height: 300 },
      negative: { x: 0, y: 0, width: -10, height: 300 },
    };
    const arms: ArmSpan[] = [{ source: "nan", target: "a", lift: 60 }];
    const bounds = frameBounds(Object.keys(rects), (id) => rects[id], arms)!;
    expect(bounds).toEqual({ x: COL.clients, y: 0, width: 400, height: 300 });
    expect(isValidRect(bounds)).toBe(true);
    expect(frameBounds(["nan", "inf"], (id) => rects[id], [])).toBeNull();
  });

  it("accepts only finite rects with a positive size", () => {
    expect(isValidRect({ x: 0, y: 0, width: 10, height: 10 })).toBe(true);
    expect(isValidRect({ x: -40, y: -900, width: 2150, height: 1 })).toBe(true);
    for (const bad of [null, undefined, { x: 0, y: 0, width: 0, height: 10 }, { x: 0, y: 0, width: 10, height: 0 }, { x: Number.NaN, y: 0, width: 10, height: 10 }, { x: 0, y: 0, width: Infinity, height: 10 }]) {
      expect(isValidRect(bad)).toBe(false);
    }
  });
});

describe("layoutFrame: the camera frames the layout of the render it runs in", () => {
  const node = (id: string, y: number, measured?: { width: number; height: number }): Node => ({ id, position: { x: id === "gateway" ? COL.gateway : COL.clients, y }, data: {}, ...(measured ? { measured } : {}) });
  const sizes = new Map([["client", { width: USER_CARD_WIDTH, height: 130 }], ["gateway", { width: GATEWAY_CARD_WIDTH, height: 470 }]]);
  const arms: ArmSpan[] = [{ source: "client", target: "gateway", lift: 300, showTags: true, phase: "request" }];

  it("frames a first burst's arcs around this render's positions, not the ones React Flow still holds", () => {
    // the burst moved the gateway down 200px; React Flow's copy of the nodes is merged one commit later
    const layout = [node("client", 0), node("gateway", 200)];
    const stale = [node("client", 0), node("gateway", 0)];
    const rectOf = (id: string): Rect => ({ ...layout.find((n) => n.id === id)!.position, ...sizes.get(id)! });
    expect(layoutFrame(layout, stale, sizes, arms)).toEqual(frameBounds(["client", "gateway"], rectOf, arms));
    expect(layoutFrame(layout, stale, sizes, arms)).not.toEqual(layoutFrame(stale, stale, sizes, arms));
  });

  it("takes only the measured size from React Flow's nodes (never below the laid-out size) and a pinned node where it was dropped", () => {
    const layout = [node("client", 0), node("gateway", 200)];
    const shown = [node("client", 999, { width: USER_CARD_WIDTH, height: 800 }), node("gateway", 999, { width: 10, height: 10 })];
    expect(layoutFrame(layout, shown, sizes, [])).toMatchObject({ y: 0, height: 800 }); // the client measured taller
    const pinned = layoutFrame([node("client", 0), node("gateway", 200)], [], sizes, [], new Map([["gateway", { x: COL.gateway, y: 1000 }]]))!;
    expect(pinned.y + pinned.height).toBe(1000 + 470);
  });
});
