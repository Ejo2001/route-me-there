import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { FlowCanvas } from "@/components/FlowCanvas";
import type { Backend, Route } from "@/lib/api";
import {
  CARD_EXTRA_H,
  cardFor,
  cardHandles,
  cardsOf,
  cardTypes,
  compileCards,
  compileFlow,
  flowFromRoute,
  groupCards,
  layoutFlows,
  looseCard,
  matchFlow,
  NO_TYPE,
  newFlow,
  newStep,
  NODE_H,
  nodeId,
  planTestRun,
  standaloneBlock,
  wireCard,
  withServers,
  type Flow,
} from "@/lib/flow";
import { SLOW_TEST } from "@/test/timeouts";

const server = (id: number, name: string, over: Partial<Backend> = {}): Backend => ({
  id, name, provider_type: "ollama", base_url: `http://${name}:11434`, health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["assistant"], models_synced_at: null, has_api_key: false, has_webhook_token: false,
  created_at: "", updated_at: "", ...over,
});
const ollama = server(1, "ollama", { capabilities: ["chat", "completions", "embeddings", "stt", "tts"] });
const piper = server(2, "piper", { provider_type: "piper", capabilities: ["tts"], discovered_models: ["en_US-lessac"] });
const gpu = server(3, "gpu", { provider_type: "llamacpp", capabilities: ["chat", "completions", "embeddings"] });
const backends = [ollama, piper, gpu];
const byId = new Map(backends.map((b) => [b.id, b]));

const route = (id: number, over: Partial<Route> = {}): Route =>
  ({
    id, public_model_name: "assistant", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: "assistant", fallback_backend_id: null, fallback_upstream_model: null,
    offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [], race_strategy: "complete",
    timeout_seconds: null, primary_backend_name: null, fallback_backend_name: null, created_at: "", updated_at: "", ...over,
  }) as Route;

/** "assistant": the Ollama rule for every other request type, and a Piper rule for text to speech. */
const saved = () => groupCards([flowFromRoute(route(1)), flowFromRoute(route(2, { primary_backend_id: 2, primary_upstream_model: "en_US-lessac", applies_to: ["tts"] }))]);

describe("cards: the rules of one model name hang off one trigger", () => {
  it("groups saved rules by workspace and name, the rule for every other request type hosting them", () => {
    const [host, card] = saved();
    expect(host.trigger).toBeUndefined();
    expect(card.trigger).toBe(host.key);
    expect(cardsOf([host, card], card).map((f) => f.key)).toEqual([host.key, card.key]);
    // the same name in another workspace is a trigger of its own; a single rule is untouched
    const elsewhere = groupCards([flowFromRoute(route(1)), flowFromRoute(route(2, { workspace: "Lab", applies_to: ["tts"] }))]);
    expect(elsewhere.map((f) => f.trigger)).toEqual([undefined, undefined]);
    const single = flowFromRoute(route(1));
    expect(groupCards([single])[0]).toBe(single);
    // a card whose trigger is gone has a trigger of its own again
    const orphan = { ...newFlow({ key: "d", model: "x" }), trigger: "gone" };
    expect(groupCards([orphan])[0].trigger).toBeUndefined();
  });

  it("knows what each card handles: a list, or every other request type its servers serve", () => {
    const cards = saved();
    expect(cardHandles(cards, cards[0], byId)).toEqual({
      serves: ["chat", "completions", "embeddings", "stt", "tts"],
      handles: ["chat", "completions", "embeddings", "stt"], // not text to speech: the Piper card has it
      shared: ["tts"], // only what another card serves too gets a chip
      owner: { tts: "piper" },
      stale: [],
      conflict: null,
      single: false,
    });
    expect(cardHandles(cards, cards[1], byId)).toMatchObject({ handles: ["tts"], shared: ["tts"], owner: {}, conflict: null });
    expect(cardHandles([cards[0]], cards[0], byId)).toMatchObject({ handles: ["chat", "completions", "embeddings", "stt", "tts"], shared: [], single: true });
    expect(cardTypes(cards, cards[1], byId)).toEqual({ handles: ["tts"], stale: [] });
  });

  it("flags two cards for one request type, and a card that handles nothing yet", () => {
    const [host, card] = saved();
    const both = [{ ...host, appliesTo: ["chat", "tts"] as const }, card].map((f) => ({ ...f, appliesTo: f.appliesTo ? [...f.appliesTo] : f.appliesTo })) as Flow[];
    expect(cardHandles(both, both[0], byId).conflict).toBe("Text to speech is also handled by the piper card: each request type goes to one card.");
    expect(cardHandles(both, both[1], byId).conflict).toBe("Text to speech is also handled by the ollama card: each request type goes to one card.");
    const twoOpen = [host, { ...card, appliesTo: null }];
    expect(cardHandles(twoOpen, twoOpen[1], byId).conflict).toBe("The ollama card also takes every other request type: use the Handles chips to pick what each card handles.");
    expect(compileCards(twoOpen, byId).inputs).toBeNull();
    expect(cardHandles([host, { ...card, appliesTo: [] }], { ...card, appliesTo: [] }, byId).conflict).toBe(NO_TYPE);
    expect(NO_TYPE).toBe("This card handles no request type: switch one on in the trigger's Request types (or remove the card).");
    expect(compileFlow({ ...card, appliesTo: [] }, byId).problems).toContain(NO_TYPE);
    // a card without a server yet: "pick a server" says it all
    const blank = { ...card, appliesTo: [], primary: newStep({ backend_id: null }) };
    expect(compileFlow(blank, byId).problems).toEqual(["Pick a server for the Route to Server block."]);
  });

  it("compiles every card to a rule of the same name; a rule that never had a list sends what it always did", () => {
    const { inputs, problems } = compileCards(saved(), byId);
    expect(problems).toEqual([]);
    expect(inputs!.map((i) => i.public_model_name)).toEqual(["assistant", "assistant"]);
    expect(inputs![0]).not.toHaveProperty("applies_to");
    expect(inputs![1].applies_to).toEqual(["tts"]);
  });
});

