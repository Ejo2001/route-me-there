import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FlowCanvas, modeOnWiring, testKindFor } from "@/components/FlowCanvas";
import { ModelCombobox } from "@/components/ModelCombobox";
import type { Backend, Capability, Route } from "@/lib/api";
import {
  cableSummary,
  cardCapabilities,
  cardHandles,
  compileFlow,
  flowFromRoute,
  followServers,
  groupCards,
  hasCard,
  isDirty,
  moveType,
  newFlow,
  newStep,
  nodeId,
  removeStale,
  restoreUnscoped,
  setTypesEnabled,
  standaloneBlock,
  triggerScope,
  triggerTypes,
  wireCard,
  withServers,
  type Flow,
} from "@/lib/flow";
import { modelSuggestions, requestTypeParts, requestTypeState, requestTypesLabel, serverSuggestions } from "@/lib/media";
import { SLOW_TEST } from "@/test/timeouts";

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

/** "assistant": Ollama for every other request type, Piper for text to speech (as the builder saves them). */
const pair = () => groupCards([flowFromRoute(route(1)), flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts"] }))]);
/** "assistant": Ollama for chat and completions, Piper for text to speech, both saved with a list. */
const narrow = () =>
  groupCards([flowFromRoute(route(1, { applies_to: ["chat", "completions"] })), flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts"] }))]);
/** A Piper card alone, never saved. */
const piperAlone = () => newFlow({ key: "f1", model: "en_US-lessac", primary: newStep({ key: "p", backend_id: 2 }) });

function renderCanvas(flows: Flow[], allModels: string[] = ["assistant"]) {
  const onChange = vi.fn<(flow: Flow) => void>();
  const props = { dirtyKeys: new Set<string>(), activeKey: flows[0]?.key ?? null, backends, allModels, savingKey: null, onChange, onActivate: vi.fn(), onSave: vi.fn(), onDiscard: vi.fn(), onDelete: vi.fn(), onOpenBuilder: vi.fn() };
  const view = render(<FlowCanvas flows={flows} {...props} />);
  return { onChange, rerender: (next: Flow[]) => view.rerender(<FlowCanvas flows={next} {...props} />) };
}

/** The trigger's chips: [test id, pressed]. */
const chips = () => [...screen.getByTestId("trigger-request-types").querySelectorAll<HTMLElement>("[data-testid^=request-type-]")].map((b) => [b.dataset.testid, b.getAttribute("aria-pressed")]);
const handlesChips = () => [...document.querySelectorAll<HTMLElement>("button[data-testid^=handles-]")];
/** `cards` with `changes` applied. */
const apply = (cards: Flow[], changes: Flow[]) => cards.map((c) => changes.find((f) => f.key === c.key) ?? c);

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

describe("a trigger shows only what its wired servers serve", () => {
  it("a Piper card alone: only Text to speech, on; no Handles chips; saved exactly as a simple rule", () => {
    const flow = piperAlone();
    expect(triggerTypes([flow], byId)).toEqual({ wired: true, offered: ["tts"], enabled: ["tts"], off: [], stale: [] });
    expect(compileFlow(flow, byId).input).not.toHaveProperty("applies_to");
    const { onChange } = renderCanvas([flow]);
    expect(chips()).toEqual([["request-type-tts", "true"]]);
    expect(screen.queryByTestId("request-type-all")).toBeNull();
    expect(handlesChips()).toEqual([]);
    expect(screen.getByTestId("card-handles-list")).toHaveTextContent("🔊Text to speech");
    expect(within(screen.getByTestId("flow-readout")).getByTestId("readout-cables")).toHaveTextContent("Text to speech for en_US-lessac → piper");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("an Ollama + Piper pair: the union of what they serve, Handles chips only for what both serve", () => {
    const cards = pair();
    expect(triggerTypes(cards, byId)).toMatchObject({ offered: ["chat", "completions", "embeddings", "stt", "tts"], enabled: ["chat", "completions", "embeddings", "stt", "tts"], off: [] });
    const { onChange } = renderCanvas(cards);
    expect(chips()).toEqual([
      ["request-type-chat", "true"],
      ["request-type-embeddings", "true"],
      ["request-type-stt", "true"],
      ["request-type-tts", "true"],
    ]);
    // text to speech is the only type both servers serve: one chip on each card, nothing else
    expect(handlesChips().map((b) => [b.dataset.testid, b.getAttribute("aria-pressed")])).toEqual([
      ["handles-tts", "false"],
      ["handles-tts", "true"],
    ]);
    const [ollamaTts] = screen.getAllByTestId("handles-tts");
    expect(ollamaTts).toHaveTextContent("Text to speech· piper");
    expect(ollamaTts).toHaveAttribute("title", "Handled by the piper card: click to handle it here");
    expect(screen.getAllByTestId("card-handles-list").map((l) => l.textContent)).toEqual(["💬Chat & completions🧮Embeddings🎤Speech to text", "🔊Text to speech"]);
    expect([...screen.getByTestId("readout-cables").querySelectorAll("li")].map((li) => li.textContent)).toEqual([
      "Chat & completions, Embeddings, Speech to text for assistant → ollama",
      "Text to speech for assistant → piper",
    ]);
    // Ollama takes text to speech: the Piper card lets go of it
    fireEvent.click(ollamaTts);
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ routeId: 2, appliesTo: [] }));
  });

  it("asks for a server first: a hint instead of chips", () => {
    renderCanvas([newFlow({ key: "f1", model: "assistant" })]);
    expect(screen.getByTestId("trigger-types-hint")).toHaveTextContent("Wire a server to choose request types");
    expect(chips()).toEqual([]);
    expect(triggerScope([newFlow({ key: "f1" })], byId)).toBeNull(); // the pickers offer everything meanwhile
  });

  it("asks for the server of a wired block that has none yet", () => {
    const blank = newFlow({ key: "f1", model: "assistant", primary: newStep() });
    expect(triggerTypes([blank], byId)).toMatchObject({ wired: true, offered: [] });
    renderCanvas([blank]);
    expect(screen.getByTestId("trigger-types-hint")).toHaveTextContent("Pick a server to choose request types");
  });

  it("judges Chat & completions by what is offered: a server for chat alone shows it on", () => {
    expect(requestTypeState(["chat"], "chat", ["chat"])).toBe(true);
    expect(requestTypeState(["chat"], "chat", ["chat", "completions"])).toBe("mixed");
    expect(requestTypeState([], "chat", ["chat"])).toBe(false);
    expect(requestTypesLabel(["tts", "completions", "chat"])).toBe("Chat & completions, Text to speech");
    expect(requestTypesLabel(["chat", "stt"])).toBe("Chat, Speech to text");
    expect(requestTypesLabel(["chat", "completions", "tts"], true)).toBe("Chat · TTS");
    expect(requestTypeParts(["tts"])).toEqual([{ label: "Text to speech", short: "TTS", icon: "🔊" }]);
  });
});

describe("switching request types off and on", () => {
  it("one card: off gives it a list, on again sends exactly what it always did", () => {
    const saved = flowFromRoute(route(1));
    const offTts = setTypesEnabled([saved], ["tts"], false, byId);
    expect(offTts.emptied).toEqual([]);
    expect(offTts.changes).toEqual([expect.objectContaining({ key: saved.key, appliesTo: ["chat", "completions", "embeddings", "stt"] })]);
    expect(compileFlow(offTts.changes[0], byId).input?.applies_to).toEqual(["chat", "completions", "embeddings", "stt"]);
    const onTts = setTypesEnabled(offTts.changes, ["tts"], true, byId).changes[0];
    expect(onTts.appliesTo).toBeNull();
    const back = restoreUnscoped(onTts, saved, byId);
    expect(back).not.toHaveProperty("appliesTo");
    expect(JSON.stringify(compileFlow(back, byId).input)).toBe(JSON.stringify(compileFlow(saved, byId).input));
    expect(isDirty(back, saved, byId)).toBe(false);
    // a new rule as well: no applies_to at all
    const fresh = newFlow({ model: "assistant", primary: newStep({ backend_id: 1 }) });
    const round = setTypesEnabled(setTypesEnabled([fresh], ["chat", "completions"], false, byId).changes, ["chat", "completions"], true, byId).changes[0];
    expect(compileFlow(restoreUnscoped(round, undefined, byId), byId).input).not.toHaveProperty("applies_to");
  });

  it("a saved list switched off and on again comes back as saved", () => {
    const saved = flowFromRoute(route(2, { primary_backend_id: 2, applies_to: ["tts"] }));
    const offTts = setTypesEnabled([saved], ["tts"], false, byId);
    expect(offTts.changes[0].appliesTo).toEqual([]);
    expect(offTts.emptied).toEqual([{ key: saved.key, name: "piper", lost: ["tts"], saved: true }]);
    const back = restoreUnscoped(setTypesEnabled(offTts.changes, ["tts"], true, byId).changes[0], saved, byId);
    expect(back.appliesTo).toEqual(["tts"]);
    expect(isDirty(back, saved, byId)).toBe(false);
  });

  it("an open card next to others gets a list while a type is off, and is open again once it is back on", () => {
    const cards = pair();
    const offStt = setTypesEnabled(cards, ["stt"], false, byId);
    expect(offStt.changes).toEqual([expect.objectContaining({ routeId: 1, appliesTo: ["chat", "completions", "embeddings"], reopen: true })]);
    const onStt = setTypesEnabled(apply(cards, offStt.changes), ["stt"], true, byId);
    expect(onStt.changes).toEqual([expect.objectContaining({ routeId: 1, appliesTo: null })]);
    expect(onStt.changes[0]).not.toHaveProperty("reopen");
    // with text to speech off, Ollama's open rule would still be sent it: it gets a list without it
    const offTts = setTypesEnabled(cards, ["tts"], false, byId);
    expect(offTts.changes.map((f) => [f.routeId, f.appliesTo])).toEqual([
      [1, ["chat", "completions", "embeddings", "stt"]],
      [2, []],
    ]);
    // switched on again it goes to the most specialised server for it: Piper
    expect(setTypesEnabled(apply(cards, offTts.changes), ["tts"], true, byId).changes.map((f) => [f.routeId, f.appliesTo])).toEqual([
      [1, null],
      [2, ["tts"]],
    ]);
  });

  // slow: the canvas through confirmations and several draft saves (see timeouts.ts)
  it("asks first only when a saved card's own list would be left with nothing, and undoes in one step", async () => {
    const cards = narrow();
    const { onChange } = renderCanvas(cards);
    expect(chips()).toEqual([
      ["request-type-chat", "true"],
      ["request-type-embeddings", "false"],
      ["request-type-stt", "false"],
      ["request-type-tts", "true"],
    ]);
    fireEvent.click(screen.getByTestId("request-type-tts"));
    expect(screen.getByText("Switch off Text to speech for “assistant”?")).toBeInTheDocument();
    expect(screen.getByTestId("switch-off-list")).toHaveTextContent(
      "The piper card stops handling Text to speech: it would handle nothing, so it cannot be saved until it handles a type again (or remove it).",
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("request-type-tts"));
    fireEvent.click(screen.getByRole("button", { name: "Switch off" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ key: cards[1].key, appliesTo: [] }));
    await waitFor(() => expect(screen.getByTestId("canvas-undo")).toBeEnabled());
    fireEvent.click(screen.getByTestId("canvas-undo"));
    expect(onChange).toHaveBeenLastCalledWith(cards[1]);
  }, SLOW_TEST);

  it("switches on at once, and off at once where nothing saved named the type", () => {
    const { onChange } = renderCanvas(narrow());
    fireEvent.click(screen.getByTestId("request-type-stt"));
    expect(screen.queryByText(/Switch off/)).toBeNull();
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ routeId: 1, appliesTo: ["chat", "completions", "stt"] }));
    // a saved rule without a list (every type): switching its only type off applies at once
    const open = flowFromRoute(route(3, { primary_backend_id: 2 }));
    const plan = setTypesEnabled([open], ["tts"], false, byId);
    expect(plan.emptied).toEqual([{ key: open.key, name: "piper", lost: ["tts"], saved: false }]);
  });

  it("a Handles chip moves a type between the cards that serve it, never to a card that cannot", () => {
    const cards = pair();
    expect(cardHandles(cards, cards[0], byId).shared).toEqual(["tts"]);
    expect(moveType(cards, cards[0], "tts", byId).map((f) => [f.routeId, f.appliesTo])).toEqual([[2, []]]);
    // and back: Piper's chip takes it, and so does Ollama's chip hand it over (Ollama's open rule is left as it is)
    const taken = apply(cards, moveType(cards, cards[0], "tts", byId));
    expect(moveType(taken, taken[1], "tts", byId).map((f) => [f.routeId, f.appliesTo])).toEqual([[2, ["tts"]]]);
    expect(moveType(taken, taken[0], "tts", byId).map((f) => [f.routeId, f.appliesTo])).toEqual([[2, ["tts"]]]);
    // only between cards that serve it: Piper serves nothing else, so it has nothing else to take
    expect(moveType(cards, cards[1], "chat", byId)).toEqual([[]].flat());
    // a type switched off on the trigger: the chip is disabled with the reason
    renderCanvas(apply(cards, setTypesEnabled(cards, ["tts"], false, byId).changes));
    const [ollamaTts, piperTts] = screen.getAllByTestId("handles-tts");
    expect(ollamaTts).toBeDisabled();
    expect(piperTts).toHaveAttribute("title", "Text to speech is switched off in the trigger's Request types: switch it on there first.");
  });
});

