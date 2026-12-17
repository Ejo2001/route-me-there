import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { FlowCanvas, PALETTE } from "@/components/FlowCanvas";
import { ModelCombobox } from "@/components/ModelCombobox";
import type { Backend } from "@/lib/api";
import { CATCH_ALL, CATCH_ALL_LABEL, layoutFlow, newFlow, newStep, standaloneBlock, type Flow } from "@/lib/flow";
import { SLOW_TEST } from "@/test/timeouts";

const backend = (id: number, name: string): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["bonsai-2:27b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});
const backends = [backend(1, "gpu-node-1")];

function renderCanvas(flows: Flow[], over: { activeKey?: string | null; dirtyKeys?: Set<string> } = {}) {
  const handlers = {
    onChange: vi.fn<(flow: Flow) => void>(),
    onActivate: vi.fn<(key: string | null) => void>(),
    onSave: vi.fn<(flow: Flow) => void>(),
    onDiscard: vi.fn<(flow: Flow) => void>(),
    onDelete: vi.fn<(flow: Flow) => void>(),
    onOpenBuilder: vi.fn<() => void>(),
  };
  render(<FlowCanvas flows={flows} dirtyKeys={over.dirtyKeys ?? new Set<string>()} activeKey={over.activeKey ?? null} backends={backends} allModels={["bonsai-2:27b"]} savingKey={null} {...handlers} />);
  return handlers;
}

describe("<FlowCanvas />", () => {
  // slow: the canvas's first render in this file, then a whole new rule (see timeouts.ts)
  it("starts empty with the palette and creates a new rule from the trigger block", () => {
    const props = renderCanvas([]);
    for (const block of PALETTE) expect(screen.getByRole("button", { name: `Add ${block.title}` })).toBeInTheDocument();
    // friendly empty state that explains Smart Auto-Routing
    expect(screen.queryByText("The canvas is empty on purpose.")).toBeNull();
    const empty = screen.getByTestId("empty-canvas");
    expect(empty).toHaveTextContent("All discovered models are automatically routed via /v1.");
    expect(empty).toHaveTextContent("If multiple servers host the same model, RMT automatically routes to the lowest-latency online server and fails over if one goes down.");
    expect(empty).toHaveTextContent("Drag a block from the left palette to create custom model remappings, fallbacks, Wake-on-LAN rules, or multi-server races.");
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("No custom rules yet: smart auto-routing handles everything.");
    fireEvent.click(screen.getByRole("button", { name: "Add Incoming Model Request" }));
    expect(props.onChange).toHaveBeenCalledTimes(1);
    const created = props.onChange.mock.calls[0][0] as Flow;
    expect(created).toMatchObject({ routeId: null, model: "", kind: "direct", primary: null });
    expect(props.onActivate).toHaveBeenCalledWith(created.key);
    // "Route to Server" and "Race Servers" land on their own: no trigger is attached to them
    fireEvent.click(screen.getByRole("button", { name: "Add Route to Server" }));
    const server = props.onChange.mock.calls[1][0] as Flow;
    expect(server).toMatchObject({ standalone: true, kind: "direct", routeId: null, workspace: "Default" });
    expect(server.primary).not.toBeNull();
    expect(layoutFlow(server, 0).nodes.map((n) => n.type)).toEqual(["server"]);
    fireEvent.click(screen.getByRole("button", { name: "Add Race Multiple Servers (Fastest Wins)" }));
    const race = props.onChange.mock.calls[2][0] as Flow;
    expect(race).toMatchObject({ standalone: true, kind: "race", race: [] });
    expect(layoutFlow(race, 0).nodes.map((n) => n.type)).toEqual(["race"]);
    expect(layoutFlow(race, 0).edges).toEqual([]);
  }, SLOW_TEST);

  it("never attaches palette blocks to the selected rule and shows the live sentence with a save button", () => {
    const flow = newFlow({ key: "f1", model: "bonsai-2:27b", primary: newStep({ backend_id: 1 }) });
    const props = renderCanvas([flow], { activeKey: "f1", dirtyKeys: new Set(["f1"]) });
    expect(screen.getByTestId("flow-readout")).toHaveTextContent("If requested model == bonsai-2:27b ➔ send to gpu-node-1 (error if unavailable).");
    fireEvent.click(screen.getByRole("button", { name: "Add Route to Server" }));
    const next = props.onChange.mock.calls[0][0] as Flow;
    expect(next.key).not.toBe("f1"); // the selected rule is left alone
    expect(next).toMatchObject({ standalone: true, fallback: null });
    fireEvent.click(screen.getByRole("button", { name: "Add Race Multiple Servers (Fastest Wins)" }));
    const race = props.onChange.mock.calls[1][0] as Flow;
    expect(race.key).not.toBe("f1");
    expect(race).toMatchObject({ standalone: true, kind: "race", race: [] });
    // saving always names the workspace the rule is filed under
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    expect(props.onSave).toHaveBeenCalledWith({ ...flow, workspace: "Default" });
  });

  it("explains a standalone block and lets it be discarded, but not saved", () => {
    const alone = standaloneBlock("server", "Test 2");
    const props = renderCanvas([alone], { activeKey: alone.key, dirtyKeys: new Set([alone.key]) });
    const readout = screen.getByTestId("flow-readout");
    expect(readout).toHaveTextContent("Standalone Route to Server block: not part of a rule yet.");
    expect(readout).toHaveTextContent("This block has no trigger yet: add an Incoming Model Request block and drag its Route to ➔ port onto this block.");
    expect(screen.getByRole("button", { name: "Save rule" })).toBeDisabled();
    // a block waiting for its trigger is not counted as a rule
    expect(screen.getByRole("tab", { name: /All Flows 0/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(props.onDiscard).toHaveBeenCalledWith(alone);
  });
});


describe("<FlowCanvas /> UX", () => {
  it("draws every block's target port as a plain dot while no wire is dragged (no drop area over the block)", () => {
    const block = { ...standaloneBlock("server", "Default", { x: 600, y: 0 }), primary: newStep({ key: "p", backend_id: 1 }) };
    renderCanvas([block]);
    const dot = document.querySelector<HTMLElement>(`.react-flow__node[data-id="${block.key}:step:p"] .react-flow__handle[data-handleid="in"]`)!;
    expect(dot.style.width).toBe("16px");
    expect(dot.style.opacity).toBe("1");
    expect(dot).not.toHaveAttribute("data-connect-target");
    expect(document.querySelector('.react-flow__handle[data-handleid="in-area"]')).toBeNull();
  });

  it("lists Any Model (*) as the very first trigger option (the trigger block's combobox)", () => {
    // React Flow does not lay nodes out in jsdom, so the trigger's dropdown is exercised directly.
    render(<ModelCombobox value="" onChange={() => {}} options={[CATCH_ALL, "bonsai-2:27b", "gemma4:12b"]} labels={{ [CATCH_ALL]: CATCH_ALL_LABEL }} aria-label="Requested model" />);
    fireEvent.focus(screen.getByRole("combobox", { name: "Requested model" }));
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options[0]).toBe("* (Any Model — Catch-All)");
    expect(options.slice(1)).toEqual(["bonsai-2:27b", "gemma4:12b"]);
    // typing filters discovered models but keeps the catch-all pinned on top
    fireEvent.change(screen.getByRole("combobox", { name: "Requested model" }), { target: { value: "gem" } });
    expect(screen.getAllByRole("option").map((o) => o.textContent)[0]).toBe("* (Any Model — Catch-All)");
  });

  it("never applies a suggestion while a custom name is typed: Enter or a click commits", () => {
    const onChange = vi.fn<(v: string) => void>();
    const onCommit = vi.fn<(v: string) => void>();
    const { rerender } = render(<ModelCombobox value="" onChange={onChange} onCommit={onCommit} options={["Load", "Load_balanced"]} aria-label="Add a model" />);
    const input = screen.getByRole("combobox", { name: "Add a model" });
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "Load" } });
    expect(onChange).toHaveBeenLastCalledWith("Load");
    expect(onCommit).not.toHaveBeenCalled(); // an exact match is not applied on its own
    rerender(<ModelCombobox value="Load_" onChange={onChange} onCommit={onCommit} options={["Load", "Load_balanced"]} aria-label="Add a model" />);
    expect(screen.getAllByRole("option").every((o) => o.getAttribute("aria-selected") === "false")).toBe(true);
    rerender(<ModelCombobox value="Load_2" onChange={onChange} onCommit={onCommit} options={["Load", "Load_balanced"]} aria-label="Add a model" />);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onCommit).toHaveBeenCalledTimes(1);
    expect(onCommit).toHaveBeenLastCalledWith("Load_2"); // the typed custom name, not the first suggestion
    // Enter on a suggestion the user arrowed to takes that suggestion
    rerender(<ModelCombobox value="Load" onChange={onChange} onCommit={onCommit} options={["Load", "Load_balanced"]} aria-label="Add a model" />);
    fireEvent.focus(input);
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onCommit).toHaveBeenLastCalledWith("Load_balanced");
  });

  it("names the seven building blocks with step numbers and toggles fullscreen with the button and Esc", () => {
    const flow = newFlow({ key: "f1", model: "", primary: newStep({ backend_id: 1 }) });
    renderCanvas([flow], { activeKey: "f1" });
    expect(PALETTE.map((b) => [b.step, b.title])).toEqual([[1, "Incoming Model Request"], [2, "Route to Server"], [3, "Race Multiple Servers (Fastest Wins)"], [4, "Test Request (Live Simulator)"], [5, "Timeout Switch (If Slow ➔ Reroute)"], [6, "Group (Backup Servers)"], [7, "Load Balancer"]]);
    expect(screen.getAllByText(/If Offline \/ Fails ➔/).length).toBeGreaterThanOrEqual(1); // palette hint explains the fallback port
    const canvas = screen.getByTestId("flow-canvas");
    expect(canvas.parentElement?.parentElement).not.toHaveAttribute("data-fullscreen");
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    expect(screen.getByRole("button", { name: "Exit fullscreen" })).toHaveAttribute("aria-pressed", "true");
    expect(document.querySelector("[data-fullscreen]")).not.toBeNull();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(document.querySelector("[data-fullscreen]")).toBeNull();
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument();
  });
});
