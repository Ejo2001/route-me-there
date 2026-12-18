import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Backend } from "@/lib/api";
import { newFlow, newStep, nodeId } from "@/lib/flow";

// React Flow itself refuses a wire `isValidConnection` rejects (a Test Request's wire into a block's input, or a
// block's wire into a trigger's Test Input): onConnect never runs for it. The canvas answers it in onConnectEnd, with
// the reason every other refusal gives in the readout. React Flow cannot be dragged in jsdom: its props are captured.
const captured = vi.hoisted(() => ({ props: null as Record<string, unknown> | null }));
vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  const Spy = (props: ComponentProps<typeof actual.ReactFlow>) => {
    captured.props = props as Record<string, unknown>;
    return <actual.ReactFlow {...props} />;
  };
  return { ...actual, ReactFlow: Spy };
});
const { FlowCanvas, wireFits } = await import("@/components/FlowCanvas");

const backend: Backend = {
  id: 1, name: "gpu-box", provider_type: "llamacpp", base_url: "http://gpu:8080", health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["m"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};

type End = (event: MouseEvent, state: Record<string, unknown>) => void;
const end = () => captured.props!.onConnectEnd as End | undefined;
const drop = (from: string, fromHandle: string, to: string, toHandle: string, isValid: boolean | null) =>
  act(() => end()!(new MouseEvent("mouseup"), { isValid, fromNode: { id: from }, fromHandle: { id: fromHandle }, toNode: { id: to }, toHandle: { id: toHandle } }));

beforeEach(() => window.localStorage.clear());

describe("wires React Flow refuses on its own", () => {
  const setup = () => {
    const flow = newFlow({ key: "f1", model: "m", primary: newStep({ key: "p", backend_id: 1 }) });
    const onChange = vi.fn();
    render(<FlowCanvas flows={[flow]} dirtyKeys={new Set()} activeKey={null} backends={[backend]} allModels={["m"]} savingKey={null} onChange={onChange} onActivate={vi.fn()} onSave={vi.fn()} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" })); // no rule selected: not wired anywhere
    const test = `test:${(JSON.parse(window.localStorage.getItem("rmt-flow-test-blocks")!) as Array<{ id: string }>)[0].id}`;
    return { flow, test, onChange };
  };

  it("says why a Test Request's wire cannot go into a server block", () => {
    const { test, onChange } = setup();
    expect(wireFits({ source: test, targetHandle: "in" })).toBe(false); // React Flow never calls onConnect for it
    expect(end()).toBeTypeOf("function");
    drop(test, "out", nodeId.step("f1", "p"), "in", false);
    expect(screen.getByTestId("canvas-notice")).toHaveTextContent("A Test Request block's Send Test ➔ goes into the ⬅ Test Input port of an Incoming Model Request block.");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("says why a block's wire cannot go into a trigger's Test Input", () => {
    const { onChange } = setup();
    expect(wireFits({ source: nodeId.step("f1", "p"), targetHandle: "test" })).toBe(false);
    drop(nodeId.step("f1", "p"), "unavailable", nodeId.trigger("f1"), "test", false);
    expect(screen.getByTestId("canvas-notice")).toHaveTextContent("An Incoming Model Request block is where a rule starts");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("stays quiet for a wire dropped on empty canvas or one React Flow connected itself", () => {
    const { test } = setup();
    drop(test, "out", nodeId.step("f1", "p"), "in", null); // not over a port
    drop(test, "out", nodeId.trigger("f1"), "test", true); // valid: onConnect handles it
    expect(screen.queryByTestId("canvas-notice")).toBeNull();
  });
});
