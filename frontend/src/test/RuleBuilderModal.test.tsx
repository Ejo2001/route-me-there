import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyOtherwise, otherwiseOf, RuleBuilderModal } from "@/components/RuleBuilderModal";
import { api, type Backend, type Route } from "@/lib/api";
import { newFlow, newStep } from "@/lib/flow";

const backend = (id: number, name: string, wol = false, models: string[] = ["gemma4:12b"]): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: wol, mac_address: wol ? "AA:BB:CC:DD:EE:FF" : null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: models, models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "2025-01-01T00:00:00Z", updated_at: "2025-01-01T00:00:00Z",
});
const backends = [backend(3, "Server 3", true, ["my-model-a"]), backend(4, "Server 4", false, ["my-model-b"])];
const byId = new Map(backends.map((b) => [b.id, b]));

afterEach(() => vi.restoreAllMocks());

describe("step 3 helpers", () => {
  it("derives and applies the OTHERWISE choice on the flow", () => {
    const direct = newFlow({ model: "m", primary: newStep({ backend_id: 3 }) });
    expect(otherwiseOf(direct)).toBe("error");
    const wake = applyOtherwise(direct, "wake", byId);
    expect(otherwiseOf(wake)).toBe("wake");
    expect(wake.primary?.wake).toBe(true);
    const noWol = applyOtherwise(newFlow({ model: "m", primary: newStep({ backend_id: 4 }) }), "wake", byId);
    expect(noWol.primary?.wake).toBe(false); // Server 4 has no WoL: cannot be woken
    const fb = applyOtherwise(wake, "fallback", byId);
    expect(otherwiseOf(fb)).toBe("fallback");
    expect(fb.fallback).not.toBeNull();
    expect(fb.primary?.wake).toBe(false);
    expect(otherwiseOf(applyOtherwise(fb, "error", byId))).toBe("error");
  });
});

describe("<RuleBuilderModal />", () => {
  it("shows the three sentence steps and refuses an incomplete rule", async () => {
    const onSaved = vi.fn();
    render(<RuleBuilderModal open onOpenChange={() => {}} initial={null} backends={backends} allModels={["my-model-a", "my-model-b"]} onSaved={onSaved} />);
    expect(screen.getByText("IF client requests model")).toBeInTheDocument();
    expect(screen.getByText("THEN route the request to")).toBeInTheDocument();
    expect(screen.getByText("IF the server is sleeping or unavailable")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Send to a specific server" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: "Return error immediately" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("rule-sentence")).toHaveTextContent("If requested model == … ➔ pick a server.");
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Choose which requested model this rule applies to.");
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("builds a race between two servers for a custom model name", async () => {
    const saved: Route = {
      id: 9, public_model_name: "my-custom-model", routing_mode: "RACE_FASTEST", primary_backend_id: null, primary_upstream_model: null, fallback_backend_id: null, fallback_upstream_model: null,
      offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [], race_strategy: "complete", timeout_seconds: null, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "",
    };
    const create = vi.spyOn(api.routes, "create").mockResolvedValue(saved);
    const onSaved = vi.fn();
    render(<RuleBuilderModal open onOpenChange={() => {}} initial={null} backends={backends} allModels={["my-model-a", "my-model-b"]} onSaved={onSaved} />);
    fireEvent.change(screen.getByLabelText("Requested model"), { target: { value: "my-custom-model" } });
    fireEvent.click(screen.getByRole("radio", { name: /Race multiple servers/ }));
    fireEvent.click(screen.getByLabelText("Race Server 3"));
    fireEvent.click(screen.getByLabelText("Race Server 4"));
    fireEvent.change(screen.getByLabelText("Model on Server 3"), { target: { value: "my-model-a" } });
    fireEvent.change(screen.getByLabelText("Model on Server 4"), { target: { value: "my-model-b" } });
    expect(screen.getByTestId("rule-sentence")).toHaveTextContent("If requested model == my-custom-model ➔ race Server 3 (my-model-a) and Server 4 (my-model-b), return the first complete answer.");
    // the win condition defaults to the fastest complete answer; switch it to the first token
    expect(screen.getByLabelText("Win condition")).toHaveValue("complete");
    fireEvent.change(screen.getByLabelText("Win condition"), { target: { value: "token" } });
    expect(screen.getByTestId("rule-sentence")).toHaveTextContent("the first server to stream a token wins");
    // Step 3: wake is available because Server 3 has Wake-on-LAN
    fireEvent.click(screen.getByRole("radio", { name: /Wake server up/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    expect(create).toHaveBeenCalledWith({
      public_model_name: "my-custom-model",
      routing_mode: "RACE_FASTEST",
      primary_backend_id: null,
      primary_upstream_model: null,
      fallback_backend_id: null,
      fallback_upstream_model: null,
      offline_policy: "WAKE_ON_DEMAND",
      fallback_wake_primary: false,
      fallback_wake_if_sleeping: false,
      is_enabled: true,
      workspace: "Default",
      race_targets: [
        { backend_id: 3, upstream_model_name: "my-model-a", priority_weight: 1, wake_if_sleeping: true, params: null },
        { backend_id: 4, upstream_model_name: "my-model-b", priority_weight: 1, wake_if_sleeping: false, params: null },
      ],
      race_strategy: "token",
      timeout_seconds: null,
      primary_params: null,
      fallback_params: null,
    });
  });

  it("edits an existing direct rule with a cross-model fallback", async () => {
    const update = vi.spyOn(api.routes, "update").mockImplementation(async (_id, input) => ({ ...input, id: 7, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "" }) as Route);
    const initial = newFlow({ key: "route-7", routeId: 7, model: "gemma4:12b", primary: newStep({ backend_id: 4 }), fallback: newStep({ backend_id: 3, upstream_model: "my-model-a" }) });
    render(<RuleBuilderModal open onOpenChange={() => {}} initial={initial} backends={backends} allModels={["gemma4:12b"]} onSaved={() => {}} />);
    expect(screen.getByRole("heading", { name: "Edit rule for gemma4:12b" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Let another server/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("rule-sentence")).toHaveTextContent("If requested model == gemma4:12b ➔ send to Server 4, and if unavailable ➔ send to Server 3 (my-model-a).");
    fireEvent.click(screen.getByLabelText("Wake the backup server if it is sleeping"));
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(update.mock.calls[0][1]).toMatchObject({ routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 4, fallback_backend_id: 3, fallback_upstream_model: "my-model-a", offline_policy: "FALLBACK_MODEL", fallback_wake_if_sleeping: true });
  });
});

describe("missing-model warning", () => {
  it("shows an amber hint next to the server picker when the server does not host the model", () => {
    const initial = newFlow({ model: "my-model-b", primary: newStep({ backend_id: 3 }) });
    const { unmount } = render(<RuleBuilderModal open onOpenChange={() => {}} initial={initial} backends={backends} allModels={["my-model-a", "my-model-b"]} onSaved={() => {}} />);
    expect(screen.getByTestId("model-missing")).toHaveTextContent("Model not on server");
    expect(screen.getByTestId("model-missing").title).toContain("Server 3");
    unmount();
    render(<RuleBuilderModal open onOpenChange={() => {}} initial={newFlow({ model: "my-model-a", primary: newStep({ backend_id: 3 }) })} backends={backends} allModels={["my-model-a"]} onSaved={() => {}} />);
    expect(screen.queryByTestId("model-missing")).toBeNull();
  });
});
