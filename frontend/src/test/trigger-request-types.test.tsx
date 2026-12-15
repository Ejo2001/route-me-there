import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FlowCanvas, modeOnWiring, testKindFor } from "@/components/FlowCanvas";
import { ModelCombobox } from "@/components/ModelCombobox";
import type { Backend, Route } from "@/lib/api";
import { branchFrom, cardHandles, compileCards, compileFlow, defaultHandles, flowFromRoute, groupCards, isDirty, newFlow, newStep, restoreUnscoped, setTriggerScope, triggerScope, type Flow } from "@/lib/flow";
import { modelSuggestions, requestTypeState, serverSuggestions } from "@/lib/media";

const server = (id: number, name: string, over: Partial<Backend> = {}): Backend => ({
  id, name, provider_type: "ollama", base_url: `http://${name}:11434`, health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: [], models_synced_at: null, has_api_key: false, has_webhook_token: false,
  created_at: "", updated_at: "", ...over,
});
const ollama = server(1, "ollama", { capabilities: ["chat", "completions", "embeddings", "stt", "tts"], discovered_models: ["llama3"] });
const piper = server(2, "piper", { provider_type: "piper", capabilities: ["tts"], discovered_models: ["en_US-lessac"], manual_models: ["de_DE-thorsten"] });
const judge = server(3, "judge", { provider_type: "tei", capabilities: ["embeddings", "classify"], discovered_models: ["sentiment"] });
const whisper = server(4, "whisper", { provider_type: "whispercpp", capabilities: ["stt"], manual_models: ["whisper-1"] });
const gpu = server(5, "gpu", { provider_type: "llamacpp", capabilities: ["chat", "completions", "embeddings"], discovered_models: ["qwen3"] });
const off = server(6, "off", { capabilities: ["tts"], discovered_models: ["ghost-voice"], is_enabled: false });
const backends = [ollama, piper, judge, whisper, gpu, off];
const byId = new Map(backends.map((b) => [b.id, b]));

const route = (id: number, over: Partial<Route> = {}): Route =>
  ({
    id, public_model_name: "assistant", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "assistant", fallback_backend_id: null, fallback_upstream_model: null,
    offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [], race_strategy: "complete",
    timeout_seconds: null, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "", ...over,
  }) as Route;

