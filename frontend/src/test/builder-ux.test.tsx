import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { FlowCanvas } from "@/components/FlowCanvas";
import type { Backend } from "@/lib/api";
import { edgeKey, initialRealtimeState, realtimeReducer, type LiveEvent, type RealtimeState } from "@/lib/events";
import {
  applyLinks,
  disconnectEdge,
  flowFromRoute,
  layoutFlows,
  linkBlock,
  loadLinks,
  newFlow,
  newStep,
  nodeId,
  pinPositions,
  relink,
  rememberLinks,
  simulateFlow,
  syncLinked,
  unlinkRemoved,
  type Flow,
} from "@/lib/flow";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["m"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("kiosk lock screen", () => {
  it("stacks title, passcode dots and keypad in one centered card, with no passcode-less footer", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
        if (url.endsWith("/api/auth/setup-status")) return json({ needs_setup: false });
        if (url.endsWith("/api/auth/me")) return json({ id: 1, username: "admin", role: "admin", is_active: true });
        if (url.endsWith("/api/kiosk/status")) return json({ enabled: true, passcode_set: true, unlocked: false, gateway_name: "RMT Gateway" });
        return json([]);
      }),
    );
    render(
      <MemoryRouter initialEntries={["/kioskTopology"]}>
        <App />
      </MemoryRouter>,
    );
    const screenRoot = await screen.findByTestId("kiosk-unlock");
    const card = screenRoot.firstElementChild as HTMLElement;
    for (const cls of ["max-w-md", "mx-auto", "p-8", "flex", "flex-col", "items-center", "space-y-6", "bg-slate-900", "border-slate-800", "rounded-2xl", "shadow-2xl", "text-slate-100"]) expect(card.className).toContain(cls);
    expect(within(card).getByRole("heading")).toHaveTextContent("RMT Gateway · Kiosk");
    // the dots are their own row, above (never on top of) the keypad
    const dots = screen.getByTestId("kiosk-passcode-dots");
    const keypad = screen.getByRole("group", { name: "Keypad" });
    expect(dots.compareDocumentPosition(keypad) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(dots.className).not.toMatch(/absolute/);
    const filled = () => dots.querySelectorAll("span.bg-emerald-400").length;
    expect(dots.querySelectorAll("span.rounded-full")).toHaveLength(10);
    expect(within(keypad).getAllByRole("button").map((b) => b.getAttribute("aria-label") ?? b.textContent)).toEqual(["1", "2", "3", "4", "5", "6", "7", "8", "9", "Delete digit", "0", "Unlock kiosk"]);
    fireEvent.click(within(keypad).getByRole("button", { name: "4" }));
    fireEvent.click(within(keypad).getByRole("button", { name: "2" }));
    expect(filled()).toBe(2);
    expect(dots).toHaveTextContent("2 / 10");
    fireEvent.click(within(keypad).getByRole("button", { name: "Delete digit" }));
    expect(filled()).toBe(1);
    // even a signed-in admin has to enter the passcode: no "Enter Kiosk Lock" shortcut
    expect(screen.queryByRole("button", { name: "Enter Kiosk Lock" })).toBeNull();
  });
});

describe("visual builder palette", () => {
  it("scrolls inside its own column instead of growing past the canvas", () => {
    render(<FlowCanvas flows={[]} dirtyKeys={new Set()} activeKey={null} backends={[backend(1, "A")]} allModels={["m"]} savingKey={null} onChange={() => {}} onActivate={() => {}} onSave={() => {}} onDiscard={() => {}} onDelete={() => {}} onOpenBuilder={() => {}} />);
    const palette = screen.getByTestId("block-palette");
    expect(palette.className).toContain("overflow-y-auto");
    expect(palette.className).toContain("pr-2");
    expect(palette.className).toContain("lg:h-[calc(100vh-16rem)]");
    // the canvas is exactly as tall as the palette column: no empty gray box below it
    expect(screen.getByTestId("flow-canvas").className).toContain("h-[calc(100vh-16rem)]");
  });
});