describe("wiring a trigger that has a card into another block", () => {
  const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "o", backend_id: 1 }) });

  it("makes a dropped Piper block a card for text to speech: never a race, never refused", () => {
    const block = standaloneBlock("server", "Default", { x: 900, y: 40 });
    const withPiper = { ...block, primary: { ...block.primary!, backend_id: 2 } };
    const result = wireCard([host, withPiper], host, { nodeId: nodeId.step(withPiper.key, withPiper.primary!.key), flowKey: withPiper.key, kind: "step", stepKey: withPiper.primary!.key }, byId);
    if ("refused" in result) throw new Error(result.refused);
    expect(result.card).toMatchObject({ key: withPiper.key, trigger: "h", model: "assistant", appliesTo: ["tts"], kind: "direct", primary: { backend_id: 2, pos: { x: 900, y: 40 } } });
    expect(result.card.standalone).toBeUndefined();
    expect(host.kind).toBe("direct"); // the first card is left as it is: no race
    // the Ollama card keeps every other request type; text to speech now goes to Piper
    const cards = [host, result.card];
    expect(cardHandles(cards, host, byId).handles).toEqual(["chat", "completions", "embeddings", "stt"]);
    expect(cardFor(cards, "tts")?.key).toBe(withPiper.key);
    expect(cardFor(cards, "chat")?.key).toBe("h");
  });

  it("works whatever the first card is (a Load Balancer or a Group block included)", () => {
    for (const first of [
      newFlow({ key: "lb", model: "assistant", kind: "balancer", balancer: {}, race: [newStep({ backend_id: 1 }), newStep({ backend_id: 3 })] }),
      newFlow({ key: "g", model: "assistant", kind: "group", group: { key: "gg", members: [newStep({ backend_id: 1 })] } }),
      newFlow({ key: "r", model: "assistant", kind: "race", race: [newStep({ backend_id: 1 }), newStep({ backend_id: 3 })] }),
    ]) {
      const block = { ...standaloneBlock("server", "Default"), primary: newStep({ backend_id: 2 }) };
      const result = wireCard([first, block], first, { nodeId: nodeId.step(block.key, block.primary!.key), flowKey: block.key, kind: "step", stepKey: block.primary!.key }, byId);
      expect(result).toMatchObject({ card: { trigger: first.key, appliesTo: ["tts"] } });
    }
  });

  it("moves an unwired block of the trigger's cards into a card of its own, where it stands", () => {
    const loose = newStep({ key: "l", backend_id: 2 });
    const busy = { ...host, loose: [loose] };
    const result = wireCard([busy], busy, { nodeId: nodeId.step("h", "l"), flowKey: "h", kind: "step", stepKey: "l" }, byId, () => ({ x: 5, y: 6 }));
    if ("refused" in result) throw new Error(result.refused);
    expect(result.changes[0].loose).toEqual([]);
    expect(result.card).toMatchObject({ trigger: "h", appliesTo: ["tts"], primary: { backend_id: 2, pos: { x: 5, y: 6 } } });
    // a block already part of a card: nothing happens, and it says why
    expect(wireCard([busy], busy, { nodeId: nodeId.step("h", "o"), flowKey: "h", kind: "step", stepKey: "o" }, byId)).toEqual({ refused: "This block is already part of a card of this trigger." });
  });

  it("gives a card without a server its request types once one is picked", () => {
    const block = standaloneBlock("server", "Default");
    const result = wireCard([host, block], host, { nodeId: nodeId.step(block.key, block.primary!.key), flowKey: block.key, kind: "step", stepKey: block.primary!.key }, byId);
    if ("refused" in result) throw new Error(result.refused);
    expect(result.card.appliesTo).toEqual([]); // nothing yet: its server is not picked
    const picked = { ...result.card, primary: { ...result.card.primary!, backend_id: 2 } };
    expect(withServers([host, result.card], [host, picked], byId)).toEqual([{ ...picked, appliesTo: ["tts"] }]);
  });

  it("lets an unwired draft card stand on its own again", () => {
    const card = { ...newFlow({ key: "c", model: "assistant", trigger: "h", appliesTo: ["tts"] }), loose: [newStep({ key: "p", backend_id: 2 })] };
    expect(looseCard(card)).toMatchObject({ standalone: true, primary: { key: "p" }, loose: [] });
    expect(looseCard(card)?.trigger).toBeUndefined();
    expect(looseCard(newFlow({ key: "e", trigger: "h" }))).toBeNull();
  });
});

