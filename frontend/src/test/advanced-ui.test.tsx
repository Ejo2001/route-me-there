import type { ComponentProps } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AdvancedSettingsDrawer } from "@/components/AdvancedSettingsDrawer";
import { FlowCanvas } from "@/components/FlowCanvas";
import { ArmEdge, TopologyGraph, type TopologyGraphProps } from "@/components/TopologyGraph";
import { MASK } from "@/lib/advanced";
import type { Backend, TargetSettings } from "@/lib/api";
import { initialRealtimeState, realtimeReducer, type BackendLive, type LiveEvent } from "@/lib/events";
import { newFlow, newStep, type Flow } from "@/lib/flow";
import { SLOW_TEST } from "@/test/timeouts";

/** The visible text of a combobox's groups: [heading, ...options with their tags]. */
function groupsOf(input: HTMLElement): string[][] {
  fireEvent.focus(input);
  const list = document.getElementById(input.getAttribute("aria-controls")!)!;
  return within(list)
    .queryAllByTestId("model-group")
    .map((g) => [document.getElementById(g.getAttribute("aria-labelledby")!)!.textContent!, ...[...g.querySelectorAll("[role=option]")].map((o) => o.textContent!)]);
}

const backend: Backend = {
  id: 1, name: "gpu-node-1", provider_type: "vllm", base_url: "http://gpu:8000", health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["qwen3"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};

function drawer(settings: TargetSettings | null, extra: Partial<ComponentProps<typeof AdvancedSettingsDrawer>> = {}) {
  const onApply = vi.fn();
  render(<AdvancedSettingsDrawer open onOpenChange={() => {}} target="Route to Server (target) · gpu-node-1" backend={backend} settings={settings} onApply={onApply} {...extra} />);
  return onApply;
}

describe("<AdvancedSettingsDrawer />", () => {
  // slow: the Advanced Settings drawer's first render in this file (see timeouts.ts)
  it("switches a parameter on with override as the default mode and applies it", () => {
    const onApply = drawer(null);
    fireEvent.click(screen.getByLabelText("Set Temperature"));
    expect(screen.getByLabelText("Temperature mode")).toHaveValue("override");
    expect(screen.getAllByRole("option", { name: "Override" }).length).toBeGreaterThan(0);
    fireEvent.change(screen.getByLabelText("Temperature value"), { target: { value: "0.2" } });
    fireEvent.change(screen.getByLabelText("Thinking level"), { target: { value: "off" } });
    expect(screen.getByTestId("thinking-note")).toHaveTextContent("enable_thinking");
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onApply).toHaveBeenCalledWith({ v: 1, params: [{ name: "temperature", value: 0.2, mode: "override" }], thinking: { level: "off", mode: "override" } });
  }, SLOW_TEST);

  it("blocks invalid values, denied headers and bad JSON with an explanation", () => {
    drawer(null);
    fireEvent.click(screen.getByLabelText("Set Temperature"));
    fireEvent.change(screen.getByLabelText("Temperature value"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Add header" }));
    fireEvent.change(screen.getByLabelText("Header 1 name"), { target: { value: "Authorization" } });
    fireEvent.change(screen.getByLabelText("Extra body (JSON)"), { target: { value: "{" } });
    const blockers = screen.getByTestId("submit-blockers");
    expect(blockers).toHaveTextContent("Temperature: 0 to 2");
    expect(blockers).toHaveTextContent('"Authorization" is set by RMT itself');
    expect(blockers).toHaveTextContent("Extra body is not valid JSON");
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
  });

  it("keeps a stored header masked, needs a new value after a rename and offers Copy to all members", () => {
    const onCopy = vi.fn();
    const onApply = drawer({ v: 1, headers: [{ name: "X-Tenant", value: MASK, ref: "7:b1" }] }, { onCopyToMembers: onCopy, memberCount: 3 });
    expect(screen.getByLabelText("Header 1 value")).toHaveTextContent(`${MASK} stored`);
    fireEvent.click(screen.getByRole("button", { name: "Copy to all members (3)" }));
    expect(onCopy).toHaveBeenCalledWith({ v: 1, headers: [{ name: "X-Tenant", value: MASK, ref: "7:b1" }] });
    fireEvent.change(screen.getByLabelText("Header 1 name"), { target: { value: "X-Other" } });
    expect(screen.getByLabelText("Header 1 value")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
    expect(onApply).not.toHaveBeenCalled();
  });
});

describe("advanced settings on the canvas", () => {
  // React Flow keeps blocks hidden until it has measured them (never, in jsdom), so they have no accessible names:
  // the buttons inside are found by their aria-label.
  const canvas = (flows: Flow[], backends: Backend[] = [backend]) => {
    const onChange = vi.fn<(flow: Flow) => void>();
    render(<FlowCanvas flows={flows} dirtyKeys={new Set()} activeKey={null} backends={backends} allModels={["qwen3"]} savingKey={null} onChange={onChange} onActivate={vi.fn()} onSave={vi.fn()} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />);
    return onChange;
  };

  it("puts a labelled Advanced settings button on every server block, a summary on tuned ones, and opens the drawer from it", () => {
    const settings: TargetSettings = { v: 1, params: [{ name: "temperature", value: 0.2, mode: "override" }], thinking: { level: "off", mode: "override" }, headers: [{ name: "X-Tenant", value: MASK, ref: "7:primary" }, { name: "X-Other", value: MASK, ref: "7:primary" }] };
    const onChange = canvas([newFlow({ key: "f1", model: "assist", primary: newStep({ key: "p", backend_id: 1, settings }), fallback: newStep({ key: "b", backend_id: 1 }) })]);
    const buttons = screen.getAllByLabelText("Advanced settings");
    expect(buttons).toHaveLength(2); // the target and its fallback
    for (const b of buttons) {
      expect(b.tagName).toBe("BUTTON");
      expect(b).toHaveTextContent("Advanced settings"); // a label, not an icon only
    }
    const summaries = screen.getAllByTestId("settings-summary");
    expect(summaries.map((s) => s.textContent)).toEqual(["Thinking off · temp 0.2 · 2 headers"]);
    for (const leak of ["X-Tenant", "X-Other", MASK]) expect(document.body.textContent).not.toContain(leak);
    fireEvent.click(buttons[0]);
    const sheet = screen.getByTestId("advanced-settings");
    expect(within(sheet).getByLabelText("Thinking level")).toHaveValue("off");
    fireEvent.change(within(sheet).getByLabelText("Thinking level"), { target: { value: "" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "Apply" }));
    expect(onChange.mock.calls.at(-1)![0].primary?.settings).toEqual({ v: 1, params: settings.params, headers: settings.headers });
  });

  it("gives every group member its own labelled button and summary", () => {
    const flow = newFlow({ key: "g", model: "assist", kind: "group", group: { key: "grp", members: [newStep({ key: "m1", backend_id: 1, settings: { v: 1, extra_body: { top_a: 0.1 } } }), newStep({ key: "m2", backend_id: 1 })] } });
    canvas([flow]);
    expect(screen.getByLabelText("Advanced settings for group server 1")).toHaveTextContent("Advanced settings");
    expect(screen.getByLabelText("Advanced settings for group server 2")).toHaveTextContent("Advanced settings");
    expect(screen.getAllByTestId("settings-summary").map((s) => s.textContent)).toEqual(["extra body"]);
  });

  it("keeps a server's settings when Race with… puts a Race block in front of it", () => {
    const settings: TargetSettings = { v: 1, thinking: { level: "off", mode: "override" }, headers: [{ name: "X-Tenant", value: MASK, ref: "7:primary" }] };
    const onChange = canvas([newFlow({ key: "f1", model: "assist", primary: newStep({ key: "p", backend_id: 1, settings }) })]);
    fireEvent.click(screen.getByText("Race with…"));
    const raced = onChange.mock.calls.at(-1)![0];
    expect(raced.kind).toBe("race");
    expect(raced.race.map((s) => s.settings ?? null)).toEqual([settings, null]);
  });

  describe("a card for every other request type next to a text-to-speech card", () => {
    const llm: Backend = { ...backend, capabilities: ["chat", "completions", "embeddings", "tts", "image"], discovered_models: ["qwen3"] };
    const piper: Backend = { ...backend, id: 2, name: "piper", provider_type: "piper", capabilities: ["tts"], discovered_models: ["en_US-lessac"] };
    const cards = () => [
      newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 1 }) }),
      newFlow({ key: "c", model: "assistant", trigger: "h", appliesTo: ["tts"], primary: newStep({ key: "q", backend_id: 2 }) }),
    ];
    const drawerOf = (index: number) => {
      fireEvent.click(screen.getAllByLabelText("Advanced settings")[index]);
      return screen.getByTestId("advanced-settings");
    };

    it("tells the LLM card what it is sent, not the speech the other card handles", () => {
      canvas(cards(), [llm, piper]);
      const sheet = drawerOf(0);
      expect(sheet).toHaveTextContent("Route to Server (target) · gpu-node-1 · rule assistant.");
      expect(sheet).toHaveTextContent("chat and completions get parameters, thinking (chat only), custom headers and extra body; image gets custom headers and extra body.");
      expect(sheet).not.toHaveTextContent("text-to-speech");
      expect(within(sheet).getAllByTestId("chat-only-note").map((n) => n.textContent)).toEqual([
        "Chat and completions only: this target's image requests never get them.",
        "Chat only: this target's completions and image requests never get it.",
      ]);
    });

    it("shows the speech card the text-to-speech layout", () => {
      canvas(cards(), [llm, piper]);
      const sheet = drawerOf(1);
      expect(sheet).toHaveTextContent("Applied to the text-to-speech requests RMT sends to this target: custom headers and extra body.");
      expect(within(sheet).getByTestId("media-target-note")).toBeInTheDocument();
      expect(within(sheet).queryByLabelText("Set Temperature")).toBeNull();
    });

    it("suggests the names of a server under what its card is sent", () => {
      // a server for speech and images on the card for every other type: speech goes to the Piper card, so its names
      // come under Images, never under Text to speech
      const studio: Backend = { ...backend, id: 3, name: "studio", provider_type: "openai_compat", capabilities: ["tts", "image"], discovered_models: ["studio-1"] };
      canvas([newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 3 }) }), cards()[1]], [studio, piper]);
      expect(groupsOf(screen.getAllByLabelText("Model on this server")[0]).map((g) => g[0])).toEqual(["Images"]);
      expect(groupsOf(screen.getAllByLabelText("Model on this server")[1]).map((g) => g[0])).toEqual(["Text to speech"]);
    });
  });
});

