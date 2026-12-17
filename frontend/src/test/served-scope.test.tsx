import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RuleBuilderModal } from "@/components/RuleBuilderModal";
import { api, type Backend, type Route } from "@/lib/api";
import { compileFlow, flowFromRoute, isDirty, newFlow, NOT_SERVED, removeStale } from "@/lib/flow";

// A rule's applies_to only ever names what its servers serve: the form offers nothing else, a server picked later
// takes out what it does not serve (and says so), and compileFlow leaves out a type stored before its server changed.

const server = (id: number, name: string, capabilities: Backend["capabilities"]): Backend => ({
  id, name, provider_type: "openai_compat", base_url: `http://${name}:8000`, health_check_path: "/v1/models", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["narrator"], models_synced_at: null, has_api_key: false, has_webhook_token: false,
  created_at: "", updated_at: "", capabilities,
});
const piper = server(1, "piper", ["tts"]);
const studio = server(2, "studio", ["stt", "tts", "image"]);
const gpu = server(3, "gpu-box", ["chat", "completions", "embeddings"]);
const backends = [piper, studio, gpu];
const byId = new Map(backends.map((b) => [b.id, b]));

const route = (over: Partial<Route> = {}): Route =>
  ({
    id: 9, public_model_name: "narrator", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "narrator", fallback_backend_id: null, fallback_upstream_model: null,
    offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [], race_strategy: "complete",
    timeout_seconds: null, primary_backend_name: "piper", fallback_backend_name: null, created_at: "", updated_at: "", ...over,
  }) as Route;

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("compileFlow", () => {
  it("never compiles a request type none of the rule's servers serves, and says it leaves it out", () => {
    const compiled = compileFlow(flowFromRoute(route({ applies_to: ["tts", "image"] })), byId);
    expect(compiled.input?.applies_to).toEqual(["tts"]);
    expect(compiled.notes).toEqual(["Images: none of this rule's servers serves it, so saving leaves it out (that type then follows the * rule or Smart Auto-Routing)."]);
  });

  it("counts the fallback among the rule's servers, as the engine does", () => {
    const compiled = compileFlow(flowFromRoute(route({ applies_to: ["tts", "image"], fallback_backend_id: 2, fallback_upstream_model: "narrator", offline_policy: "FALLBACK_MODEL" })), byId);
    expect(compiled.input?.applies_to).toEqual(["tts", "image"]);
    expect(compiled.notes).toBeUndefined();
  });

  it("refuses a list of nothing its servers serve", () => {
    const compiled = compileFlow(flowFromRoute(route({ applies_to: ["image", "video"] })), byId);
    expect(compiled.input).toBeNull();
    expect(compiled.problems).toContain(NOT_SERVED(["image", "video"]));
  });

  it("leaves a rule without a list exactly as it was", () => {
    const compiled = compileFlow(flowFromRoute(route()), byId);
    expect(compiled.input).not.toHaveProperty("applies_to");
    expect(compiled.notes).toBeUndefined();
  });
});

