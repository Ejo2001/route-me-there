import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { Node } from "@xyflow/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_TEST_PROMPT, FlowCanvas } from "@/components/FlowCanvas";
import { api, parseSseBlocks, type Backend, type Route } from "@/lib/api";
import { compileFlow, flowFromRoute, flowsInWorkspace, layoutFlow, listWorkspaces, matchFlow, newFlow, newStep, nodeId, planTestRun, simulateFlow, testModelFor, workspaceOf, type Flow } from "@/lib/flow";
import { mergeNodes } from "@/lib/graph";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["gemma4:e4b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});
const backends = [backend(1, "gpu-node-1"), backend(2, "Backup")];
const byId = new Map(backends.map((b) => [b.id, b]));
const saved = (key: string, over: Partial<Flow>): Flow => newFlow({ key, routeId: 1, ...over });
const bonsai = saved("f1", { model: "bonsai-2:27b", primary: newStep({ key: "p", backend_id: 1, upstream_model: "gemma4:e4b" }), fallback: newStep({ key: "fb", backend_id: 2, upstream_model: "small" }) });
const coding = saved("f2", { model: "coder", workspace: "Coding", primary: newStep({ key: "c", backend_id: 2 }) });

function renderCanvas(flows: Flow[], over: { activeKey?: string | null } = {}) {
  const handlers = { onChange: vi.fn<(flow: Flow) => void>(), onActivate: vi.fn(), onSave: vi.fn(), onDiscard: vi.fn(), onDelete: vi.fn(), onOpenBuilder: vi.fn<(workspace: string) => void>() };
  render(<FlowCanvas flows={flows} dirtyKeys={new Set<string>()} activeKey={over.activeKey ?? null} backends={backends} allModels={["bonsai-2:27b", "coder", "gemma4:e4b"]} savingKey={null} {...handlers} />);
  return handlers;
}

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("flow workspaces", () => {
  it("files rules under a workspace, defaults to Default and round-trips through the API payload", () => {
    const route = { id: 7, public_model_name: "m", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "m", fallback_backend_id: null, fallback_upstream_model: null, offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Big-Little", race_targets: [], race_strategy: "complete", timeout_seconds: null, primary_backend_name: "gpu-node-1", fallback_backend_name: null, created_at: "", updated_at: "" } as Route;
    const flow = flowFromRoute(route);
    expect(flow.workspace).toBe("Big-Little");
    expect(compileFlow(flow, byId).input?.workspace).toBe("Big-Little");
    expect(compileFlow({ ...flow, workspace: undefined }, byId).input?.workspace).toBe("Default");
    expect(workspaceOf({ workspace: "  " })).toBe("Default");
    expect(listWorkspaces([bonsai, coding, { workspace: "Big-Little" }], ["Zeta", " "])).toEqual(["Default", "Big-Little", "Coding", "Zeta"]);
    expect(flowsInWorkspace([bonsai, coding], null)).toHaveLength(2);
    expect(flowsInWorkspace([bonsai, coding], "Coding")).toEqual([coding]);
    expect(flowsInWorkspace([bonsai, coding], "Default")).toEqual([bonsai]);
  });

  // slow: the canvas's first render in this file, then every workspace tab (see timeouts.ts)
  it("switches tabs to filter the canvas, with an All Flows tab and a per-rule workspace selector", () => {
    const props = renderCanvas([bonsai, coding], { activeKey: "f2" });
    const tabs = within(screen.getByRole("tablist", { name: "Flow workspaces" }));
    expect(tabs.getByRole("tab", { name: /All Flows 2/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("If requested model == coder");
    fireEvent.click(tabs.getByRole("tab", { name: /Default 1/ }));
    expect(tabs.getByRole("tab", { name: /Default 1/ })).toHaveAttribute("aria-selected", "true");
    // the Coding rule is not on this tab any more
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("1 rule on the canvas.");
    fireEvent.click(tabs.getByRole("tab", { name: /Coding 1/ }));
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("If requested model == coder");
    // the tag / group selector of the selected rule moves it to another workspace
    const select = screen.getByRole("combobox", { name: "Workspace of this rule" });
    expect(select).toHaveValue("Coding");
    fireEvent.change(select, { target: { value: "Default" } });
    expect(props.onChange).toHaveBeenCalledWith(expect.objectContaining({ key: "f2", workspace: "Default" }));
    // new blocks are filed under the open tab
    fireEvent.click(screen.getByRole("button", { name: "Add Incoming Model Request" }));
    expect(props.onChange.mock.calls.at(-1)![0]).toMatchObject({ routeId: null, workspace: "Coding" });
    fireEvent.click(screen.getByRole("button", { name: /Prefer a form/ }));
    expect(props.onOpenBuilder).toHaveBeenCalledWith("Coding");
  }, SLOW_TEST);

  // slow: the canvas through a new workspace, a block and a deletion (see timeouts.ts)
  it("creates a new workspace from the tab bar, shows the friendly empty state there and remembers it", () => {
    const props = renderCanvas([bonsai]);
    fireEvent.click(screen.getByRole("button", { name: /New Workspace/ }));
    fireEvent.change(screen.getByLabelText("New workspace name"), { target: { value: "Big-Little" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(screen.getByRole("tab", { name: /Big-Little 0/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("empty-canvas")).toHaveTextContent("The “Big-Little” workspace has no flows yet.");
    expect(JSON.parse(window.localStorage.getItem("rmt-flow-workspaces")!)).toEqual(["Big-Little"]);
    fireEvent.click(screen.getByRole("button", { name: "Add Route to Server" }));
    expect(props.onChange.mock.calls.at(-1)![0]).toMatchObject({ workspace: "Big-Little" });
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace Big-Little" }));
    expect(screen.queryByRole("tab", { name: /Big-Little/ })).toBeNull();
    expect(screen.getByRole("tab", { name: /All Flows 1/ })).toHaveAttribute("aria-selected", "true");
  }, SLOW_TEST);
});

describe("deleting a workspace", () => {
  // slow: the canvas through a confirmation and a workspace deletion (see timeouts.ts)
  it("offers × on custom tabs only and deletes the workspace with its rules after a confirmation", async () => {
    const onDeleteWorkspace = vi.fn(async () => undefined);
    const handlers = { onChange: vi.fn(), onActivate: vi.fn(), onSave: vi.fn(), onDiscard: vi.fn(), onDelete: vi.fn(), onOpenBuilder: vi.fn() };
    render(<FlowCanvas flows={[bonsai, coding]} dirtyKeys={new Set<string>()} activeKey={null} backends={backends} allModels={["coder"]} savingKey={null} {...handlers} onDeleteWorkspace={onDeleteWorkspace} />);
    expect(screen.queryByRole("button", { name: "Delete workspace Default" })).toBeNull(); // built-in tab is protected
    fireEvent.click(screen.getByRole("tab", { name: /Coding 1/ }));
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace Coding" }));
    expect(await screen.findByText("Delete the “Coding” workspace?")).toBeInTheDocument();
    expect(onDeleteWorkspace).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace" }));
    await waitFor(() => expect(onDeleteWorkspace).toHaveBeenCalledWith("Coding", [coding]));
    await waitFor(() => expect(screen.getByRole("tab", { name: /All Flows/ })).toHaveAttribute("aria-selected", "true"));
    expect(JSON.parse(window.localStorage.getItem("rmt-flow-workspaces")!)).not.toContain("Coding");
  }, SLOW_TEST);
});

describe("live flow simulation", () => {
  const trigger = nodeId.trigger("f1");
  const primary = nodeId.step("f1", "p");
  const fallback = nodeId.step("f1", "fb");
  const edges = Object.fromEntries(layoutFlow(bonsai, 0).edges.map((e) => [e.kind, e.id]));

  it("finds the rule a request follows: its own, else the catch-all, else auto-routing", () => {
    const catchAll = saved("f9", { model: "*", primary: newStep({ backend_id: 1 }) });
    expect(matchFlow([bonsai, coding, catchAll], "bonsai-2:27b")).toBe(bonsai);
    expect(matchFlow([bonsai, coding, catchAll], "unknown")).toBe(catchAll);
    expect(matchFlow([bonsai, coding], "unknown")).toBeNull();
    expect(matchFlow([{ ...bonsai, enabled: false }], "bonsai-2:27b")).toBeNull();
    expect(matchFlow([{ ...bonsai, routeId: null }], "bonsai-2:27b")).toBeNull(); // unsaved drafts are unknown to the engine
  });

  it("lights trigger ➔ wire ➔ server while routing and turns the path green once it answers", () => {
    const events = [{ type: "REQUEST_STARTED" }, { type: "ROUTE_DECISION", backend_id: 1, routing_mode: "primary" }];
    let sim = simulateFlow(bonsai, events);
    expect(sim.nodes).toEqual({ [trigger]: "request", [primary]: "request" });
    expect(sim.edges).toEqual({ [edges["trigger->primary"]]: "request" });
    sim = simulateFlow(bonsai, [...events, { type: "STREAM_STARTED", backend_id: 1, routing_mode: "primary" }]);
    expect(sim.nodes).toEqual({ [trigger]: "response", [primary]: "response" });
    expect(sim.edges[edges["trigger->primary"]]).toBe("response");
    expect(sim.live).toBe(true);
    // the moment the request completes the path stays green but nothing moves or pulses any more
    sim = simulateFlow(bonsai, [...events, { type: "STREAM_STARTED", backend_id: 1, routing_mode: "primary" }, { type: "REQUEST_COMPLETED", backend_id: 1, status_code: 200 }]);
    expect(sim.nodes).toEqual({ [trigger]: "done", [primary]: "done" });
    expect(sim.edges[edges["trigger->primary"]]).toBe("done");
    expect(sim.live).toBe(false);
    expect(sim.nodes[fallback]).toBeUndefined();
  });

  it("marks the failed primary and lights the fallback wire when the primary fails", () => {
    const events = [
      { type: "REQUEST_STARTED" },
      { type: "ROUTE_DECISION", backend_id: 1, routing_mode: "primary" },
      { type: "FALLBACK", backend_id: 2 },
      { type: "ROUTE_DECISION", backend_id: 2, routing_mode: "fallback" },
    ];
    let sim = simulateFlow(bonsai, events);
    expect(sim.nodes).toMatchObject({ [primary]: "failed", [fallback]: "fallback" });
    expect(sim.edges).toMatchObject({ [edges["trigger->primary"]]: "failed", [edges["primary->fallback"]]: "fallback" });
    sim = simulateFlow(bonsai, [...events, { type: "STREAM_STARTED", backend_id: 2, routing_mode: "fallback" }]);
    expect(sim.nodes).toMatchObject({ [trigger]: "response", [primary]: "failed", [fallback]: "response" });
    expect(sim.edges[edges["primary->fallback"]]).toBe("response");
    // everything red when the request ultimately fails
    sim = simulateFlow(bonsai, [...events, { type: "REQUEST_COMPLETED", backend_id: null, status_code: 502 }]);
    expect(new Set(Object.values(sim.nodes))).toEqual(new Set(["failed"]));
  });

  it("lights the race block and every candidate, then only the winner", () => {
    const race = saved("r", { model: "racer", kind: "race", race: [newStep({ key: "a", backend_id: 1 }), newStep({ key: "b", backend_id: 2 })] });
    const ids = { race: nodeId.race("r"), a: nodeId.step("r", "a"), b: nodeId.step("r", "b") };
    const sim = simulateFlow(race, [
      { type: "REQUEST_STARTED" },
      { type: "ROUTE_DECISION", backend_id: 1, routing_mode: "race" },
      { type: "ROUTE_DECISION", backend_id: 2, routing_mode: "race" },
      { type: "RACE_CANCELLED", backend_ids: [1] },
      { type: "STREAM_STARTED", backend_id: 2, routing_mode: "race" },
    ]);
    expect(sim.nodes).toMatchObject({ [ids.race]: "response", [ids.a]: "failed", [ids.b]: "response" });
  });
});

describe("Test Request block", () => {
  const sse = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

  it("parses server-sent event blocks and keeps an unfinished tail", () => {
    const { events, rest } = parseSseBlocks(`${sse("route", { type: "X" })}${sse("delta", { text: "Hi" })}event: result\ndata: {"sta`);
    expect(events).toEqual([{ event: "route", data: '{"type":"X"}' }, { event: "delta", data: '{"text":"Hi"}' }]);
    expect(rest).toBe('event: result\ndata: {"sta');
  });

  it("streams route events, text and the final result from POST /api/admin/routes/test", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(sse("route", { type: "ROUTE_DECISION", backend_id: 1 }) + sse("delta", { text: "Hel" }) + sse("delta", { text: "lo" }) + sse("result", { request_id: "x", requested_model: "m", status_code: 200, backend: "gpu-node-1" }), { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    vi.stubGlobal("fetch", fetchMock);
    const routes: string[] = [];
    let text = "";
    const result = await api.routes.test({ model: "m", prompt: "ping" }, { onRoute: (e) => routes.push(e.type), onDelta: (t) => (text += t) });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/admin/routes/test");
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ model: "m", prompt: "ping" });
    expect(routes).toEqual(["ROUTE_DECISION"]);
    expect(text).toBe("Hello");
    expect(result).toMatchObject({ status_code: 200, backend: "gpu-node-1" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "The model 'x' is not permitted for your account." }), { status: 403 })));
    await expect(api.routes.test({ model: "x" })).rejects.toMatchObject({ status: 403, message: "The model 'x' is not permitted for your account." });
  });

  // slow: the canvas through a whole simulated test run (see timeouts.ts)
  it("is a connectable block: wired into a trigger it takes over the model, runs the flow and shows the result inside the card", async () => {
    let finish: (() => void) | undefined;
    const test = vi.spyOn(api.routes, "test").mockImplementation(async (_input, handlers) => {
      handlers?.onRoute?.({ type: "REQUEST_STARTED" });
      handlers?.onRoute?.({ type: "ROUTE_DECISION", backend_id: 1, backend: "gpu-node-1", upstream_model: "gemma4:e4b", routing_mode: "primary" });
      handlers?.onRoute?.({ type: "STREAM_STARTED", backend_id: 1, backend: "gpu-node-1", upstream_model: "gemma4:e4b", routing_mode: "primary" });
      handlers?.onDelta?.("Hello ");
      await new Promise<void>((resolve) => (finish = resolve));
      handlers?.onDelta?.("there!");
      return { request_id: "r1", requested_model: "bonsai-2:27b", status_code: 200, backend: "gpu-node-1", upstream_model: "gemma4:e4b", routing_mode: "primary", fallback_used: false, ttft_ms: 120, duration_ms: 412, prompt_tokens: 14, completion_tokens: 22, total_tokens: 36 };
    });
    renderCanvas([bonsai, coding], { activeKey: "f1" });
    // no drawer and no toolbar button any more: the block on the canvas is the simulator
    expect(screen.queryByRole("button", { name: "Test request" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    expect(screen.queryByTestId("test-drawer")).toBeNull();
    const node = within(await screen.findByTestId("test-node"));
    // added next to the selected rule and already wired into it: the model follows the connected block
    expect(node.getByTestId("test-connection")).toHaveTextContent("wired to bonsai-2:27b");
    expect(node.getByText("Send Test ➔")).toBeInTheDocument();
    expect(screen.getAllByText("⬅ Test Input").length).toBeGreaterThan(0);
    expect(node.getByTestId("test-model-locked")).toHaveTextContent("bonsai-2:27b");
    expect(node.queryByLabelText("Model to request")).toBeNull();
    expect(node.getByLabelText("Test prompt")).toHaveValue(DEFAULT_TEST_PROMPT);
    fireEvent.change(node.getByLabelText("Test prompt"), { target: { value: "Say hi" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    // the connected flow itself is sent along, so a draft is evaluated exactly as drawn
    expect(test).toHaveBeenCalledWith({ model: "bonsai-2:27b", prompt: "Say hi", route: compileFlow(bonsai, byId).input }, expect.objectContaining({ onRoute: expect.any(Function), onDelta: expect.any(Function) }));
    await waitFor(() => expect(node.getByTestId("test-preview")).toHaveTextContent("Hello"));
    expect(node.getByText("streaming")).toBeInTheDocument();
    const live = node.getByTestId("test-result");
    // every part of the result has its own labelled section
    for (const label of ["Status", "Actual Responding Server & Upstream Model", "Performance Metrics", "Full Response Text"]) expect(live).toHaveTextContent(label);
    expect(node.getByText("Requested Model")).toBeInTheDocument();
    expect(node.getByText("Prompt Input")).toBeInTheDocument();
    expect(node.getByTestId("test-responder")).toHaveTextContent("gpu-node-1 ➔ gemma4:e4b");
    expect(node.getByTestId("test-responder")).toHaveTextContent("bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)");
    expect(live).toHaveTextContent("rule: bonsai-2:27b · Default");
    finish!();
    await waitFor(() => expect(node.getByTestId("test-status")).toHaveTextContent("200 OK"), SLOW_WAIT);
    const done = node.getByTestId("test-result");
    expect(done).toHaveTextContent("200 OK");
    // Performance Metrics is folded by default: open it to read the tiles
    expect(node.queryByTestId("metric-ttft")).toBeNull();
    fireEvent.click(node.getByLabelText("Expand Performance Metrics"));
    expect(node.getByTestId("metric-ttft")).toHaveTextContent("TTFT (first token)120 ms");
    expect(node.getByTestId("metric-latency")).toHaveTextContent("Latency (total)412 ms");
    expect(node.getByTestId("metric-prompt-tokens")).toHaveTextContent("Prompt Tokens14");
    expect(node.getByTestId("metric-completion-tokens")).toHaveTextContent("Completion Tokens22");
    expect(node.getByTestId("metric-total-tokens")).toHaveTextContent("Total Tokens36");
    expect(node.getByTestId("test-preview")).toHaveTextContent("Hello there!");
    expect(node.getByLabelText("Run Test")).toBeEnabled();
    // the block, its wire and its inputs survive a remount (reload, view switch)
    expect(JSON.parse(window.localStorage.getItem("rmt-flow-test-blocks")!)).toMatchObject([{ target: "f1", prompt: "Say hi" }]);
  }, SLOW_TEST);

  it("tests an unsaved draft as drawn and explains what is missing when the draft is incomplete", async () => {
    const test = vi.spyOn(api.routes, "test").mockResolvedValue({ request_id: "r3", requested_model: "draft-model", status_code: 200, backend: "Backup", upstream_model: "draft-model", duration_ms: 9, prompt_tokens: 1, completion_tokens: 2, total_tokens: 3 });
    const incomplete = newFlow({ key: "d1", model: "draft-model" });
    const view = render(<FlowCanvas flows={[incomplete]} dirtyKeys={new Set(["d1"])} activeKey="d1" backends={backends} allModels={[]} savingKey={null} onChange={vi.fn()} onActivate={vi.fn()} onSave={vi.fn()} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    const node = within(await screen.findByTestId("test-node"));
    expect(node.getByTestId("test-connection")).toHaveTextContent("wired to draft-model · unsaved draft");
    fireEvent.click(node.getByLabelText("Run Test"));
    expect(node.getByRole("alert", { hidden: true })).toHaveTextContent("The connected flow is not complete yet: Connect a Route to Server block to the trigger.");
    expect(test).not.toHaveBeenCalled();
    // once the draft is wired to a server it is sent as it is, although it was never saved
    const complete = { ...incomplete, primary: newStep({ key: "dp", backend_id: 2 }) };
    view.rerender(<FlowCanvas flows={[complete]} dirtyKeys={new Set(["d1"])} activeKey="d1" backends={backends} allModels={[]} savingKey={null} onChange={vi.fn()} onActivate={vi.fn()} onSave={vi.fn()} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />);
    fireEvent.click(node.getByLabelText("Run Test"));
    await waitFor(() => expect(node.getByTestId("test-status")).toHaveTextContent("200 OK"));
    expect(test.mock.calls[0][0]).toMatchObject({ model: "draft-model", route: { public_model_name: "draft-model", primary_backend_id: 2 } });
    expect(node.getByTestId("test-result")).toHaveTextContent("draft: draft-model · Default");
  });

  it("works unwired too (follows the saved rules), reports failures and says when no custom rule applies", async () => {
    const test = vi.spyOn(api.routes, "test").mockResolvedValue({ request_id: "r2", requested_model: "nope", status_code: 404, error: "The model 'nope' does not exist on any enabled server and has no routing rule.", duration_ms: 3 });
    renderCanvas([bonsai]);
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    const node = within(await screen.findByTestId("test-node"));
    expect(node.getByTestId("test-connection")).toHaveTextContent("not wired");
    expect(node.getByLabelText("Run Test")).toBeDisabled();
    fireEvent.change(node.getByLabelText("Model to request"), { target: { value: "nope" } });
    fireEvent.click(node.getByLabelText("Run Test"));
    await waitFor(() => expect(node.getByTestId("test-status")).toHaveTextContent("404 Not Found"));
    expect(test.mock.calls[0][0]).toEqual({ model: "nope", prompt: DEFAULT_TEST_PROMPT });
    expect(node.getByRole("alert", { hidden: true })).toHaveTextContent("does not exist on any enabled server");
    expect(node.getByTestId("test-result")).toHaveTextContent("smart auto-routing (no custom rule)");
    fireEvent.click(node.getByLabelText("Remove Test Request block"));
    await waitFor(() => expect(screen.queryByTestId("test-node")).toBeNull());
  });

  it("plans a run: the connected trigger decides the model, Any Model (*) lets you pick, unwired follows saved rules", () => {
    const star = saved("f9", { model: "*", primary: newStep({ backend_id: 1 }) });
    expect(testModelFor(bonsai, "typed")).toEqual({ model: "bonsai-2:27b", locked: true });
    expect(testModelFor(star, " typed ")).toEqual({ model: "typed", locked: false });
    expect(testModelFor(null, "typed")).toEqual({ model: "typed", locked: false });
    expect(planTestRun(bonsai, "ignored", [bonsai], byId)).toMatchObject({ model: "bonsai-2:27b", flow: bonsai, error: null, route: { public_model_name: "bonsai-2:27b", primary_backend_id: 1, fallback_backend_id: 2 } });
    expect(planTestRun(star, "", [star], byId).error).toBe("The connected block accepts Any Model (*): pick the model to test with.");
    expect(planTestRun(star, "llama", [star], byId)).toMatchObject({ model: "llama", route: { public_model_name: "*" }, error: null });
    expect(planTestRun(newFlow({ model: "" }), "x", [], byId).error).toBe("Give the connected Incoming Model Request block a model first.");
    expect(planTestRun(null, "bonsai-2:27b", [bonsai], byId)).toEqual({ model: "bonsai-2:27b", flow: bonsai, route: null, error: null });
    expect(planTestRun(null, "", [bonsai], byId).error).toBe("Pick or type the model to request first.");
  });
});

describe("unsaved canvas state", () => {
  it("keeps a workspace tab once it has held a flow, even after that flow is gone", () => {
    const props = { dirtyKeys: new Set<string>(), activeKey: null, backends, allModels: [], savingKey: null, onChange: vi.fn(), onActivate: vi.fn(), onSave: vi.fn(), onDiscard: vi.fn(), onDelete: vi.fn(), onOpenBuilder: vi.fn() };
    const view = render(<FlowCanvas flows={[bonsai, coding]} {...props} />);
    expect(screen.getByRole("tab", { name: /Coding 1/ })).toBeInTheDocument();
    // a reload of the rules that no longer contains the Coding rule (deleted, moved, or still unsaved elsewhere)
    view.rerender(<FlowCanvas flows={[bonsai]} {...props} />);
    expect(screen.getByRole("tab", { name: /Coding 0/ })).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem("rmt-flow-workspaces")!)).toEqual(["Coding"]);
    view.unmount();
    render(<FlowCanvas flows={[bonsai]} {...props} />);
    expect(screen.getByRole("tab", { name: /Coding 0/ })).toBeInTheDocument();
  });

  it("merges a new layout into the nodes on screen instead of replacing them", () => {
    const node = (id: string, x: number, y: number, extra: object = {}): Node => ({ id, position: { x, y }, data: { v: 1 }, ...extra });
    const shown = [node("a", 0, 0, { measured: { width: 320, height: 200 }, selected: true }), node("b", 400, 0, { measured: { width: 320, height: 180 }, dragging: true })];
    const merged = mergeNodes(shown, [node("a", 10, 20), { ...node("b", 999, 999), data: { v: 2 } }, node("c", Number.NaN, 5)], (old) => old.dragging === true);
    expect(merged[0]).toMatchObject({ position: { x: 10, y: 20 }, measured: { width: 320, height: 200 }, selected: true });
    expect(merged[1]).toMatchObject({ position: { x: 400, y: 0 }, measured: { width: 320, height: 180 }, data: { v: 2 } }); // being dragged: stays put, data refreshed
    expect(merged[2].position).toEqual({ x: 640, y: 5 });
  });
});
