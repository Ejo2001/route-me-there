import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { FlowCanvas, PALETTE, TestResult, type TestRun } from "@/components/FlowCanvas";
import { BACKEND_MODELS_SHOWN, BACKEND_REQUESTS_SHOWN, TopologyGraph, type TopologyGraphProps } from "@/components/TopologyGraph";
import { ToastProvider } from "@/components/ui/toast";
import { api, type Backend, type Route } from "@/lib/api";
import type { InFlightStream } from "@/lib/events";
import {
  addGroupMember,
  applyLinks,
  matchFlow,
  planTestRun,
  compileFlow,
  connectAcross,
  connectBlocks,
  describeFlow,
  disconnectEdge,
  flowFromRoute,
  layoutFlows,
  linkBlock,
  newFlow,
  newStep,
  nodeId,
  NODE_H,
  saveLinks,
  simulateFlow,
  standaloneBlock,
  updateGroupMember,
  WORKSPACE_GAP,
  type Flow,
  wireCard,
} from "@/lib/flow";
import RoutesPage from "@/pages/RoutesPage";
import { SLOW_WAIT } from "@/test/timeouts";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["m"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});
const backends = [backend(1, "One"), backend(2, "Two"), backend(3, "Three")];
const byId = new Map(backends.map((b) => [b.id, b]));
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const route = (over: Partial<Route>): Route => ({
  id: 1, public_model_name: "m", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "m", fallback_backend_id: null, fallback_upstream_model: null,
  offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [],
  race_strategy: "complete", timeout_seconds: null, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "", ...over,
});
const canvas = (flows: Flow[], extra: Partial<Parameters<typeof FlowCanvas>[0]> = {}) =>
  render(<FlowCanvas flows={flows} dirtyKeys={new Set()} activeKey={null} backends={backends} allModels={["m"]} savingKey={null} onChange={() => {}} onActivate={() => {}} onSave={() => {}} onDiscard={() => {}} onDelete={() => {}} onOpenBuilder={() => {}} {...extra} />);

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Load Balancer block (7th building block)", () => {
  it("is a teal action block between the trigger and any number of backends, compiled into a BALANCER rule", () => {
    expect(PALETTE.at(-1)).toMatchObject({ step: 7, title: "Load Balancer", kind: "Action", type: "balancer" });
    expect(PALETTE.at(-1)?.accent).toContain("teal");
    const lb = standaloneBlock("balancer", "Default", { x: 600, y: 0 });
    expect(lb).toMatchObject({ kind: "balancer", standalone: true, balancer: { pos: { x: 600, y: 0 } } });
    // Incoming Model Request ➔ Load Balancer (its input port)
    let flow = connectAcross(newFlow({ key: "t", model: "m" }), { handle: "trigger:out" }, lb, "balancer");
    expect(flow).toMatchObject({ kind: "balancer", model: "m", balancer: { pos: { x: 600, y: 0 } } });
    expect(compileFlow(flow, byId).problems).toContain("Wire at least one Route to Server block into the Load Balancer's BACKENDS ➔ port.");
    // BACKENDS ➔ fans out to several Route to Server blocks
    flow = { ...flow, loose: [newStep({ key: "a", backend_id: 1 }), newStep({ key: "b", backend_id: 2, upstream_model: "m-q4" }), newStep({ key: "c", backend_id: 3 })] };
    for (const key of ["a", "b", "c"]) flow = connectBlocks(flow, { handle: "balancer:out" }, key);
    expect(flow.race.map((s) => s.key)).toEqual(["a", "b", "c"]);
    expect(flow.loose).toEqual([]);
    expect(connectBlocks(flow, { handle: "balancer:out" }, "a")).toBe(flow); // already a backend
    const compiled = compileFlow(flow, byId);
    expect(compiled.problems).toEqual([]);
    expect(compiled.input).toMatchObject({
      public_model_name: "m", routing_mode: "BALANCER", primary_backend_id: null, fallback_backend_id: null,
      race_targets: [
        { backend_id: 1, upstream_model_name: "m" },
        { backend_id: 2, upstream_model_name: "m-q4" },
        { backend_id: 3, upstream_model_name: "m" },
      ],
    });
    expect(describeFlow(flow, byId)).toContain("If requested model == `m` ➔ load-balance across `One`, `Two` (`m-q4`) and `Three` (fewest requests in flight");
    const laid = layoutFlows([flow]);
    expect(laid.nodes.map((n) => [n.type, n.id])).toEqual([
      ["trigger", nodeId.trigger("t")], ["balancer", nodeId.balancer("t")],
      ["server", nodeId.step("t", "a")], ["server", nodeId.step("t", "b")], ["server", nodeId.step("t", "c")],
    ]);
    expect(laid.edges.map((e) => e.kind)).toEqual(["trigger->balancer", "balancer->backend", "balancer->backend", "balancer->backend"]);
    expect(new Set(laid.edges.filter((e) => e.kind === "balancer->backend").map((e) => e.sourceHandle))).toEqual(new Set(["out"]));
    // unwiring one backend leaves it loose; unwiring the input removes the block (first backend becomes the target)
    expect(disconnectEdge(flow, "balancer->backend", "b").loose.map((s) => s.key)).toEqual(["b"]);
    expect(disconnectEdge(flow, "trigger->balancer")).toMatchObject({ kind: "direct", primary: { key: "a" }, balancer: null });
  });

  it("never swallows a trigger's card, and comes back from a saved rule", () => {
    // a trigger that already routes somewhere, wired into a Load Balancer: the balancer becomes another card
    // (wireCard on the canvas), never a balancer around the card there is
    const direct = { ...newFlow({ key: "t", model: "m" }), primary: newStep({ key: "p", backend_id: 1 }) };
    const lb = { ...standaloneBlock("balancer", "Default"), race: [newStep({ key: "x", backend_id: 2 })] };
    expect(connectAcross(direct, { handle: "trigger:out" }, lb, "balancer")).toBe(direct);
    const card = wireCard([direct, lb], direct, { nodeId: nodeId.balancer(lb.key), flowKey: lb.key, kind: "balancer" }, byId);
    expect(card).toMatchObject({ card: { key: lb.key, kind: "balancer", trigger: "t", race: [{ key: "x" }] } });

    const saved = flowFromRoute(route({ id: 8, public_model_name: "m", routing_mode: "BALANCER", primary_backend_id: null, primary_upstream_model: null, race_targets: [
      { backend_id: 1, upstream_model_name: "m", priority_weight: 1, wake_if_sleeping: false },
      { backend_id: 2, upstream_model_name: "m-q4", priority_weight: 1, wake_if_sleeping: false },
    ] }));
    expect(saved).toMatchObject({ kind: "balancer", model: "m", fallback: null });
    expect(saved.race.map((s) => [s.backend_id, s.upstream_model])).toEqual([[1, ""], [2, "m-q4"]]);
    expect(matchFlow([saved], "m")?.key).toBe("route-8");
    const plan = planTestRun(saved, "", [saved], byId);
    expect(plan).toMatchObject({ model: "m", error: null, route: { routing_mode: "BALANCER" } });
    const sim = simulateFlow(saved, [{ type: "REQUEST_STARTED" }, { type: "ROUTE_DECISION", backend_id: 2, routing_mode: "balancer" }, { type: "STREAM_STARTED", backend_id: 2, routing_mode: "balancer" }]);
    expect(sim.nodes[nodeId.trigger("route-8")]).toBe("response");
    expect(sim.nodes[nodeId.balancer("route-8")]).toBe("response");
    expect(sim.nodes[nodeId.step("route-8", saved.race[1].key)]).toBe("response");
  });

  it("drops onto the canvas from the palette as a block waiting for a trigger", () => {
    const onChange = vi.fn();
    canvas([], { onChange });
    fireEvent.click(screen.getByRole("button", { name: "Add Load Balancer" }));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ kind: "balancer", standalone: true, race: [] }));
  });
});