describe("tuned legs on the topology", () => {
  const ev = (type: string, payload: Record<string, unknown>): LiveEvent => ({ type, ts: 1, request_id: "r1", model: "assist", ...payload });
  const live: BackendLive = { id: 1, name: "gpu-node-1", provider_type: "vllm", status: "ONLINE", latency_ms: 5, wol_enabled: false, mac_address: null };

  it("remembers per server what a ROUTE_DECISION tuned and marks that leg only", () => {
    let state = realtimeReducer(initialRealtimeState, { type: "event", event: ev("REQUEST_STARTED", {}), now: 1000 });
    state = realtimeReducer(state, { type: "event", event: ev("ROUTE_DECISION", { backend_id: 1, routing_mode: "race", applied_params: ["temperature", "thinking"], applied_headers: 2 }), now: 1001 });
    state = realtimeReducer(state, { type: "event", event: ev("ROUTE_DECISION", { backend_id: 2, routing_mode: "race" }), now: 1002 });
    expect(state.inFlight.r1.tuned).toEqual({ 1: { params: ["temperature", "thinking"], headers: 2 } });
    const base: TopologyGraphProps = {
      backends: [live], modelsByBackend: {}, totalModels: 0, edges: {}, inFlight: [state.inFlight.r1], now: 2000, activeStreams: 0, rpm: 0, totalRequests: 0,
      totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {}, anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null,
    };
    const { unmount } = render(<TopologyGraph {...base} />);
    expect(screen.getByTestId("backend-tuned-1")).toHaveTextContent("tuned");
    unmount();
    render(<TopologyGraph {...base} showModels={false} />);
    expect(screen.queryByTestId("backend-tuned-1")).toBeNull();
  });

  it("adds the tuned mark to the cable tag", () => {
    const props = (tuned?: string) => ({ id: "arm", source: "gateway", target: "backend-1", sourceX: 0, sourceY: 0, targetX: 500, targetY: 0, data: { lift: 40, phase: "request", requestLabel: "assist", responseLabel: "assist", elapsed: "1.0s", fallback: false, title: "", routed: true, tuned } }) as unknown as ComponentProps<typeof ArmEdge>;
    const { container, unmount } = render(<svg><ArmEdge {...props("temperature")} /></svg>);
    expect(container.querySelector("g.cable-tag")?.getAttribute("data-tuned")).toBe("true");
    expect(screen.getByTestId("tuned-badge")).toHaveTextContent("⚙ tuned");
    unmount();
    render(<svg><ArmEdge {...props()} /></svg>);
    expect(screen.queryByTestId("tuned-badge")).toBeNull();
  });
});
