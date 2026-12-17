import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { AUTO_NODE_ID, FlowCanvas, splitThinking, TestResult, type TestRun } from "@/components/FlowCanvas";
import { TopologyGraph } from "@/components/TopologyGraph";
import { ToastProvider } from "@/components/ui/toast";
import type { Backend, Route } from "@/lib/api";
import { COLUMN_X, compileFlow, connectAcross, connectBlocks, describeFlow, disconnectEdge, flowFromRoute, layoutFlow, newFlow, newStep, nodeId, simulateFlow, standaloneBlock, type Flow } from "@/lib/flow";
import { applyTheme } from "@/lib/theme";
import RoutesPage, { STRICT_ROUTING_BANNER, STRICT_ROUTING_SUMMARY } from "@/pages/RoutesPage";
import Settings from "@/pages/Settings";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["bonsai-2:27b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});
const backends = [backend(1, "Server 1"), backend(2, "Server 2")];
const byId = new Map(backends.map((b) => [b.id, b]));
const route = (over: Partial<Route> = {}): Route => ({
  id: 4, public_model_name: "m", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "m", fallback_backend_id: 2, fallback_upstream_model: "m",
  offline_policy: "FALLBACK_MODEL", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [],
  race_strategy: "complete", timeout_seconds: 5, primary_backend_name: "Server 1", fallback_backend_name: "Server 2", created_at: "", updated_at: "", ...over,
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Timeout Switch block", () => {
  const server1 = () => newStep({ key: "s1", backend_id: 1 });
  const server2 = () => newStep({ key: "s2", backend_id: 2 });

  it("gate wiring: trigger ➔ Timeout, Try Primary ➔ server 1, If No Response ➔ server 2", () => {
    const timeout = standaloneBlock("timeout", "Default", { x: 500, y: 40 });
    expect(timeout.timeout).toMatchObject({ seconds: 5, placement: "loose", pos: { x: 500, y: 40 } });
    let flow = connectAcross(newFlow({ key: "f", model: "m" }), { handle: "trigger:out" }, timeout, "timeout");
    expect(flow.timeout?.placement).toBe("gate");
    flow = { ...flow, loose: [server1(), server2()] };
    flow = connectBlocks(flow, { handle: "timeout:primary" }, "s1");
    expect(compileFlow(flow, byId).problems).toContain("Wire the Timeout block's If No Response ➔ port into a backup Route to Server block.");
    flow = connectBlocks(flow, { handle: "timeout:slow" }, "s2");
    const input = compileFlow(flow, byId).input!;
    expect(input).toMatchObject({ primary_backend_id: 1, fallback_backend_id: 2, offline_policy: "FALLBACK_MODEL", timeout_seconds: 5 });
    expect(describeFlow(flow, byId)).toContain("if it does not respond within 5s or is unavailable ➔ send to `Server 2`");
    const kinds = layoutFlow(flow, 0).edges.map((e) => e.kind);
    expect(kinds).toEqual(["trigger->timeout", "timeout->primary", "timeout->fallback"]);
    // the engine's TIMEOUT event lights the Timeout block and marks server 1 as the one that did not answer
    const sim = simulateFlow(flow, [{ type: "REQUEST_STARTED" }, { type: "ROUTE_DECISION", backend_id: 1 }, { type: "TIMEOUT", backend_id: 1 }, { type: "FALLBACK", backend_id: 2 }]);
    expect(sim.nodes[nodeId.timeout("f")]).toBe("fallback");
    expect(sim.nodes[nodeId.step("f", "s1")]).toBe("failed");
    expect(sim.nodes[nodeId.step("f", "s2")]).toBe("fallback");
  });

  it("chain wiring: server 1's If Offline / Timeout ➔ Timeout ➔ server 2, and the inline timeout on Route to Server", () => {
    let flow = newFlow({ key: "f", model: "m", primary: server1(), loose: [server2()], timeout: { key: "t", seconds: 2.5, placement: "loose" } });
    flow = connectBlocks(flow, { handle: "server:unavailable", stepKey: "s1" }, "timeout");
    expect(flow.timeout?.placement).toBe("chain");
    flow = connectBlocks(flow, { handle: "timeout:slow" }, "s2");
    expect(compileFlow(flow, byId).input?.timeout_seconds).toBe(2.5);
    expect(layoutFlow(flow, 0).edges.map((e) => e.kind)).toEqual(["trigger->primary", "primary->timeout", "timeout->fallback"]);
    expect(disconnectEdge(flow, "primary->timeout").timeout?.placement).toBe("loose");

    const inline = newFlow({ model: "m", primary: { ...server1(), timeoutSeconds: 8 }, fallback: server2() });
    expect(compileFlow(inline, byId).input?.timeout_seconds).toBe(8);
    expect(compileFlow({ ...inline, fallback: null }, byId).input?.timeout_seconds).toBeNull(); // nothing to switch to
    expect(compileFlow(newFlow({ model: "m", primary: server1() }), byId).input?.timeout_seconds).toBeNull();
  });

  it("brings a saved timeout back the way it was drawn", () => {
    expect(flowFromRoute(route(), "gate").timeout).toMatchObject({ seconds: 5, placement: "gate" });
    expect(flowFromRoute(route()).timeout?.placement).toBe("chain");
    const inline = flowFromRoute(route(), "inline");
    expect(inline.timeout).toBeNull();
    expect(inline.primary?.timeoutSeconds).toBe(5);
  });

  it("is a palette block that lands on its own, and the race block has a Win Condition", () => {
    const onChange = vi.fn<(flow: Flow) => void>();
    const race = { ...standaloneBlock("race", "Default"), key: "r" };
    render(<FlowCanvas flows={[race]} dirtyKeys={new Set()} activeKey={null} backends={backends} allModels={[]} savingKey={null} onChange={onChange} onActivate={() => {}} onSave={() => {}} onDiscard={() => {}} onDelete={() => {}} onOpenBuilder={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Add Timeout Switch (If Slow ➔ Reroute)" }));
    expect(onChange.mock.calls[0][0]).toMatchObject({ standalone: true, timeout: { seconds: 5, placement: "loose" } });
    const select = screen.getByLabelText("Win condition");
    expect(select).toHaveValue("complete");
    fireEvent.change(select, { target: { value: "ping" } });
    expect(onChange.mock.calls[1][0]).toMatchObject({ key: "r", raceStrategy: "ping" });
    expect(compileFlow({ ...newFlow({ model: "m", kind: "race", race: [newStep({ backend_id: 1 }), newStep({ backend_id: 2 })] }), raceStrategy: "ping" }, byId).input?.race_strategy).toBe("ping");
  });
});

describe("free placement & Auto-Arrange", () => {
  it("stores tidy positions for every block of the view when Auto-Arrange is pressed", () => {
    const flows = ["a", "b"].map((k) => newFlow({ key: k, model: k, triggerPos: { x: 0, y: 0 }, primary: newStep({ key: `${k}1`, backend_id: 1, pos: { x: 10, y: 10 } }) }));
    render(<FlowCanvas flows={flows} dirtyKeys={new Set()} activeKey={null} backends={backends} allModels={[]} savingKey={null} onChange={() => {}} onActivate={() => {}} onSave={() => {}} onDiscard={() => {}} onDelete={() => {}} onOpenBuilder={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Auto-Arrange" }));
    const stored = JSON.parse(window.localStorage.getItem("rmt-flow-positions") ?? "{}") as Record<string, { x: number; y: number }>;
    expect(stored[nodeId.trigger("a")].y).not.toBe(stored[nodeId.trigger("b")].y);
    expect(stored[nodeId.step("a", "a1")]).toEqual({ x: COLUMN_X[1], y: stored[nodeId.trigger("a")].y });
  });

  it("keeps a saved draft's blocks where the user put them (positions move to the saved rule's node ids)", async () => {
    const draft = newFlow({ key: "d1", model: "m", triggerPos: { x: 900, y: 700 }, primary: newStep({ key: "p", backend_id: 1, pos: { x: 1400, y: 640 } }) });
    const onSave = vi.fn(async () => route({ id: 12, fallback_backend_id: null, fallback_upstream_model: null, timeout_seconds: null }));
    render(<FlowCanvas flows={[draft]} dirtyKeys={new Set(["d1"])} activeKey="d1" backends={backends} allModels={[]} savingKey={null} onChange={() => {}} onActivate={() => {}} onSave={onSave} onDiscard={() => {}} onDelete={() => {}} onOpenBuilder={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /Save rule/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    await waitFor(() => expect(JSON.parse(window.localStorage.getItem("rmt-flow-positions") ?? "{}")).toEqual({ [nodeId.trigger("route-12")]: { x: 900, y: 700 }, [nodeId.step("route-12", "r12-primary")]: { x: 1400, y: 640 } }));
  });
});

describe("Smart Auto-Routing as a deletable default rule", () => {
  it("shows the default rule as a card on the canvas with a delete button", () => {
    const onDelete = vi.fn();
    render(<FlowCanvas flows={[]} dirtyKeys={new Set()} activeKey={null} backends={backends} allModels={[]} savingKey={null} onChange={() => {}} onActivate={() => {}} onSave={() => {}} onDiscard={() => {}} onDelete={() => {}} onOpenBuilder={() => {}} autoRouting={{ enabled: true, models: 3, servers: 2, onDelete }} />);
    const card = screen.getByTestId("auto-routing-node");
    expect(card).toHaveTextContent("* (Any Discovered Model — Smart Auto-Route)");
    expect(card).toHaveTextContent("Auto-Route Pool (Lowest-Latency Online Server Hosting Model)");
    expect(AUTO_NODE_ID).toBe("auto:route");
    fireEvent.click(within(card).getByLabelText("Delete the Smart Auto-Routing rule"));
    expect(onDelete).toHaveBeenCalled();
  });

  it("deletes it after a confirmation and offers + Restore Default Auto-Routing Rule in the banner", async () => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    let gateway = { name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], public_base_url: null, allow_v1_on_admin_port: true, require_api_keys: false, emulate_requested_model: true, log_chat_content: false, admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null, smart_auto_routing_enabled: true };
    const puts: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/auth/setup-status") return json({ needs_setup: false });
        if (url === "/api/auth/me") return json({ id: 1, username: "admin", role: "admin", is_active: true, can_manage_routes: true, allowed_backends: ["*"], allowed_models: ["*"] });
        if (url === "/api/admin/routes") return json([]);
        if (url === "/api/admin/backends") return json(backends);
        if (url === "/api/admin/gateway") {
          if (init?.method === "PUT") {
            puts.push(JSON.parse(String(init.body)));
            gateway = { ...gateway, ...JSON.parse(String(init.body)) };
          }
          return json(gateway);
        }
        return json({ detail: "not found" }, 404);
      }),
    );
    render(
      <MemoryRouter>
        <AuthProvider>
          <ToastProvider>
            <RoutesPage />
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>,
    );
    const card = await screen.findByTestId("auto-rule-card");
    fireEvent.click(within(card).getByRole("button", { name: "Delete Smart Auto-Routing rule" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete rule" }));
    const banner = await screen.findByTestId("strict-routing-banner");
    expect(banner).toHaveTextContent(STRICT_ROUTING_SUMMARY);
    fireEvent.click(within(banner).getByRole("button", { name: /Details/ }));
    expect(within(banner).getByTestId("strict-routing-details")).toHaveTextContent(STRICT_ROUTING_BANNER);
    expect(screen.queryByTestId("auto-rule-card")).toBeNull();
    fireEvent.click(within(banner).getByRole("button", { name: /Restore Default Auto-Routing Rule/ }));
    expect(await screen.findByTestId("auto-rule-card")).toBeInTheDocument();
    expect(puts).toEqual([{ smart_auto_routing_enabled: false }, { smart_auto_routing_enabled: true }]);
  });
});

describe("Test Request with reasoning models", () => {
  const run = (over: Partial<TestRun>): TestRun => ({ model: "qwen3.8", prompt: "hi", status: "done", requested: "qwen3.8", flowKey: null, events: [], text: "", reasoning: "", result: { request_id: "r", requested_model: "qwen3.8", status_code: 200, completion_tokens: 128 } as TestRun["result"], error: null, ...over });

  it("splits inline <think> blocks from the answer", () => {
    expect(splitThinking("<think>Let me see.</think>\n\nHello!")).toEqual({ reasoning: "Let me see.", answer: "Hello!" });
    expect(splitThinking("<think>still thinking")).toEqual({ reasoning: "still thinking", answer: "" });
    expect(splitThinking("plain")).toEqual({ reasoning: "", answer: "plain" });
  });

  it("shows reasoning and answer separately and never claims no text came back when tokens were generated", () => {
    const { rerender } = render(<TestResult test={run({ reasoning: "Thinking hard.", text: "Hello!" })} />);
    expect(screen.getByTestId("test-reasoning")).toHaveTextContent("Reasoning / Thought");
    expect(screen.getByLabelText("Reasoning text")).toHaveTextContent("Thinking hard.");
    expect(screen.getByTestId("test-preview")).toHaveTextContent("Hello!");
    rerender(<TestResult test={run({ reasoning: "Only thoughts, cut off by the token limit" })} />);
    expect(screen.getByTestId("test-preview")).toHaveTextContent("only reasoning came back");
    expect(screen.getByTestId("test-preview")).not.toHaveTextContent("No text came back.");
    rerender(<TestResult test={run({})} />);
    expect(screen.getByTestId("test-preview")).toHaveTextContent("generated 128 completion tokens but no visible text");
  });
});

describe("Kiosk Display Mode settings", () => {
  // slow: the whole Settings page through every kiosk option (see timeouts.ts)
  it("is off by default, hides API keys by default and generates a 10-digit passcode shown once", async () => {
    let current = {
      name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], public_base_url: null, allow_v1_on_admin_port: true, require_api_keys: true, emulate_requested_model: true, log_chat_content: false,
      smart_auto_routing_enabled: true, kiosk_enabled: false, kiosk_show_users: true, kiosk_shown_users: [1] as number[], kiosk_show_keys: false, kiosk_hidden_keys: [] as number[], kiosk_show_models: true, kiosk_show_tags: false, kiosk_show_hardware: false, kiosk_auto_fit: true, topology_max_lanes: 5, kiosk_passcode_set: false, kiosk_passcode_set_at: null as string | null,
      admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/admin/gateway/kiosk-passcode") {
          current = { ...current, kiosk_passcode_set: true, kiosk_passcode_set_at: "2026-11-17T10:00:00Z" };
          return json({ passcode: "4829103847", set_at: current.kiosk_passcode_set_at });
        }
        if (url === "/api/admin/gateway" && init?.method === "PUT") current = { ...current, ...JSON.parse(String(init.body)) };
        if (url === "/api/admin/users") return json([{ id: 1, username: "admin" }, { id: 2, username: "secret-bob" }]);
        if (url === "/api/admin/keys") return json([]);
        if (url === "/api/kiosk/status") return json({ enabled: current.kiosk_enabled, passcode_set: current.kiosk_passcode_set, unlocked: false, gateway_name: "RMT" });
        return json(current);
      }),
    );
    render(
      <MemoryRouter>
        <ToastProvider>
          <Settings />
        </ToastProvider>
      </MemoryRouter>,
    );
    const kiosk = await screen.findByRole("switch", { name: "Enable Kiosk Mode (/kioskTopology)" }, SLOW_WAIT); // the Settings page's first render
    expect(kiosk).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("switch", { name: "Show API Keys on Kiosk" })).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("switch", { name: "Show Users on Kiosk" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("switch", { name: "Show Cable Labels on Kiosk" })).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("switch", { name: "Show Hardware Metrics on Kiosk" })).toHaveAttribute("aria-checked", "false");
    fireEvent.click(kiosk);
    await waitFor(() => expect(screen.getByRole("switch", { name: "Enable Kiosk Mode (/kioskTopology)" })).toHaveAttribute("aria-checked", "true"));
    // "Show Specific Users on Kiosk": ticked = shown, unticked = hidden
    expect(await screen.findByText("Show Specific Users on Kiosk")).toBeInTheDocument();
    expect(screen.queryByText(/Hide specific \(sensitive\) users/)).toBeNull();
    expect(screen.getByLabelText("Show admin on the kiosk")).toHaveAttribute("aria-checked", "true");
    expect(screen.getByLabelText("Show secret-bob on the kiosk")).toHaveAttribute("aria-checked", "false");
    fireEvent.click(screen.getByLabelText("Show secret-bob on the kiosk"));
    await waitFor(() => expect(current.kiosk_shown_users).toEqual([1, 2]));
    fireEvent.click(await screen.findByRole("button", { name: "Deselect All" }));
    await waitFor(() => expect(current.kiosk_shown_users).toEqual([]));
    // one click for every user instead of ticking each box
    fireEvent.click(await screen.findByRole("button", { name: "Select All" }));
    await waitFor(() => expect(current.kiosk_shown_users).toEqual([1, 2]));
    // Max Connection Visuals: one save once the slider rests
    fireEvent.change(screen.getByLabelText("Max Connection Visuals"), { target: { value: "8" } });
    expect(screen.getByTestId("max-lanes-value")).toHaveTextContent("8");
    await waitFor(() => expect(current.topology_max_lanes).toBe(8), SLOW_WAIT); // the slider saves 400 ms after it rests
    fireEvent.click(screen.getByRole("switch", { name: "Show Cable Labels on Kiosk" }));
    await waitFor(() => expect(current.kiosk_show_tags).toBe(true));
    fireEvent.click(screen.getByRole("switch", { name: "Show Hardware Metrics on Kiosk" }));
    await waitFor(() => expect(current.kiosk_show_hardware).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: /Generate 10-Digit Passcode/ }));
    expect(await screen.findByTestId("kiosk-passcode")).toHaveTextContent("4829103847");
    expect(await screen.findByText(/Only its hash is stored/)).toBeInTheDocument();
  }, SLOW_TEST);
});

describe("light mode", () => {
  it("renders the graphs in the app's theme, not the operating system's", async () => {
    applyTheme("light");
    const { container } = render(
      <TopologyGraph backends={[]} modelsByBackend={{}} totalModels={0} edges={{}} inFlight={[]} now={0} activeStreams={0} rpm={0} totalRequests={0} totalTokens={0} requestsByBackend={{}} mode={null} apiKeys={[]} keysSeen={{}} users={[]} usersSeen={{}} anonymousRequests={0} showKeys={false} showUsers={false} userFilter={null} />,
    );
    const flow = container.querySelector(".react-flow")!;
    expect(flow.classList.contains("light")).toBe(true);
    expect(document.documentElement.dataset.theme).toBe("light");
    await act(async () => applyTheme("dark"));
    await waitFor(() => expect(flow.classList.contains("dark")).toBe(true));
  });
});