describe("request types follow the wired servers", () => {
  const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "o", backend_id: 1 }) });
  const wire = (cards: Flow[], backendId: number) => {
    const block = { ...standaloneBlock("server", "Default"), primary: newStep({ backend_id: backendId }) };
    const result = wireCard([...cards, block], cards[0], { nodeId: nodeId.step(block.key, block.primary!.key), flowKey: block.key, kind: "step", stepKey: block.primary!.key }, byId);
    if ("refused" in result) throw new Error(result.refused);
    return result;
  };

  it("Piper wired after Ollama takes text to speech (the more specialised server); Ollama stays as it was", () => {
    const result = wire([host], 2);
    expect(result.card.appliesTo).toEqual(["tts"]);
    expect(result.changes).toEqual([result.card]); // nothing else changes: Ollama's open rule hands it over
    expect(cardHandles([host, result.card], host, byId).handles).toEqual(["chat", "completions", "embeddings", "stt"]);
  });

  it("Ollama wired after Piper leaves text to speech on Piper and gets the rest", () => {
    const piperHost = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 2 }) });
    const result = wire([piperHost], 1);
    expect(result.card.appliesTo).toEqual(["chat", "completions", "embeddings", "stt"]);
    expect(result.changes).toEqual([result.card]);
  });

  it("wiring a server switches what it serves on, also a type that was switched off", () => {
    const narrowHost = { ...host, appliesTo: ["chat", "completions", "embeddings", "stt"] as Capability[] }; // text to speech off
    expect(triggerTypes([narrowHost], byId).off).toEqual(["tts"]);
    const result = wire([narrowHost], 2);
    expect(result.card.appliesTo).toEqual(["tts"]);
    expect(triggerTypes([narrowHost, result.card], byId).off).toEqual([]);
    // a type the user switched off and no new server serves stays off
    const noEmbeddings = { ...host, appliesTo: ["chat", "completions", "stt", "tts"] as Capability[] };
    const withJudge = wire([noEmbeddings], 3);
    expect(withJudge.card.appliesTo).toEqual(["embeddings", "classify"]); // judge brings embeddings: switched on with it
    const withPiper = wire([noEmbeddings], 2);
    expect(triggerTypes([...apply([noEmbeddings], withPiper.changes), withPiper.card], byId).off).toEqual(["embeddings"]);
  });

  it("removing a card drops what no other card serves and keeps the rest switched on", () => {
    const cards = [{ ...host, appliesTo: ["chat", "completions", "embeddings", "stt"] as Capability[] }, newFlow({ key: "c", model: "assistant", trigger: "h", appliesTo: ["tts"], primary: newStep({ backend_id: 2 }) })];
    const unwired = { ...cards[1], primary: null, loose: [cards[1].primary!] };
    // Ollama serves text to speech too: it takes it, and as the only card it is open again
    expect(followServers(cards, [cards[0], unwired], byId)).toEqual([expect.objectContaining({ key: "h", appliesTo: null })]);
    const gpuHost = { ...host, primary: newStep({ key: "o", backend_id: 5 }), appliesTo: ["chat", "completions", "embeddings"] as Capability[] };
    const gpuCards = [gpuHost, { ...cards[1] }];
    expect(triggerTypes(gpuCards, byId).offered).toContain("tts");
    // no other card serves text to speech: it is simply not offered any more
    const left = apply([gpuHost, unwired], followServers(gpuCards, [gpuHost, unwired], byId));
    expect(triggerTypes(left, byId).offered).toEqual(["chat", "completions", "embeddings"]);
  });

  it("a card given another server drops what it no longer serves and takes what the new one serves", () => {
    const tts = flowFromRoute(route(2, { primary_backend_id: 2, applies_to: ["tts"] }));
    const swapped = { ...tts, primary: { ...tts.primary!, backend_id: 4 } }; // whisper: speech to text
    const [next] = withServers([tts], [swapped], byId);
    expect(next.appliesTo).toBeNull(); // everything the new server serves: open, as a simple rule
    expect(restoreUnscoped(next, tts, byId).appliesTo).toBeNull(); // the saved scope is cleared on save
    expect(withServers([tts], [tts], byId)).toEqual([]);
  });

  it("never gives a card a type its servers cannot serve, whatever the user does", () => {
    const within = (cards: Flow[]) => {
      for (const f of cards.filter(hasCard)) for (const c of f.appliesTo ?? []) expect(cardCapabilities(f, byId)).toContain(c);
    };
    let cards: Flow[] = [host];
    const step = (changes: Flow[]) => {
      cards = [...apply(cards, changes), ...changes.filter((f) => !cards.some((c) => c.key === f.key))];
      within(cards);
    };
    step(wire(cards, 2).changes);
    step(wire(cards, 3).changes);
    step(wire(cards, 4).changes);
    for (const t of ["chat", "embeddings", "classify", "stt", "tts", "image"] as Capability[]) {
      step(setTypesEnabled(cards, [t], false, byId).changes);
      for (const card of cards) step(moveType(cards, card, "embeddings", byId));
      step(setTypesEnabled(cards, [t], true, byId).changes);
      for (const card of cards) step(moveType(cards, card, "stt", byId));
    }
    expect(triggerTypes(cards, byId).off).toEqual([]);
    expect(cards.filter(hasCard)).toHaveLength(4);
  });
});