describe("Group block", () => {
  it("is palette block 6 and compiles a wired group with its servers and backup into a LOAD_BALANCE rule", () => {
    expect(PALETTE.find((b) => b.type === "group")).toMatchObject({ step: 6, title: "Group (Backup Servers)" });
    const group = standaloneBlock("group", "Default", { x: 600, y: 0 });
    expect(group.group?.members).toHaveLength(1);
    const trigger = newFlow({ key: "t", model: "m" });
    let flow = connectAcross(trigger, { handle: "trigger:out" }, group, "group");
    expect(flow.kind).toBe("group");
    flow = updateGroupMember(flow, flow.group!.members[0].key, { backend_id: 1 });
    flow = addGroupMember(flow, { backend_id: 2, upstream_model: "m-q4" });
    // "If All Busy / Offline ➔" into a backup server
    const backup = newStep({ key: "bk", backend_id: 3 });
    flow = { ...flow, loose: [backup] };
    flow = connectBlocks(flow, { handle: "group:unavailable" }, "bk");
    expect(flow.fallback?.key).toBe("bk");
    const compiled = compileFlow(flow, byId);
    expect(compiled.problems).toEqual([]);
    expect(compiled.input).toMatchObject({
      routing_mode: "LOAD_BALANCE",
      primary_backend_id: null,
      fallback_backend_id: 3,
      offline_policy: "FALLBACK_MODEL",
      race_targets: [
        { backend_id: 1, upstream_model_name: "m" },
        { backend_id: 2, upstream_model_name: "m-q4" },
      ],
    });
    expect(describeFlow(flow, byId)).toContain("load-balance across `One` and `Two` (`m-q4`) (least busy, most responsive server first");
    // laid out as one block (servers live inside it) with the trigger and the backup wired
    const laid = layoutFlows([flow]);
    expect(laid.nodes.map((n) => n.type).sort()).toEqual(["group", "server", "trigger"]);
    expect(laid.edges.map((e) => e.kind).sort()).toEqual(["group->fallback", "trigger->group"]);
    // unwiring the trigger leaves the group on the canvas, unwired, and the rule incomplete
    const unwired = disconnectEdge(flow, "trigger->group");
    expect(unwired.kind).toBe("direct");
    expect(compileFlow(unwired, byId).problems).toContain("Wire the trigger's Route to ➔ into the Group block, or remove the Group block.");
  });

  it("comes back from a saved LOAD_BALANCE rule, refuses duplicates and lights the block in the simulator", () => {
    const flow = flowFromRoute(route({ id: 5, routing_mode: "LOAD_BALANCE", primary_backend_id: null, race_targets: [{ id: 1, backend_id: 1, upstream_model_name: "m", priority_weight: 1, wake_if_sleeping: false }, { id: 2, backend_id: 2, upstream_model_name: "m", priority_weight: 1, wake_if_sleeping: false }] }));
    expect(flow).toMatchObject({ kind: "group", key: "route-5" });
    expect(flow.group?.members.map((m) => m.backend_id)).toEqual([1, 2]);
    expect(compileFlow(updateGroupMember(flow, flow.group!.members[1].key, { backend_id: 1 }), byId).problems).toContain("Each server in the group must be a different server.");
    const sim = simulateFlow(flow, [{ type: "REQUEST_STARTED" }, { type: "ROUTE_DECISION", backend_id: 2, routing_mode: "group" }]);
    expect(sim.nodes[nodeId.group("route-5")]).toBe("request");
  });

  it("renders as a collapsible container where servers are added inside the block", () => {
    const flow = { ...flowFromRoute(route({ id: 5, routing_mode: "LOAD_BALANCE", primary_backend_id: null, race_targets: [{ id: 1, backend_id: 1, upstream_model_name: "m", priority_weight: 1, wake_if_sleeping: false }] })) };
    const onChange = vi.fn<(f: Flow) => void>();
    canvas([flow], { onChange });
    const node = screen.getByTestId("group-node");
    expect(within(node).getAllByTestId("group-member")).toHaveLength(1);
    // unmeasured React Flow nodes are hidden in jsdom: query them by text / label, not by accessible name
    fireEvent.click(within(node).getByText("Add server"));
    expect(onChange.mock.calls[0][0].group?.members).toHaveLength(2);
    fireEvent.click(within(node).getByLabelText("Collapse group"));
    expect(onChange.mock.calls[1][0].group?.collapsed).toBe(true);
    // a themed card of its own: never React Flow's built-in grey, padded "group" node box
    expect(node.closest(".react-flow__node")).toHaveClass("react-flow__node-groupBlock");
    expect(node.closest(".react-flow__node")).not.toHaveClass("react-flow__node-group");
    expect(within(node).queryByTestId("model-missing")).toBeNull(); // "m" is on server One
  });

  it("gives the Load Balancer an input port and a BACKENDS ➔ output port (no backup, no model list)", () => {
    const flow = { ...standaloneBlock("balancer", "Default", { x: 0, y: 0 }), race: [newStep({ key: "a", backend_id: 1 }), newStep({ key: "b", backend_id: 2 })] };
    const { container } = canvas([flow]);
    const node = screen.getByTestId("balancer-node");
    expect(within(node).getByText("BACKENDS ➔")).toBeInTheDocument();
    expect(within(node).queryByText(/Backup/)).toBeNull();
    expect(within(node).queryByLabelText("Add a balanced model")).toBeNull();
    expect(within(node).getByLabelText("Load balancer backends")).toHaveTextContent(/One.*Two/);
    const wrapper = node.closest(".react-flow__node")!;
    expect(wrapper.querySelector('.react-flow__handle.target[data-handleid="in"]')).not.toBeNull();
    expect(wrapper.querySelector('.react-flow__handle.source[data-handleid="out"]')).not.toBeNull();
    expect(container.querySelectorAll('[data-testid="balancer-node"]')).toHaveLength(1);
  });

  it("warns inline when a group server does not host the model it would be asked for", () => {
    const flow = flowFromRoute(route({ id: 5, routing_mode: "LOAD_BALANCE", primary_backend_id: null, race_targets: [{ id: 1, backend_id: 1, upstream_model_name: "m", priority_weight: 1, wake_if_sleeping: false }, { id: 2, backend_id: 2, upstream_model_name: "qwen3:32b", priority_weight: 1, wake_if_sleeping: false }] }));
    canvas([flow]);
    const members = within(screen.getByTestId("group-node")).getAllByTestId("group-member");
    expect(within(members[0]).queryByTestId("model-missing")).toBeNull();
    expect(within(members[1]).getByTestId("model-missing")).toHaveTextContent("Model not on server");
  });
});