describe("shared Route to Server blocks (several wires into one block)", () => {
  const ruleA = (): Flow => newFlow({ key: "A", routeId: 1, model: "alpha", primary: newStep({ key: "p", backend_id: 1, upstream_model: "m" }) });
  const ruleB = (): Flow => newFlow({ key: "B", routeId: 2, model: "beta" });
  const host = nodeId.step("A", "p");

  it("wires a second trigger into the same block without duplicating it", () => {
    const a = ruleA();
    const b = linkBlock(ruleB(), { handle: "trigger:out" }, a.primary!, host);
    expect(b.primary).toMatchObject({ backend_id: 1, upstream_model: "m", link: host });
    expect(linkBlock(b, { handle: "trigger:out" }, a.primary!, host)).toBe(b); // already wired into it
    const laid = layoutFlows([a, b]);
    expect(laid.nodes.filter((n) => n.type === "server").map((n) => n.id)).toEqual([host]);
    const into = laid.edges.filter((e) => e.target === host);
    expect(into.map((e) => e.source).sort()).toEqual([nodeId.trigger("A"), nodeId.trigger("B")]);
    expect(new Set(laid.edges.map((e) => e.id)).size).toBe(laid.edges.length); // every wire keeps a unique id
    // a timeout's "If No Response" port or a backup port can be wired into the shared block as well
    const c = newFlow({ key: "C", routeId: 3, model: "gamma", primary: newStep({ key: "c1", backend_id: 2 }) });
    const withBackup = linkBlock(c, { handle: "server:unavailable", stepKey: "c1" }, a.primary!, host);
    expect(withBackup.fallback?.link).toBe(host);
    expect(layoutFlows([a, b, withBackup]).edges.filter((e) => e.target === host)).toHaveLength(3);
  });

  it("keeps every rule wired into the block in sync, and removes their wires with the block", () => {
    const a = ruleA();
    const b = linkBlock(ruleB(), { handle: "trigger:out" }, a.primary!, host);
    const moved = { ...a.primary!, backend_id: 2, wake: true };
    expect(syncLinked(b, host, moved)?.primary).toMatchObject({ backend_id: 2, wake: true, link: host });
    expect(syncLinked(b, host, a.primary!)).toBeNull(); // nothing changed
    expect(unlinkRemoved(b, host)?.primary).toBeNull();
    // deleting only B's wire leaves no stray block behind
    expect(disconnectEdge(b, "trigger->primary").loose).toEqual([]);
  });

  it("comes back after a reload and follows a saved draft's new node ids", () => {
    const a = ruleA();
    const draft = linkBlock(newFlow({ key: "draft", model: "beta" }), { handle: "trigger:out" }, a.primary!, host);
    const saved = flowFromRoute({ id: 2, public_model_name: "beta", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "m", fallback_backend_id: null, fallback_upstream_model: null, offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [], race_strategy: "complete", timeout_seconds: null, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "" });
    const renamed = rememberLinks(draft, saved);
    expect(loadLinks()).toEqual({ [nodeId.step("route-2", "r2-primary")]: host });
    expect(renamed).toEqual({ [nodeId.step("draft", draft.primary!.key)]: nodeId.step("route-2", "r2-primary") });
    const [, reloaded] = applyLinks([a, saved], loadLinks());
    expect(reloaded.primary?.link).toBe(host);
    // a link to a server the host no longer runs is ignored
    expect(applyLinks([{ ...a, primary: { ...a.primary!, backend_id: 9 } }, saved], loadLinks())[1].primary?.link).toBeUndefined();
    // a draft wired into the block that was just saved follows it
    const follower = newFlow({ key: "F", model: "x", primary: newStep({ key: "q", backend_id: 1, link: nodeId.step("draft", draft.primary!.key) }) });
    expect(relink(follower, renamed)?.primary?.link).toBe(nodeId.step("route-2", "r2-primary"));
  });
});