describe("saved rules come back as stored", () => {
  it("derives the switched-on types from the stored scopes", () => {
    expect(triggerTypes(narrow(), byId)).toMatchObject({ offered: ["chat", "completions", "embeddings", "stt", "tts"], enabled: ["chat", "completions", "tts"], off: ["embeddings", "stt"] });
    expect(triggerTypes([flowFromRoute(route(1, { applies_to: ["chat"] }))], byId)).toMatchObject({ enabled: ["chat"], off: ["completions", "embeddings", "stt", "tts"] });
    const { onChange } = renderCanvas(narrow());
    expect(screen.getByTestId("request-type-embeddings")).toHaveAttribute("aria-pressed", "false");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("shows a stored type no wired server serves apart, with Remove, and never compiles it", () => {
    const flow = flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts", "image"] }));
    expect(triggerTypes([flow], byId)).toEqual({ wired: true, offered: ["tts"], enabled: ["tts"], off: [], stale: [{ type: "image", cards: ["piper"], served: false }] });
    // a save leaves it out, and the readout says so
    expect(compileFlow(flow, byId).input?.applies_to).toEqual(["tts"]);
    expect(compileFlow(flow, byId).notes).toEqual(["Images: none of this rule's servers serves it, so saving leaves it out (that type then follows the * rule or Smart Auto-Routing)."]);
    expect(isDirty(flow, flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts", "image"] })), byId)).toBe(false);
    expect(cableSummary([flow], byId)).toEqual([{ key: flow.key, text: "Text to speech for assistant → piper" }]); // what goes down the wire
    const { onChange } = renderCanvas([flow]);
    expect(onChange).not.toHaveBeenCalled();
    expect(chips()).toEqual([["request-type-tts", "true"]]);
    const stale = screen.getByTestId("trigger-types-stale");
    expect(stale).toHaveTextContent("Images: not served by any wired server");
    expect(stale).toHaveTextContent("Never saved with the rule: saving leaves it out.");
    expect(screen.getByTestId("readout-left-out")).toHaveTextContent("Images: none of this rule's servers serves it, so saving leaves it out");
    // unmeasured React Flow nodes are hidden in jsdom (no accessible names there): queried by test id
    const remove = within(stale).getByTestId("trigger-types-remove");
    expect(remove).toHaveAttribute("aria-label", "Remove request types no wired server serves");
    expect(remove).toHaveTextContent("Remove");
    fireEvent.click(remove);
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ key: flow.key, appliesTo: ["tts"] }));
    expect(removeStale([flow], byId)).toEqual([expect.objectContaining({ appliesTo: ["tts"] })]);
  });

  it("names a stored type another card does serve after the card that cannot", () => {
    const cards = groupCards([flowFromRoute(route(1, { primary_backend_id: 5, applies_to: ["chat", "completions", "tts"] })), flowFromRoute(route(2, { primary_backend_id: 2, applies_to: ["image"] }))]);
    expect(triggerTypes(cards, byId).stale).toEqual([
      { type: "tts", cards: ["gpu"], served: true },
      { type: "image", cards: ["piper"], served: false },
    ]);
    renderCanvas(cards);
    expect(screen.getByTestId("trigger-types-stale")).toHaveTextContent("Images: not served by any wired server");
    expect(screen.getByTestId("trigger-types-stale")).toHaveTextContent("Text to speech: not served by the gpu card's servers");
    // switching it on hands it to the card that can serve it
    expect(setTypesEnabled(cards, ["tts"], true, byId).changes.map((f) => [f.routeId, f.appliesTo])).toEqual([
      [1, ["chat", "completions"]],
      [2, ["tts", "image"]],
    ]);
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

  it("offers only the servers of what the trigger routes, voices and classifiers labelled", () => {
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
    // a trigger not named yet whose Piper card routes text to speech
    const flow = newFlow({ key: "f1", model: "", primary: newStep({ key: "p", backend_id: 2, upstream_model: "" }) });
    const { rerender } = renderCanvas([flow], ["narrator", "llama3"]);
    expect(groupsOf(screen.getByLabelText("Requested model"))).toEqual([["Text to speech", "de_DE-thorstenvoice · manual", "en_US-lessacvoice", "llama3voice"]]);
    expect(groupsOf(screen.getByLabelText("Model on this server"))).toEqual([["Text to speech", "de_DE-thorstenvoice · manual", "en_US-lessacvoice"]]);
    // a name of its own is kept
    rerender([{ ...flow, primary: { ...flow.primary!, upstream_model: "my-voice" } }]);
    const model = screen.getByLabelText("Model on this server");
    fireEvent.focus(model);
    const list = document.getElementById(model.getAttribute("aria-controls")!)!;
    expect([...list.querySelectorAll("[role=option]")].map((o) => o.textContent)).toContain('Use custom name "my-voice"');
  });

  it("keeps the whole list, routing rules included, while no server is wired", () => {
    renderCanvas([newFlow({ key: "f1", model: "" })], ["assistant", "llama3"]);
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

describe("the live test starts on what the trigger routes", () => {
  async function addTest() {
    fireEvent.click(screen.getByRole("button", { name: "Add Test Request (Live Simulator)" }));
    return within(await screen.findByTestId("test-node"));
  }
  const narrator = (applies_to: Route["applies_to"], over: Partial<Route> = {}) => flowFromRoute(route(9, { public_model_name: "narrator", primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to, ...over }));

  it("follows the trigger's first request type until another one is picked", async () => {
    const { rerender } = renderCanvas([narrator(["tts"])]);
    const node = await addTest();
    expect(node.getByLabelText("Request type")).toHaveValue("tts");
    rerender([narrator(["stt", "tts"], { primary_backend_id: 1 })]);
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

  it("starts on chat for every request type, and drops a picked kind the trigger it is wired to does not route", () => {
    expect(testKindFor(null)).toBe("chat");
    expect(testKindFor(["completions"])).toBe("chat");
    expect(testKindFor(["tts", "stt"])).toBe("stt");
    expect(testKindFor(["classify", "embeddings"])).toBe("embeddings");
    expect(triggerScope([narrator(["tts"])], byId)).toEqual(["tts"]);
    expect(modeOnWiring("chat", ["tts"])).toBeUndefined();
    expect(modeOnWiring("tts", ["tts", "stt"])).toBe("tts");
    expect(modeOnWiring("image", null)).toBe("image");
    expect(modeOnWiring(undefined, ["tts"])).toBeUndefined();
  });
});