/** "assistant": Ollama for every other request type, Piper for text to speech (as saved before this change). */
const openCards = () => groupCards([flowFromRoute(route(1)), flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts"] }))]);
/** "assistant": Ollama for chat and completions, Piper for text to speech (the trigger takes those three only). */
const narrowCards = () =>
  groupCards([flowFromRoute(route(1, { applies_to: ["chat", "completions"] })), flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts"] }))]);

function renderCanvas(flows: Flow[], allModels: string[] = ["assistant"]) {
  const onChange = vi.fn<(flow: Flow) => void>();
  const props = { dirtyKeys: new Set<string>(), activeKey: flows[0]?.key ?? null, backends, allModels, savingKey: null, onChange, onActivate: vi.fn(), onSave: vi.fn(), onDiscard: vi.fn(), onDelete: vi.fn(), onOpenBuilder: vi.fn() };
  const view = render(<FlowCanvas flows={flows} {...props} />);
  return { onChange, rerender: (next: Flow[]) => view.rerender(<FlowCanvas flows={next} {...props} />) };
}

/** The visible text of a combobox's groups: [heading, ...options with their tags]. */
function groupsOf(input: HTMLElement): string[][] {
  fireEvent.focus(input);
  const list = document.getElementById(input.getAttribute("aria-controls")!)!;
  return within(list)
    .queryAllByTestId("model-group")
    .map((g) => [document.getElementById(g.getAttribute("aria-labelledby")!)!.textContent!, ...[...g.querySelectorAll("[role=option]")].map((o) => o.textContent!)]);
}

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("what a trigger takes: the union of its cards' scopes", () => {
  it("comes back from saved rules: NULL is every request type", () => {
    expect(triggerScope([flowFromRoute(route(1))])).toBeNull();
    expect(triggerScope([flowFromRoute(route(1, { applies_to: ["tts"] }))])).toEqual(["tts"]);
    expect(triggerScope(openCards())).toBeNull(); // a card for every other type
    expect(triggerScope(narrowCards())).toEqual(["chat", "completions", "tts"]);
    expect(triggerScope([flowFromRoute(route(1, { applies_to: ["chat"] }))])).toEqual(["chat"]);
    expect(requestTypeState(["chat"], "chat")).toBe("mixed");
    expect(requestTypeState(["chat", "completions", "tts"], "chat")).toBe(true);
    expect(requestTypeState(null, "video")).toBe(true);
  });

  it("shows on the trigger's chips when saved rules are loaded", () => {
    renderCanvas(groupCards([flowFromRoute(route(1, { applies_to: ["chat"] })), flowFromRoute(route(2, { primary_backend_id: 2, applies_to: ["tts"] }))]));
    expect(screen.getByTestId("request-type-all")).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("request-type-chat")).toHaveAttribute("aria-pressed", "mixed");
    expect(screen.getByTestId("request-type-chat")).toHaveAttribute("title", "Chat only: click to take Chat & completions");
    expect(screen.getByTestId("request-type-tts")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("request-type-stt")).toHaveAttribute("aria-pressed", "false");
  });

  it("shows All for an old rule, and for cards with one for every other type", () => {
    renderCanvas(openCards());
    expect(screen.getByTestId("request-type-all")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("request-type-tts")).toHaveAttribute("aria-pressed", "false");
  });
});

describe("compiling a trigger's cards", () => {
  it("All with one card sends exactly what it always did, also after a round trip through Text to speech", () => {
    const fresh = newFlow({ model: "assistant", primary: newStep({ backend_id: 1 }) });
    const before = JSON.stringify(compileFlow(fresh, byId).input);
    expect(compileFlow(fresh, byId).input).not.toHaveProperty("applies_to");
    const tts = setTriggerScope([fresh], ["tts"], byId).changes[0];
    expect(compileFlow(tts, byId).input?.applies_to).toEqual(["tts"]);
    const all = setTriggerScope([tts], null, byId).changes[0];
    expect(all.appliesTo).toBeNull();
    expect(JSON.stringify(compileFlow(restoreUnscoped(all, undefined), byId).input)).toBe(before);

    const saved = flowFromRoute(route(1));
    const back = restoreUnscoped(setTriggerScope([setTriggerScope([saved], ["tts"], byId).changes[0]], null, byId).changes[0], saved);
    expect(JSON.stringify(compileFlow(back, byId).input)).toBe(JSON.stringify(compileFlow(saved, byId).input));
    expect(isDirty(back, saved, byId)).toBe(false);
  });

  it("clears a saved scope with null when the trigger takes every request type again", () => {
    const saved = flowFromRoute(route(1, { applies_to: ["tts"] }));
    const all = restoreUnscoped(setTriggerScope([saved], null, byId).changes[0], saved);
    expect(compileFlow(all, byId).input?.applies_to).toBeNull();
  });

  it("narrows every card, the card for every other type keeping what no other card handles", () => {
    const cards = openCards();
    const change = setTriggerScope(cards, ["chat", "completions", "tts"], byId);
    expect(change.changes.map((f) => [f.routeId, f.appliesTo])).toEqual([[1, ["chat", "completions"]]]);
    expect(change.removed).toEqual([{ key: cards[0].key, name: "ollama", lost: ["embeddings", "stt"], empty: false }]);
    const tts = setTriggerScope(cards, ["tts"], byId);
    expect(tts.changes.map((f) => [f.routeId, f.appliesTo])).toEqual([[1, []]]);
    expect(tts.removed).toEqual([{ key: cards[0].key, name: "ollama", lost: ["chat", "completions", "embeddings", "stt"], empty: true }]);
    const merged = cards.map((c) => tts.changes.find((f) => f.key === c.key) ?? c);
    expect(compileCards(merged, byId).problems).toContain("Pick at least one request type this card handles.");
  });

  it("gives a new type to the first card whose servers serve it, else to the trigger's own card, and All back to it", () => {
    const cards = narrowCards();
    const stt = setTriggerScope(cards, ["chat", "completions", "tts", "stt"], byId);
    expect(stt.changes.map((f) => [f.routeId, f.appliesTo])).toEqual([[1, ["chat", "completions", "stt"]]]);
    expect(stt.removed).toEqual([]);
    expect(setTriggerScope(cards, ["chat", "completions", "tts", "image"], byId).changes.map((f) => [f.routeId, f.appliesTo])).toEqual([[1, ["chat", "completions", "image"]]]);
    const all = setTriggerScope(cards, null, byId);
    expect(all.changes.map((f) => [f.routeId, f.appliesTo])).toEqual([[1, null]]);
    expect(all.removed).toEqual([]);
    // every request type picked one by one is All
    expect(setTriggerScope(cards, ["chat", "completions", "embeddings", "classify", "stt", "tts", "image", "video"], byId).changes.map((f) => f.appliesTo)).toEqual([null]);
    const inputs = compileCards(cards.map((c) => stt.changes.find((f) => f.key === c.key) ?? c), byId).inputs!;
    expect(inputs.map((i) => i.applies_to)).toEqual([["chat", "completions", "stt"], ["tts"]]);
  });

  it("changes nothing when the trigger already takes that", () => {
    expect(setTriggerScope(narrowCards(), ["tts", "chat", "completions"], byId)).toEqual({ changes: [], removed: [] });
    expect(setTriggerScope(openCards(), null, byId)).toEqual({ changes: [], removed: [] });
  });
});

describe("a card's chips share out what the trigger takes", () => {
  it("can move a type between cards, never add one to the trigger or drop one from it", () => {
    const [host, card] = narrowCards();
    const ollamaHandles = cardHandles([host, card], host, byId);
    expect(ollamaHandles.options).toEqual(["chat", "completions", "tts"]); // embeddings and stt are not taken
    expect(ollamaHandles.outside).toEqual(["embeddings", "stt"]);
    expect(ollamaHandles.locked).toEqual({
      chat: "Only this card handles Chat: unselect it in the trigger's Request types instead.",
      completions: "Only this card handles Completions: unselect it in the trigger's Request types instead.",
    });
    expect(cardHandles([host, card], card, byId).locked).toEqual({ tts: "Only this card handles Text to speech: unselect it in the trigger's Request types instead." });
    // Ollama takes text to speech as well (a conflict, the trigger unchanged): Piper may now let go of it
    const moved = { ...host, appliesTo: ["chat", "completions", "tts"] as Flow["appliesTo"] };
    expect(cardHandles([moved, card], card, byId).locked).toEqual({});
    expect(cardHandles([moved, card], card, byId).conflict).toMatch(/Text to speech is also handled by the ollama card/);
  });

  it("starts a new card within what the trigger takes", () => {
    const single = flowFromRoute(route(1, { applies_to: ["chat", "completions"] }));
    const piperCard = branchFrom([single], newFlow({ primary: newStep({ backend_id: 2 }) }), byId);
    expect(piperCard.appliesTo).toEqual([]); // the trigger does not take text to speech
    expect(cardHandles([single, piperCard], piperCard, byId)).toMatchObject({ options: [], outside: ["tts"] });
    const gpuCard = newFlow({ primary: newStep({ backend_id: 5 }), trigger: single.key, appliesTo: [] });
    expect(defaultHandles([single, gpuCard], gpuCard, byId)).toEqual(["chat", "completions"]); // all taken: the conflict shows
    expect(defaultHandles(openCards(), newFlow({ primary: newStep({ backend_id: 2 }) }), byId)).toEqual(["tts"]);
  });

  it("disables locked chips on the canvas, with the reason", () => {
    const { onChange } = renderCanvas(narrowCards());
    const chat = screen.getByTestId("handles-chat");
    expect(chat).toBeDisabled();
    expect(chat).toHaveAttribute("title", "Only this card handles Chat: unselect it in the trigger's Request types instead.");
    expect(screen.getAllByTestId("card-handles-outside")[0]).toHaveTextContent("Not taken by the trigger: Embeddings, Speech to text");
    const [ollamaTts, piperTts] = screen.getAllByTestId("handles-tts");
    expect(piperTts).toBeDisabled();
    fireEvent.click(ollamaTts);
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ routeId: 1, appliesTo: ["chat", "completions", "tts"] }));
  });

  it("locks the chips of the card for every other type, which keeps the trigger on All", () => {
    renderCanvas(openCards());
    expect(screen.getByTestId("card-handles-mode")).toHaveTextContent("every other request type");
    const [ollamaTts, piperTts] = screen.getAllByTestId("handles-tts");
    expect(ollamaTts).toBeDisabled();
    expect(ollamaTts).toHaveAttribute("title", "Handled by the piper card: switch it off there and it comes back to this card.");
    expect(piperTts).toBeEnabled(); // letting go hands it back to the card for every other type
    expect(screen.queryByText("Handle every other request type")).toBeNull();
  });
});