describe("the rule form's Handles", () => {
  const open = (initial: ReturnType<typeof newFlow>) =>
    render(
      <MemoryRouter>
        <RuleBuilderModal open onOpenChange={() => {}} initial={initial} backends={backends} allModels={["narrator"]} onSaved={() => {}} />
      </MemoryRouter>,
    );
  const chips = () => within(screen.getByRole("group", { name: "Request types this rule handles" })).queryAllByRole("button").map((b) => [b.textContent, b.getAttribute("aria-pressed")]);

  it("offers nothing before a server is picked, then only what the picked servers serve", () => {
    open(newFlow({ model: "narrator", kind: "race", primary: null }));
    expect(chips()).toEqual([]);
    expect(screen.getByTestId("handles-pick-server")).toHaveTextContent("Pick a server first");
    fireEvent.click(screen.getByLabelText("Race piper"));
    expect(chips()).toEqual([["🔊Text to speech", "true"]]);
    expect(screen.queryByTestId("handles-pick-server")).toBeNull();
  });

  it("takes out what a newly picked server does not serve, says so, and saves without it", async () => {
    const update = vi.spyOn(api.routes, "update").mockImplementation(async (_id, input) => ({ ...route(), ...input }) as Route);
    const member = (backend_id: number) => ({ backend_id, upstream_model_name: "narrator", priority_weight: 1, wake_if_sleeping: false });
    const raced = flowFromRoute(route({ routing_mode: "RACE_FASTEST", primary_backend_id: null, primary_upstream_model: null, applies_to: ["tts", "image"], race_targets: [member(2), member(3)] }));
    open(raced);
    const text = [["💬Chat", "false"], ["📝Completions", "false"], ["🧮Embeddings", "false"]];
    expect(chips()).toEqual([...text, ["🎤Speech to text", "false"], ["🔊Text to speech", "true"], ["🖼️Images", "true"]]);
    expect(screen.queryByTestId("handles-pruned")).toBeNull();
    // studio leaves the race, piper joins: neither racer draws
    fireEvent.click(screen.getByLabelText("Race piper"));
    fireEvent.click(screen.getByLabelText("Race studio"));
    expect(screen.getByTestId("handles-pruned")).toHaveTextContent("Images was taken out of Handles: gpu-box, piper do not serve it.");
    expect(chips()).toEqual([...text, ["🔊Text to speech", "true"]]);
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(update.mock.calls[0][1].applies_to).toEqual(["tts"]);
  });

  it("never sends a type the server cannot serve even when the rule was saved with one", async () => {
    const update = vi.spyOn(api.routes, "update").mockImplementation(async (_id, input) => ({ ...route(), ...input }) as Route);
    open(flowFromRoute(route({ applies_to: ["tts", "image"], primary_backend_id: 1 })));
    expect(screen.getByTestId("handles-pruned")).toHaveTextContent("Images was taken out of Handles: piper does not serve it.");
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(update.mock.calls[0][1].applies_to).toEqual(["tts"]);
  });
});


describe("the rule form saves a rule that never had a list exactly as before", () => {
  it("sends a byte-identical payload after a request type is switched off and on again", async () => {
    const update = vi.spyOn(api.routes, "update").mockImplementation(async (_id, input) => ({ ...route(), ...input }) as Route);
    const plain = flowFromRoute(route({ public_model_name: "assistant", primary_backend_id: 3, primary_upstream_model: "llama3" }));
    const save = async () => {
      const view = render(
        <MemoryRouter>
          <RuleBuilderModal open onOpenChange={() => {}} initial={plain} backends={backends} allModels={["assistant"]} onSaved={() => {}} />
        </MemoryRouter>,
      );
      return view;
    };
    const untouched = await save();
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    untouched.unmount();
    await save();
    const chat = within(screen.getByRole("group", { name: "Request types this rule handles" })).getByRole("button", { name: /Chat/ });
    fireEvent.click(chat);
    expect(screen.getByTestId("handles-mode")).toHaveTextContent("2 request types");
    fireEvent.click(chat);
    expect(screen.getByTestId("handles-mode")).toHaveTextContent("every request type");
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update.mock.calls[1][1]).not.toHaveProperty("applies_to");
    expect(JSON.stringify(update.mock.calls[1][1])).toBe(JSON.stringify(update.mock.calls[0][1]));
  });
});

describe("follow-ups of the two fixes above", () => {
  it("a stored type taken off with Remove is a change the canvas can save", () => {
    const saved = flowFromRoute(route({ applies_to: ["tts", "image"] }));
    expect(isDirty(saved, saved, byId)).toBe(false);
    const [removed] = removeStale([saved], byId);
    expect(removed.appliesTo).toEqual(["tts"]);
    expect(isDirty(removed, saved, byId)).toBe(true);
    expect(compileFlow(removed, byId).input?.applies_to).toEqual(["tts"]);
  });

  it("ticking every type on a rule that had a list clears it, even where its fallback serves more", async () => {
    const update = vi.spyOn(api.routes, "update").mockImplementation(async (_id, input) => ({ ...route(), ...input }) as Route);
    const scoped = flowFromRoute(route({ applies_to: ["tts"], fallback_backend_id: 3, fallback_upstream_model: "llama3", offline_policy: "FALLBACK_MODEL" }));
    render(
      <MemoryRouter>
        <RuleBuilderModal open onOpenChange={() => {}} initial={scoped} backends={backends} allModels={[]} onSaved={() => {}} />
      </MemoryRouter>,
    );
    const group = within(screen.getByRole("group", { name: "Request types this rule handles" }));
    for (const name of [/Chat/, /Completions/, /Embeddings/]) fireEvent.click(group.getByRole("button", { name }));
    expect(screen.getByTestId("handles-mode")).toHaveTextContent("every request type");
    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(update.mock.calls[0][1].applies_to).toBeNull();
  });
});