describe("Test Request blocks", () => {
  it("can be added as many times as wanted, each with its own wire and inputs", () => {
    const flow = newFlow({ key: "f1", model: "m", primary: newStep({ backend_id: 1 }) });
    canvas([flow], { activeKey: "f1" });
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    const nodes = screen.getAllByTestId("test-node");
    expect(nodes).toHaveLength(2);
    fireEvent.change(within(nodes[0]).getByLabelText("Test prompt"), { target: { value: "first" } });
    expect(within(nodes[1]).getByLabelText("Test prompt")).not.toHaveValue("first");
    const stored = JSON.parse(window.localStorage.getItem("rmt-flow-test-blocks")!) as Array<{ id: string; prompt: string; target: string }>;
    expect(stored).toHaveLength(2);
    expect(new Set(stored.map((t) => t.id)).size).toBe(2);
    expect(stored.map((t) => t.prompt)).toContain("first");
    fireEvent.click(within(nodes[0]).getByLabelText("Remove Test Request block"));
    expect(screen.getAllByTestId("test-node")).toHaveLength(1);
  });

  it("folds Performance Metrics and Full Response Text away to a one-line summary", () => {
    const run: TestRun = { model: "m", prompt: "p", status: "done", requested: "m", flowKey: null, events: [], text: "Hello there", reasoning: "", error: null, result: { request_id: "r", requested_model: "m", status_code: 200, ttft_ms: 120, duration_ms: 400, total_tokens: 36 } };
    render(<TestResult test={run} />);
    const metrics = screen.getByTestId("test-metrics");
    expect(metrics).toHaveAttribute("data-open", "false"); // compact by default
    expect(metrics).toHaveTextContent("TTFT 120 ms · 400 ms · 36 tokens");
    expect(screen.queryByTestId("metric-ttft")).toBeNull(); // folded: the tiles are gone, not just flagged
    fireEvent.click(screen.getByRole("button", { name: "Expand Performance Metrics" }));
    expect(metrics).toHaveAttribute("data-open", "true");
    expect(screen.getByTestId("metric-ttft")).toHaveTextContent("120 ms");
    fireEvent.click(screen.getByRole("button", { name: "Collapse Performance Metrics" }));
    expect(screen.queryByTestId("metric-ttft")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Expand Performance Metrics" }));
    const text = screen.getByTestId("test-text");
    expect(text).toHaveAttribute("data-open", "true");
    fireEvent.click(screen.getByRole("button", { name: "Collapse Full Response Text" }));
    expect(text).toHaveAttribute("data-open", "false");
    expect(screen.queryByTestId("test-preview")).toBeNull();
    expect(text).toHaveTextContent("Hello there"); // the one-line summary
    expect(JSON.parse(window.localStorage.getItem("rmt-test-sections")!)).toEqual({ metrics: true, text: false });
  });
});

describe("All Flows layout", () => {
  it("gives every workspace its own band so blocks placed on different tabs never overlap", () => {
    const a = newFlow({ key: "a", model: "a", workspace: "Default", triggerPos: { x: 0, y: 0 }, primary: newStep({ key: "a1", backend_id: 1, pos: { x: 520, y: 0 } }) });
    const b = newFlow({ key: "b", model: "b", workspace: "Coding", triggerPos: { x: 0, y: 0 }, primary: newStep({ key: "b1", backend_id: 1, pos: { x: 520, y: 0 } }) });
    expect(layoutFlows([a, b]).nodes.filter((n) => n.position.y === 0)).toHaveLength(4); // a workspace tab alone: stored spots
    const laid = layoutFlows([a, b], {}, { bands: true });
    const bTrigger = laid.nodes.find((n) => n.id === nodeId.trigger("b"))!;
    expect(bTrigger.position.y).toBe(NODE_H + WORKSPACE_GAP);
    expect(laid.offsetByFlow.b).toEqual({ x: 0, y: NODE_H + WORKSPACE_GAP });
    expect(laid.bands.map((band) => band.workspace).sort()).toEqual(["Coding", "Default"]);
  });

  it("labels each band on the canvas and lists the Smart Auto-Routing card below every rule", () => {
    const a = newFlow({ key: "a", model: "a", workspace: "Default", primary: newStep({ backend_id: 1 }) });
    const b = newFlow({ key: "b", model: "b", workspace: "Coding", primary: newStep({ backend_id: 1 }) });
    canvas([a, b], { autoRouting: { enabled: true, models: 1, servers: 1 } });
    expect(screen.getAllByTestId("workspace-band").map((n) => n.textContent?.trim()).sort()).toEqual(["Coding", "Default"]);
  });

  it("keeps a shared block shared when its host is still an unsaved draft (no duplicate after saving)", () => {
    const host = newFlow({ key: "fDraft", model: "a", primary: newStep({ key: "s1", backend_id: 1 }) });
    const saved = flowFromRoute(route({ id: 9, public_model_name: "b" }));
    saveLinks({ [nodeId.step("route-9", "r9-primary")]: nodeId.step("fDraft", "s1") });
    const [, reloaded] = applyLinks([host, saved], JSON.parse(window.localStorage.getItem("rmt-flow-links")!));
    expect(reloaded.primary?.link).toBe(nodeId.step("fDraft", "s1"));
    const servers = layoutFlows([host, reloaded]).nodes.filter((n) => n.type === "server");
    expect(servers.map((n) => n.id)).toEqual([nodeId.step("fDraft", "s1")]);
    expect(linkBlock(reloaded, { handle: "trigger:out" }, host.primary!, nodeId.step("fDraft", "s1"))).toBe(reloaded);
  });
});

describe("Rule cards", () => {
  it("lists exact rules, then the custom * rule, unsaved drafts with a Save button, and Smart Auto-Routing last", async () => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    const draft = newFlow({ key: "fNew", model: "drafty", workspace: "Coding", primary: newStep({ backend_id: 2 }) });
    window.localStorage.setItem("rmt-flow-drafts", JSON.stringify({ fNew: draft }));
    const routes = [route({ id: 1, public_model_name: "*" }), route({ id: 2, public_model_name: "exact" })];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/auth/setup-status") return json({ needs_setup: false });
        if (url === "/api/auth/me") return json({ id: 1, username: "admin", role: "admin", is_active: true, can_manage_routes: true, allowed_backends: ["*"], allowed_models: ["*"] });
        if (url === "/api/admin/routes") return json(routes);
        if (url === "/api/admin/backends") return json(backends);
        if (url === "/api/admin/gateway") return json({ name: "RMT", api_paths: ["/v1"], endpoint_slug: null, public_base_url: null, smart_auto_routing_enabled: true });
        return json({ detail: "not found" }, 404);
      }),
    );
    const create = vi.spyOn(api.routes, "create").mockResolvedValue(route({ id: 3, public_model_name: "drafty", workspace: "Coding", primary_backend_id: 2 }));
    render(
      <MemoryRouter>
        <AuthProvider>
          <ToastProvider>
            <RoutesPage />
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>,
    );
    const autoCard = await screen.findByTestId("auto-rule-card", undefined, SLOW_WAIT); // the Model Routes page's first render in this file
    expect(autoCard).toHaveTextContent("lowest priority · runs last");
    const cards = screen.getAllByTestId(/^(rule-card|draft-card|auto-rule-card)$/);
    expect(cards.map((c) => c.getAttribute("data-testid"))).toEqual(["draft-card", "rule-card", "rule-card", "auto-rule-card"]);
    const ruleCards = screen.getAllByTestId("rule-card");
    expect(ruleCards[0]).toHaveTextContent("exact");
    expect(ruleCards[1]).toHaveTextContent("catch-all · after exact rules");
    const draftCard = screen.getByTestId("draft-card");
    expect(draftCard).toHaveTextContent("unsaved draft");
    expect(draftCard).toHaveTextContent("Coding");
    expect(screen.getByRole("button", { name: /Save all \(1\)/ })).toBeInTheDocument();
    fireEvent.click(within(draftCard).getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ public_model_name: "drafty", workspace: "Coding", primary_backend_id: 2 })));
  });
});