describe("narrowing a trigger asks first", () => {
  it("lists what each card would lose and changes nothing until confirmed", async () => {
    const cards = openCards();
    const { onChange } = renderCanvas(cards);
    fireEvent.click(screen.getByTestId("request-type-tts"));
    expect(screen.getByText("Narrow the request types of “assistant”?")).toBeInTheDocument();
    expect(screen.getByTestId("narrowing-list")).toHaveTextContent(
      "The ollama card stops handling Chat, Completions, Embeddings, Speech to text: it would handle nothing, so it cannot be saved until it handles a type again (or remove it).",
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("request-type-tts"));
    fireEvent.click(screen.getByRole("button", { name: "Narrow request types" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ key: cards[0].key, appliesTo: [] }));
    // one undo step takes it back
    await waitFor(() => expect(screen.getByTestId("canvas-undo")).toBeEnabled());
    fireEvent.click(screen.getByTestId("canvas-undo"));
    expect(onChange).toHaveBeenLastCalledWith(cards[0]);
  });

  it("widens at once, and a trigger without a card picks its types at once", () => {
    const { onChange } = renderCanvas(narrowCards());
    fireEvent.click(screen.getByTestId("request-type-stt"));
    expect(screen.queryByText(/Narrow the request types/)).toBeNull();
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ routeId: 1, appliesTo: ["chat", "completions", "stt"] }));
  });

  it("starts a fresh trigger on the type clicked, toggles after that, and goes back to All", () => {
    const fresh = newFlow({ key: "f1", model: "assistant" });
    const { onChange, rerender } = renderCanvas([fresh]);
    fireEvent.click(screen.getByTestId("request-type-tts"));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ key: "f1", appliesTo: ["tts"] }));
    rerender([{ ...fresh, appliesTo: ["tts"] }]);
    fireEvent.click(screen.getByTestId("request-type-chat"));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ appliesTo: ["chat", "completions", "tts"] }));
    fireEvent.click(screen.getByTestId("request-type-tts")); // the last one off: every request type
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ appliesTo: null }));
    expect(screen.queryByText(/Narrow the request types/)).toBeNull();
  });
});

