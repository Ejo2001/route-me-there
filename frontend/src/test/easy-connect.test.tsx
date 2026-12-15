import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Backend } from "@/lib/api";
import { newFlow, newStep, nodeId, standaloneBlock } from "@/lib/flow";

// A wire is being dragged from the trigger: React Flow's connection state, as useConnection reports it mid-drag.
vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  const dragging = { inProgress: true, fromNode: { id: "h:trigger" }, fromHandle: { type: "source" } };
  return { ...actual, useConnection: (select?: (c: typeof dragging) => unknown) => (select ? select(dragging) : dragging) };
});
const { FlowCanvas } = await import("@/components/FlowCanvas");

const backend: Backend = {
  id: 1, name: "ollama", provider_type: "ollama", base_url: "http://ollama:11434", health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["m"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};

describe("easy connect: letting go of a wire anywhere on a block connects it", () => {
  it("makes a block's input port cover the whole block while a wire is dragged from another block", () => {
    const host = newFlow({ key: "h", model: "m" });
    const block = { ...standaloneBlock("server", "Default", { x: 600, y: 0 }), primary: newStep({ key: "p", backend_id: 1 }) };
    const { container } = render(<FlowCanvas flows={[host, block]} dirtyKeys={new Set()} activeKey={null} backends={[backend]} allModels={["m"]} savingKey={null} onChange={vi.fn()} onActivate={vi.fn()} onSave={vi.fn()} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />);
    const input = container.querySelector<HTMLElement>(`.react-flow__node[data-id="${nodeId.step(block.key, "p")}"] .react-flow__handle[data-handleid="in"]`)!;
    expect(input.style.width).toBe("100%");
    expect(input.style.height).toBe("100%");
    expect(input.style.opacity).toBe("0");
    // the trigger's own ports stay as they are
    const out = container.querySelector<HTMLElement>(`.react-flow__node[data-id="h:trigger"] .react-flow__handle[data-handleid="out"]`)!;
    expect(out.style.width).not.toBe("100%");
  });
});