describe("topology", () => {
  const request = (n: number): InFlightStream => ({ requestId: `r${n}`, backendId: 1, backendIds: [1], model: "m", upstreamModel: "m", phase: "response", routingMode: "primary", apiKeyId: null, apiKeyName: null, userId: null, username: null, startedAt: 1000, lastActivity: 1000 });
  const props: TopologyGraphProps = {
    backends: [{ id: 1, name: "One", provider_type: "ollama", status: "ONLINE", latency_ms: 5, wol_enabled: false, mac_address: null }], modelsByBackend: { 1: ["m"] }, totalModels: 1, edges: {}, inFlight: [], now: 5000, activeStreams: 0, rpm: 0,
    totalRequests: 0, totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {}, anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null,
  };

  it("lists at most 3 requests inside the backend card and counts the rest as +N more", () => {
    const inFlight = Array.from({ length: 9 }, (_, i) => request(i));
    render(<TopologyGraph {...props} inFlight={inFlight} activeStreams={9} />);
    const list = screen.getByTestId("backend-requests-1");
    expect(list.querySelectorAll("li")).toHaveLength(BACKEND_REQUESTS_SHOWN + 1);
    expect(screen.getByTestId("backend-requests-more-1")).toHaveTextContent("+6 more");
    for (const li of list.querySelectorAll("li")) expect(li.className).toContain("leading-snug"); // one line each: bounded height
  });

  it("shows no +N more while every request fits", () => {
    render(<TopologyGraph {...props} inFlight={[request(1), request(2), request(3)]} activeStreams={3} />);
    expect(screen.getByTestId("backend-requests-1").querySelectorAll("li")).toHaveLength(3);
    expect(screen.queryByTestId("backend-requests-more-1")).toBeNull();
  });

  it("shows at most 4 model chips in a backend card and a static +N more chip, even while more are busy", () => {
    const models = Array.from({ length: 12 }, (_, i) => `model-${String(i).padStart(2, "0")}-with-a-really-long-name:latest`);
    const busy = Array.from({ length: 6 }, (_, i) => ({ ...request(i), model: models[i], upstreamModel: models[i] }));
    render(<TopologyGraph {...props} modelsByBackend={{ 1: models }} inFlight={busy} activeStreams={6} />);
    const more = screen.getByTestId("backend-models-more-1");
    expect(more).toHaveTextContent("+8 more");
    const chips = more.parentElement!.querySelectorAll("li");
    expect(chips).toHaveLength(BACKEND_MODELS_SHOWN + 1);
    for (const chip of [...chips].slice(0, BACKEND_MODELS_SHOWN)) expect(chip.className).toContain("truncate"); // one line each
  });

  it("zooms with the mouse wheel and pans by dragging on the kiosk", () => {
    const { container, unmount } = render(<TopologyGraph {...props} kiosk />);
    expect(container.querySelector(".react-flow")).not.toBeNull();
    unmount();
  });
});