describe("model suggestions follow the request types", () => {
  it("groups enabled servers' names by type and says what they are", () => {
    const all = modelSuggestions(backends, null, ["assistant", "llama3"]);
    expect(all.groups).toEqual([
      { label: "Chat & completions", options: ["llama3", "qwen3"] },
      { label: "Embeddings", options: ["sentiment"] },
      { label: "Speech to text", options: ["whisper-1"] },
      { label: "Text to speech", options: ["de_DE-thorsten", "en_US-lessac"] },
      { label: "Routing rules", options: ["assistant"] },
    ]);
    expect(all.tags).toEqual({ llama3: "model", qwen3: "model", sentiment: "model", "whisper-1": "model · manual", "de_DE-thorsten": "voice · manual", "en_US-lessac": "voice" });
    expect(all.options).not.toContain("ghost-voice"); // a disabled server
  });

  it("offers only the servers of what the trigger takes, voices and classifiers labelled", () => {
    // ollama also serves text to speech, so its names are offered there too
    expect(modelSuggestions(backends, ["tts"], ["assistant"])).toEqual({
      options: ["de_DE-thorsten", "en_US-lessac", "llama3"],
      groups: [{ label: "Text to speech", options: ["de_DE-thorsten", "en_US-lessac", "llama3"] }],
      tags: { "de_DE-thorsten": "voice · manual", "en_US-lessac": "voice", llama3: "voice" },
    });
    expect(modelSuggestions(backends, ["classify"]).groups).toEqual([{ label: "Classification", options: ["sentiment"] }]);
    expect(modelSuggestions(backends, ["classify"]).tags).toEqual({ sentiment: "classifier" });
    expect(modelSuggestions(backends, ["stt"]).groups).toEqual([{ label: "Speech to text", options: ["llama3", "whisper-1"] }]);
    expect(modelSuggestions(backends, ["chat"]).groups).toEqual([{ label: "Chat & completions", options: ["llama3", "qwen3"] }]);
  });

  it("offers a server's names in Model on Server only when it serves what its card handles", () => {
    expect(serverSuggestions(gpu, ["tts"])).toEqual({ options: [], groups: [], tags: {} });
    expect(serverSuggestions(piper, ["tts"]).groups).toEqual([{ label: "Text to speech", options: ["de_DE-thorsten", "en_US-lessac"] }]);
    expect(serverSuggestions(off, null).options).toEqual(["ghost-voice"]); // its own block still names it
    expect(serverSuggestions(undefined, null).options).toEqual([]);
  });

  it("shows the groups in the trigger's picker and in Model on Server, free text still allowed", () => {
    // a trigger not named yet (a typed name filters the list, as always)
    renderCanvas([newFlow({ key: "f1", model: "", appliesTo: ["tts"], primary: newStep({ backend_id: 5, upstream_model: "my-voice" }) })], ["narrator", "llama3"]);
    expect(groupsOf(screen.getByLabelText("Requested model"))).toEqual([["Text to speech", "de_DE-thorstenvoice · manual", "en_US-lessacvoice", "llama3voice"]]);
    const model = screen.getByLabelText("Model on this server");
    expect(groupsOf(model)).toEqual([]); // gpu serves no text to speech: nothing to suggest
    const list = document.getElementById(model.getAttribute("aria-controls")!)!;
    expect([...list.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["Same as requested", 'Use custom name "my-voice"']);
  });

  it("keeps the whole list, routing rules included, while the trigger takes every request type", () => {
    renderCanvas([newFlow({ key: "f1", model: "", primary: newStep({ backend_id: 1 }) })], ["assistant", "llama3"]);
    expect(groupsOf(screen.getByLabelText("Requested model")).map((g) => g[0])).toEqual(["Chat & completions", "Embeddings", "Speech to text", "Text to speech", "Routing rules"]);
  });
});

describe("the model picker's groups", () => {
  it("lists ungrouped options first, walks through the groups with the arrow keys and still takes a typed name", () => {
    const onChange = vi.fn();
    const groups = [
      { label: "Text to speech", options: ["b"] },
      { label: "Chat & completions", options: ["a", "c"] },
    ];
    const view = render(<ModelCombobox value="" onChange={onChange} options={["*", "a", "b", "c"]} groups={groups} labels={{ "*": "Any" }} aria-label="Model" />);
    const input = screen.getByLabelText("Model");
    expect(groupsOf(input)).toEqual([["Text to speech", "b"], ["Chat & completions", "a", "c"]]);
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["Any", "b", "a", "c"]);
    expect(screen.getAllByRole("group").map((g) => g.getAttribute("aria-labelledby") && document.getElementById(g.getAttribute("aria-labelledby")!)!.textContent)).toEqual(["Text to speech", "Chat & completions"]);
    for (let i = 0; i < 3; i++) fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).toHaveBeenLastCalledWith("a");
    view.rerender(<ModelCombobox value="zz" onChange={onChange} options={["*", "a", "b", "c"]} groups={groups} labels={{ "*": "Any" }} aria-label="Model" />);
    fireEvent.focus(input);
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["Any", 'Use custom name "zz"']);
  });
});