describe("the canvas draws the cards of one trigger", () => {
  it("one trigger block, every card's wire starting at it, the cards stacked below each other", () => {
    const [host, card] = saved();
    const { nodes, edges } = layoutFlows([host, card]);
    expect(nodes.filter((n) => n.type === "trigger").map((n) => n.id)).toEqual([nodeId.trigger(host.key)]);
    expect(edges.filter((e) => e.kind === "trigger->primary").map((e) => e.source)).toEqual([nodeId.trigger(host.key), nodeId.trigger(host.key)]);
    const [a, b] = nodes.filter((n) => n.type === "server").map((n) => n.position.y);
    // the second card is below the first one, clear of its Handles chips and Race with… row
    expect(b - a).toBeGreaterThanOrEqual(NODE_H + CARD_EXTRA_H + 24);
  });

  // slow: the canvas with several cards of one trigger (see timeouts.ts)
  it("shows Handles on each card, a conflict on both, and blocks saving them", () => {
    const [host, card] = saved();
    const clash = { ...host, appliesTo: ["chat", "tts"] } as Flow;
    const onSaveCards = vi.fn(async () => null);
    render(
      <FlowCanvas flows={[clash, card]} dirtyKeys={new Set([clash.key])} activeKey={clash.key} backends={backends} allModels={["assistant"]} savingKey={null} onChange={vi.fn()} onActivate={vi.fn()} onSave={vi.fn()} onSaveCards={onSaveCards} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />,
    );
    expect(screen.getAllByTestId("card-handles")).toHaveLength(2);
    expect(screen.getAllByTestId("card-conflict").map((c) => c.textContent)).toEqual([
      "Text to speech is also handled by the piper card: each request type goes to one card.",
      "Text to speech is also handled by the ollama card: each request type goes to one card.",
    ]);
    expect(screen.getByTestId("trigger-cards")).toHaveTextContent("2 cards");
    const readout = within(screen.getByTestId("flow-readout"));
    expect(readout.getByTestId("readout-cards")).toHaveTextContent("One of 2 cards");
    expect(readout.getByRole("button", { name: /Save cards/ })).toBeDisabled();
  }, SLOW_TEST);

  it("saves every card of the trigger together", () => {
    const [host, card] = saved();
    const onSaveCards = vi.fn(async () => null);
    const onSave = vi.fn();
    render(
      <FlowCanvas flows={[host, card]} dirtyKeys={new Set([card.key])} activeKey={card.key} backends={backends} allModels={["assistant"]} savingKey={null} onChange={vi.fn()} onActivate={vi.fn()} onSave={onSave} onSaveCards={onSaveCards} onDiscard={vi.fn()} onDelete={vi.fn()} onOpenBuilder={vi.fn()} />,
    );
    fireEvent.click(within(screen.getByTestId("flow-readout")).getByRole("button", { name: /Save cards/ }));
    expect(onSave).not.toHaveBeenCalled();
    expect(onSaveCards).toHaveBeenCalledWith([expect.objectContaining({ key: host.key }), expect.objectContaining({ key: card.key })]);
  });
});

describe("tests and requests follow the card of their request type", () => {
  it("matches a saved name per request type, as the engine does", () => {
    const flows = saved();
    expect(matchFlow(flows, "assistant", "tts")?.key).toBe(flows[1].key);
    expect(matchFlow(flows, "assistant", "chat")?.key).toBe(flows[0].key);
    const onlyTts = [flows[1]];
    expect(matchFlow(onlyTts, "assistant", "chat")).toBeNull();
  });

  it("sends a wired test through the card that handles its type, and says when none does", () => {
    const flows = saved();
    expect(planTestRun(flows[0], "", flows, byId, "tts")).toMatchObject({ flow: { key: flows[1].key }, route: { applies_to: ["tts"] }, error: null });
    expect(planTestRun(flows[0], "", flows, byId, "chat").flow?.key).toBe(flows[0].key);
    const scoped = [{ ...flows[0], appliesTo: ["chat"] } as Flow, flows[1]];
    expect(planTestRun(scoped[0], "", scoped, byId, "image").error).toBe("No card of this trigger handles Images requests.");
  });
});