describe("dragging blocks", () => {
  it("moves only the dragged block: every other block keeps its spot, with unique ids and no snapping", () => {
    const flows = [
      newFlow({ key: "A", model: "a", primary: newStep({ key: "a1", backend_id: 1 }), fallback: newStep({ key: "a2", backend_id: 2 }) }),
      newFlow({ key: "B", model: "b", primary: newStep({ key: "b1", backend_id: 1 }) }),
    ];
    const before = layoutFlows(flows).nodes;
    expect(new Set(before.map((n) => n.id)).size).toBe(before.length);
    const dragged = { id: nodeId.step("A", "a1"), position: { x: 1500, y: 1210 } };
    // drop it right on top of another block: it stays there (no collision re-snapping or clamping)
    const onto = { id: nodeId.step("B", "b1"), position: before.find((n) => n.id === nodeId.step("B", "b1"))!.position };
    const positions = pinPositions({}, before, [dragged, { ...dragged, id: nodeId.step("A", "a2"), position: onto.position }]);
    const after = new Map(layoutFlows(flows, positions).nodes.map((n) => [n.id, n.position]));
    expect(after.get(dragged.id)).toEqual(dragged.position);
    expect(after.get(nodeId.step("A", "a2"))).toEqual(onto.position);
    for (const n of before) if (n.id !== dragged.id && n.id !== nodeId.step("A", "a2")) expect(after.get(n.id)).toEqual(n.position);
  });
});

describe("live animation ends with the request", () => {
  const NOW = 1_700_000_000_000;
  const ev = (type: string, payload: Record<string, unknown> = {}): LiveEvent => ({ type, ts: NOW / 1000, request_id: "r1", ...payload });
  const apply = (state: RealtimeState, event: LiveEvent) => realtimeReducer(state, { type: "event", event, now: NOW });

  it("darkens every glow of a race the moment its stream finishes", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { model: "m" }));
    state = apply(state, ev("RACE_STARTED", { candidates: [{ backend_id: 1 }, { backend_id: 2 }] }));
    state = apply(state, ev("RACE_WINNER", { backend_id: 1, ttft_ms: 40 }));
    state = apply(state, ev("RACE_CANCELLED", { backend_ids: [2] }));
    state = apply(state, ev("STREAM_STARTED", { backend_id: 1, routing_mode: "race" }));
    expect(state.edges[edgeKey(2)].kind).toBe("cancelled");
    state = apply(state, ev("STREAM_FINISHED", { backend_id: 1 }));
    expect(state.edges).toEqual({}); // winner, loser and client wires: all dark at once, no TTL tail
  });

  it("darkens a fallback path on REQUEST_COMPLETED, but keeps a wire another request still uses", () => {
    let state = apply(initialRealtimeState, ev("REQUEST_STARTED", { model: "m" }));
    state = apply(state, ev("STREAM_STARTED", { request_id: "other", backend_id: 2 }));
    state = apply(state, ev("ROUTE_DECISION", { backend_id: 1 }));
    state = apply(state, ev("FALLBACK", { backend_id: 2 }));
    state = apply(state, ev("ROUTE_DECISION", { backend_id: 2, routing_mode: "fallback" }));
    state = apply(state, ev("REQUEST_COMPLETED", { backend_id: 2, status_code: 200 }));
    expect(state.inFlight.r1).toBeUndefined();
    expect(state.edges[edgeKey(1)]).toBeUndefined();
    expect(state.edges[edgeKey(2)]).toBeDefined(); // the other stream is still on it
    state = apply(state, ev("STREAM_FINISHED", { request_id: "other", backend_id: 2 }));
    expect(state.edges).toEqual({});
  });

  it("stops the simulator's moving dots on STREAM_FINISHED, even if more events follow", () => {
    const flow = newFlow({ key: "f", model: "m", primary: newStep({ key: "p", backend_id: 1 }) });
    const started = [{ type: "REQUEST_STARTED" }, { type: "ROUTE_DECISION", backend_id: 1 }, { type: "STREAM_STARTED", backend_id: 1 }];
    expect(simulateFlow(flow, started).live).toBe(true);
    const finished = simulateFlow(flow, [...started, { type: "STREAM_FINISHED", backend_id: 1 }, { type: "ROUTE_DECISION", backend_id: 1 }]);
    expect(finished.live).toBe(false);
    expect(new Set([...Object.values(finished.nodes), ...Object.values(finished.edges)])).toEqual(new Set(["done"]));
    const failed = simulateFlow(flow, [...started, { type: "REQUEST_FAILED" }]);
    expect(new Set(Object.values(failed.nodes))).toEqual(new Set(["failed"]));
  });
});