describe("the live test starts on what the trigger takes", () => {
  async function addTest() {
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    return within(await screen.findByTestId("test-node"));
  }
  const narrator = (applies_to: Route["applies_to"], over: Partial<Route> = {}) => flowFromRoute(route(9, { public_model_name: "narrator", primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to, ...over }));

  it("follows the trigger's first request type until another one is picked", async () => {
    const { rerender } = renderCanvas([narrator(["tts"])]);
    const node = await addTest();
    expect(node.getByLabelText("Request type")).toHaveValue("tts");
    rerender([narrator(["stt", "tts"])]);
    expect(node.getByLabelText("Request type")).toHaveValue("stt"); // speech to text comes first among the chips
    fireEvent.change(node.getByLabelText("Request type"), { target: { value: "chat" } });
    rerender([narrator(["tts"])]);
    expect(node.getByLabelText("Request type")).toHaveValue("chat");
    expect(node.getByTestId("test-mode-hint")).toHaveTextContent("The wired trigger takes Text to speech: pick “Text to speech” to try it.");
  });

  it("explains that embeddings cannot be tested, and does not run", async () => {
    renderCanvas([narrator(["embeddings", "classify"], { primary_backend_id: 3, primary_upstream_model: "sentiment" })]);
    const node = await addTest();
    expect(node.getByLabelText("Request type")).toHaveValue("embeddings");
    expect(node.getByTestId("test-embeddings-note")).toHaveTextContent("Embeddings cannot be tested here");
    expect(node.getByLabelText("Run Test")).toBeDisabled();
  });

  it("starts on chat for every request type, and drops a picked kind the trigger it is wired to does not take", () => {
    expect(testKindFor(null)).toBe("chat");
    expect(testKindFor(["completions"])).toBe("chat");
    expect(testKindFor(["tts", "stt"])).toBe("stt");
    expect(testKindFor(["classify", "embeddings"])).toBe("embeddings");
    expect(modeOnWiring("chat", ["tts"])).toBeUndefined();
    expect(modeOnWiring("tts", ["tts", "stt"])).toBe("tts");
    expect(modeOnWiring("image", null)).toBe("image");
    expect(modeOnWiring(undefined, ["tts"])).toBeUndefined();
  });
});
