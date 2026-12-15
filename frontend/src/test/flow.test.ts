import { describe, expect, it } from "vitest";
import type { Backend, Route } from "@/lib/api";
import { allKnownModels } from "@/lib/api";
import { addRaceBlock, addServerBlock, autoArrange, COLUMN_X, compileFlow, connect, connectAcross, connectAcrossWhy, connectBlocks, HAS_CARD, describeFlow, disconnectEdge, flowFromRoute, isEmptyStandalone, layoutFlow, layoutFlows, migratePositions, modelMissingOnServer, NODE_H, newFlow, newStep, nodeId, removeRaceBlock, removeStep, sentenceSegments, standaloneBlock, updateStep, type Flow } from "@/lib/flow";

const backend = (id: number, name: string, wol = false, models: string[] = ["gemma4:12b", "gemma4:e4b"]): Backend => ({
  id, name, provider_type: "llamacpp", base_url: `http://${name}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 5,
  last_checked_at: null, wol_enabled: wol, mac_address: wol ? "AA:BB:CC:DD:EE:FF" : null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: models, models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
});
const route = (over: Partial<Route> = {}): Route => ({
  id: 7, public_model_name: "gemma4:12b", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 2, primary_upstream_model: "gemma4:12b", fallback_backend_id: null,
  fallback_upstream_model: null, offline_policy: "FAIL_IMMEDIATELY", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [],
  race_strategy: "complete", timeout_seconds: null, primary_backend_name: "Server 2", fallback_backend_name: null, created_at: "", updated_at: "", ...over,
});
const gpuNode1 = backend(1, "gpu-node-1", false, ["bonsai-2:27b"]);
const s2 = backend(2, "Server 2");
const s3 = backend(3, "Server 3", true, ["my-model-a"]);
const s4 = backend(4, "Server 4", false, ["my-model-b"]);
const byId = new Map([[1, gpuNode1], [2, s2], [3, s3], [4, s4]]);

describe("plain-English readout", () => {
  it("describes a direct rule exactly like the spec", () => {
    const f = newFlow({ model: "bonsai-2:27b", primary: newStep({ backend_id: 1 }) });
    expect(describeFlow(f, byId)).toBe("If requested model == `bonsai-2:27b` ➔ send to `gpu-node-1` (error if unavailable).");
    expect(sentenceSegments("a `b` c")).toEqual([{ text: "a ", code: false }, { text: "b", code: true }, { text: " c", code: false }]);
  });

  it("describes a cross-model fallback and a race", () => {
    const f = newFlow({ model: "gemma4:12b", primary: newStep({ backend_id: 2 }), fallback: newStep({ backend_id: 1, upstream_model: "gemma4:e4b" }) });
    expect(describeFlow(f, byId)).toBe("If requested model == `gemma4:12b` ➔ send to `Server 2`, and if unavailable ➔ send to `gpu-node-1` (`gemma4:e4b`).");
    const race = newFlow({ model: "my-custom-model", kind: "race", race: [newStep({ backend_id: 3, upstream_model: "my-model-a" }), newStep({ backend_id: 4, upstream_model: "my-model-b" })] });
    expect(describeFlow(race, byId)).toBe("If requested model == `my-custom-model` ➔ race `Server 3` (`my-model-a`) and `Server 4` (`my-model-b`), return the first complete answer.");
    expect(describeFlow(newFlow({ model: "x" }), byId)).toBe("If requested model == `x` ➔ connect a Route to Server block.");
    expect(describeFlow(newFlow(), byId)).toBe("If requested model == … ➔ connect a Route to Server block.");
  });

  it("describes the catch-all trigger and compiles it with pass-through model names", () => {
    const f = newFlow({ model: "*", primary: newStep({ backend_id: 2 }), fallback: newStep({ backend_id: 1 }) });
    expect(describeFlow(f, byId)).toBe("If any model is requested (catch-all) ➔ send to `Server 2`, and if unavailable ➔ send to `gpu-node-1`.");
    const compiled = compileFlow(f, byId);
    expect(compiled.problems).toEqual([]);
    expect(compiled.input).toMatchObject({ public_model_name: "*", primary_upstream_model: "*", fallback_upstream_model: "*", offline_policy: "FALLBACK_MODEL" });
  });

  it("mentions wake-on-demand", () => {
    const f = newFlow({ model: "m", primary: newStep({ backend_id: 3, wake: true }) });
    expect(describeFlow(f, byId)).toBe("If requested model == `m` ➔ send to `Server 3`, waking it first if asleep.");
  });
});

describe("modelMissingOnServer", () => {
  it("flags a model the server does not list, and stays quiet when nothing can be checked", () => {
    const server = { discovered_models: ["llama3:latest", "gemma4:12b"] };
    expect(modelMissingOnServer(server, "qwen3:32b", "m")).toBe(true);
    expect(modelMissingOnServer(server, "gemma4:12b", "m")).toBe(false);
    expect(modelMissingOnServer(server, "", "gemma4:12b")).toBe(false); // blank = same as requested
    expect(modelMissingOnServer(server, "", "bonsai")).toBe(true);
    expect(modelMissingOnServer(server, "llama3", "m")).toBe(false); // :latest is the same model
    expect(modelMissingOnServer(server, "", "*")).toBe(false); // catch-all resolves per request
    expect(modelMissingOnServer({ discovered_models: [] }, "x", "m")).toBe(false); // server lists nothing
    expect(modelMissingOnServer(undefined, "x", "m")).toBe(false);
  });
});

describe("compileFlow", () => {
  it("maps a direct flow with wake to WAKE_ON_DEMAND and a fallback flow to FALLBACK_MODEL", () => {
    const wake = compileFlow(newFlow({ model: "m", primary: newStep({ backend_id: 3, wake: true }) }), byId);
    expect(wake.problems).toEqual([]);
    expect(wake.input).toMatchObject({ routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 3, primary_upstream_model: "m", offline_policy: "WAKE_ON_DEMAND", fallback_backend_id: null });
    const fb = compileFlow(newFlow({ model: "m", primary: newStep({ backend_id: 3, wake: true }), fallback: newStep({ backend_id: 2, upstream_model: "gemma4:e4b" }) }), byId);
    expect(fb.input).toMatchObject({ offline_policy: "FALLBACK_MODEL", fallback_backend_id: 2, fallback_upstream_model: "gemma4:e4b", fallback_wake_primary: true, fallback_wake_if_sleeping: false });
  });

  it("maps a race and reports problems for incomplete flows", () => {
    const race = compileFlow(newFlow({ model: "r", kind: "race", race: [newStep({ backend_id: 3, wake: true }), newStep({ backend_id: 4 })] }), byId);
    expect(race.input).toMatchObject({ routing_mode: "RACE_FASTEST", offline_policy: "WAKE_ON_DEMAND" });
    expect(race.input?.race_targets).toEqual([
      { backend_id: 3, upstream_model_name: "r", priority_weight: 1, wake_if_sleeping: true, params: null },
      { backend_id: 4, upstream_model_name: "r", priority_weight: 1, wake_if_sleeping: false, params: null },
    ]);
    expect(compileFlow(newFlow({ model: "r", kind: "race", race: [newStep({ backend_id: 3 })] }), byId).problems).toContain("A race needs at least two Route to Server blocks connected.");
    expect(compileFlow(newFlow({ model: "" }), byId).problems).toEqual(["Choose which requested model this rule applies to.", "Connect a Route to Server block to the trigger."]);
    expect(compileFlow(newFlow({ model: "m", primary: newStep({ backend_id: 1, wake: true }) }), byId).problems).toEqual(["gpu-node-1 has no Wake-on-LAN configured, so it cannot be woken on demand."]);
    expect(compileFlow(newFlow({ model: "m", primary: newStep({ backend_id: 2 }), fallback: newStep({ backend_id: 2 }) }), byId).problems).toEqual(["The fallback must be a different server or a different model than the primary."]);
    expect(compileFlow(newFlow({ model: "m", primary: newStep({ backend_id: 2 }), loose: [newStep()] }), byId).problems).toEqual(["1 server block is not connected yet (wire or remove it)."]);
  });

  it("round-trips a saved route through flowFromRoute", () => {
    const r = route({ offline_policy: "FALLBACK_MODEL", fallback_backend_id: 1, fallback_upstream_model: "gemma4:e4b", fallback_wake_primary: false, fallback_wake_if_sleeping: false });
    const flow = flowFromRoute(r);
    expect(flow.kind).toBe("direct");
    expect(flow.primary).toMatchObject({ backend_id: 2, upstream_model: "", wake: false });
    expect(flow.fallback).toMatchObject({ backend_id: 1, upstream_model: "gemma4:e4b" });
    expect(compileFlow(flow, byId).input).toMatchObject({ public_model_name: "gemma4:12b", primary_upstream_model: "gemma4:12b", fallback_upstream_model: "gemma4:e4b", offline_policy: "FALLBACK_MODEL" });
    const raceRoute = route({ routing_mode: "RACE_FASTEST", primary_backend_id: null, primary_upstream_model: null, offline_policy: "WAKE_ON_DEMAND", race_targets: [{ backend_id: 3, upstream_model_name: "a", priority_weight: 1, wake_if_sleeping: true }, { backend_id: 4, upstream_model_name: "gemma4:12b", priority_weight: 1, wake_if_sleeping: false }] });
    const rf = flowFromRoute(raceRoute);
    expect(rf.kind).toBe("race");
    expect(rf.race.map((s) => [s.backend_id, s.upstream_model, s.wake])).toEqual([[3, "a", true], [4, "", false]]);
  });
});

describe("block operations", () => {
  it("adds blocks into the next free slot and wires loose blocks", () => {
    let f = newFlow({ model: "m" });
    const a = addServerBlock(f, { backend_id: 2 });
    expect(a.flow.primary?.key).toBe(a.step.key);
    const b = addServerBlock(a.flow, { backend_id: 1 });
    expect(b.flow.fallback?.key).toBe(b.step.key);
    const c = addServerBlock(b.flow, { backend_id: 4 }, true);
    expect(c.flow.loose).toHaveLength(1);
    // the loose block replaces the fallback when wired from "If Unavailable"; the old fallback becomes loose
    f = connectBlocks(c.flow, { handle: "server:unavailable", stepKey: a.step.key }, c.step.key);
    expect(f.fallback?.key).toBe(c.step.key);
    expect(f.loose.map((s) => s.key)).toEqual([b.step.key]);
    expect(connectBlocks(f, { handle: "server:unavailable", stepKey: c.step.key }, b.step.key)).toBe(f); // fallback has no second hop
    f = removeStep(f, b.step.key);
    expect(f.loose).toEqual([]);
  });

  it("never turns a second wire from the trigger into a race; a race is built on purpose and taken apart again", () => {
    const base = addServerBlock(newFlow({ model: "m" }), { backend_id: 3 });
    const loose = addServerBlock(base.flow, { backend_id: 4 }, true);
    // a second wire from a trigger that has a card: refused here, with the reason (the canvas makes it another card)
    const second = connect(loose.flow, { handle: "trigger:out" }, loose.step.key);
    expect(second.flow).toBe(loose.flow);
    expect(second.refused).toBe(HAS_CARD);
    // racing is explicit: the Race block (Race with… on the card does this)
    let f: Flow = { ...addRaceBlock(loose.flow), race: [loose.flow.primary!, loose.step], loose: [] };
    expect(f.kind).toBe("race");
    expect(f.race.map((s) => s.backend_id)).toEqual([3, 4]);
    f = disconnectEdge(f, "race->target", loose.step.key);
    expect(f.race).toHaveLength(1);
    expect(f.loose.map((s) => s.backend_id)).toEqual([4]);
    f = connectBlocks(f, { handle: "race:out" }, loose.step.key);
    expect(f.race).toHaveLength(2);
    f = removeRaceBlock(f);
    expect(f.kind).toBe("direct");
    expect(f.primary?.backend_id).toBe(3);
    expect(f.loose.map((s) => s.backend_id)).toEqual([4]);
    expect(addRaceBlock(f).race.map((s) => s.backend_id)).toEqual([3]);
    const detached = disconnectEdge(f, "trigger->primary");
    expect(detached.primary).toBeNull();
    expect(detached.loose).toHaveLength(2);
  });

  it("updates steps in any slot and lays flows out left to right", () => {
    const race = newFlow({ model: "r", kind: "race", race: [newStep({ key: "a", backend_id: 3 }), newStep({ key: "b", backend_id: 4 })], fallback: newStep({ key: "fb", backend_id: 2 }) });
    const updated = updateStep(race, "b", { wake: true, upstream_model: "x" });
    expect(updated.race[1]).toMatchObject({ wake: true, upstream_model: "x" });
    const direct = newFlow({ key: "d", model: "m", primary: newStep({ key: "p", backend_id: 2 }), fallback: newStep({ key: "f", backend_id: 1 }) });
    const { nodes, edges, originYByFlow } = layoutFlows([direct, race]);
    expect(nodes.filter((n) => n.flowKey === "d").map((n) => [n.type, n.position.x])).toEqual([["trigger", COLUMN_X[0]], ["server", COLUMN_X[1]], ["server", COLUMN_X[2]]]);
    // the backup block hangs below the "If Offline / Fails" port by default; user positions override everything
    const fallbackNode = nodes.find((n) => n.flowKey === "d" && n.slot === "fallback")!;
    expect(fallbackNode.position.y).toBeGreaterThan(nodes.find((n) => n.flowKey === "d" && n.slot === "primary")!.position.y);
    const moved = layoutFlows([direct], { [fallbackNode.id]: { x: 42, y: 7 }, "d:trigger": { x: -100, y: 300 } });
    expect(moved.nodes.find((n) => n.id === fallbackNode.id)!.position).toEqual({ x: 42, y: 7 });
    expect(moved.nodes.find((n) => n.id === "d:trigger")!.position).toEqual({ x: -100, y: 300 });
    expect(edges.filter((e) => e.flowKey === "d").map((e) => e.kind)).toEqual(["trigger->primary", "primary->fallback"]);
    expect(edges.filter((e) => e.flowKey === race.key).map((e) => e.kind)).toEqual(["trigger->race", "race->target", "race->target", "race->fallback"]);
    expect(originYByFlow[race.key]).toBeGreaterThan(0);
  });
});

describe("standalone blocks (dropped without a trigger)", () => {
  const server = (id: number) => {
    const flow = standaloneBlock("server", "Test 2", { x: 500, y: 40 });
    return { ...flow, primary: { ...flow.primary!, backend_id: id } };
  };

  it("are a block on their own: no trigger node, no wire, never a saveable rule", () => {
    const alone = server(2);
    expect(alone).toMatchObject({ standalone: true, workspace: "Test 2", kind: "direct" });
    const laid = layoutFlow(alone, 0);
    expect(laid.nodes.map((n) => [n.type, n.position])).toEqual([["server", { x: 500, y: 40 }]]);
    expect(laid.edges).toEqual([]);
    expect(compileFlow(alone, byId)).toEqual({ input: null, problems: ["This block has no trigger yet: add an Incoming Model Request block and drag its Route to ➔ port onto this block."] });
    expect(describeFlow(alone, byId)).toBe("Standalone Route to Server block (`Server 2`): not part of a rule yet.");
    const race = standaloneBlock("race", "Default");
    expect(layoutFlow(race, 0).nodes.map((n) => n.type)).toEqual(["race"]);
    expect(isEmptyStandalone(race)).toBe(false);
    expect(isEmptyStandalone(removeRaceBlock(race))).toBe(true);
    expect(isEmptyStandalone(removeStep(alone, alone.primary!.key))).toBe(true);
    expect(isEmptyStandalone(removeStep(newFlow({ primary: newStep({ key: "p" }) }), "p"))).toBe(false); // a rule keeps its trigger
  });

  it("wiring a trigger's Route to ➔ into a standalone server block makes it that rule's target, where it stands", () => {
    const trigger = newFlow({ key: "t", model: "bonsai-2:27b", workspace: "Test 2" });
    const alone = server(1);
    const at = { x: 777, y: 12 };
    const rule = connectAcross(trigger, { handle: "trigger:out" }, alone, alone.primary!.key, (id) => (id === nodeId.step(alone.key, alone.primary!.key) ? at : undefined));
    expect(rule).toMatchObject({ key: "t", kind: "direct", workspace: "Test 2", primary: { backend_id: 1, pos: at } });
    expect(rule.standalone).toBeUndefined();
    expect(layoutFlow(rule, 0).edges.map((e) => e.kind)).toEqual(["trigger->primary"]);
    expect(layoutFlow(rule, 0).nodes.find((n) => n.slot === "primary")!.position).toEqual(at);
    expect(compileFlow(rule, byId).input).toMatchObject({ public_model_name: "bonsai-2:27b", primary_backend_id: 1, workspace: "Test 2" });
  });

  it("chains standalone blocks: fallback between two server blocks, then the trigger takes the pair over as wired", () => {
    const a = server(2);
    const b = server(1);
    const pair = connectAcross(a, { handle: "server:unavailable", stepKey: a.primary!.key }, b, b.primary!.key);
    expect(pair).toMatchObject({ standalone: true, primary: { backend_id: 2 }, fallback: { backend_id: 1 }, loose: [] });
    const rule = connectAcross(newFlow({ key: "t", model: "m" }), { handle: "trigger:out" }, pair, pair.primary!.key);
    expect(layoutFlow(rule, 0).edges.map((e) => e.kind)).toEqual(["trigger->primary", "primary->fallback"]);
    expect(compileFlow(rule, byId).input).toMatchObject({ primary_backend_id: 2, fallback_backend_id: 1, offline_policy: "FALLBACK_MODEL" });
  });

  it("builds a race from a standalone race block and standalone servers", () => {
    let race = standaloneBlock("race", "Default", { x: 400, y: 0 });
    race = connectAcross(race, { handle: "race:out" }, server(3), "x"); // unknown target: nothing happens
    expect(race.race).toEqual([]);
    for (const id of [3, 4]) {
      const candidate = server(id);
      race = connectAcross(race, { handle: "race:out" }, candidate, candidate.primary!.key);
    }
    expect(race.race.map((s) => s.backend_id)).toEqual([3, 4]);
    const rule = connectAcross(newFlow({ key: "t", model: "racer" }), { handle: "trigger:out" }, race, "race", () => ({ x: 400, y: 0 }));
    expect(rule).toMatchObject({ kind: "race", racePos: { x: 400, y: 0 } });
    expect(compileFlow(rule, byId).input).toMatchObject({ routing_mode: "RACE_FASTEST", race_targets: [{ backend_id: 3 }, { backend_id: 4 }] });
    // a trigger that already has a target never joins a race implicitly: it gets another card (wireCard)
    const busy = newFlow({ key: "b", model: "racer", primary: newStep({ backend_id: 2 }) });
    expect(connectAcross(busy, { handle: "trigger:out" }, race, "race")).toBe(busy);
    expect(connectAcrossWhy(busy, { handle: "trigger:out" }, race, "race").refused).toBe(HAS_CARD);
  });

  it("refuses wires into blocks of another rule or that mean nothing", () => {
    const rule = newFlow({ key: "t", model: "m", primary: newStep({ key: "p", backend_id: 2 }) });
    const other = newFlow({ key: "o", model: "n", primary: newStep({ key: "q", backend_id: 1 }) });
    expect(connectAcross(rule, { handle: "trigger:out" }, other, "q")).toBe(rule); // not standalone
    const alone = server(1);
    expect(connectAcross(rule, { handle: "race:out" }, alone, alone.primary!.key)).toBe(rule); // the rule has no race block
    expect(connectAcross(alone, { handle: "trigger:out" }, alone, alone.primary!.key)).toBe(alone);
  });
});

describe("allKnownModels", () => {
  it("unions discovered models of enabled servers with rule names", () => {
    const disabled = { ...s4, is_enabled: false };
    expect(allKnownModels([gpuNode1, s2, s3, disabled], [route({ public_model_name: "my-custom-model" })])).toEqual(["bonsai-2:27b", "gemma4:12b", "gemma4:e4b", "my-custom-model", "my-model-a"]);
  });
});

describe("All Flows spacing", () => {
  const rule = (key: string) => newFlow({ key, model: key, primary: newStep({ key: `${key}p`, backend_id: 1 }), fallback: newStep({ key: `${key}f`, backend_id: 2 }) });
  const boxes = (nodes: ReturnType<typeof layoutFlows>["nodes"]) => {
    const out = new Map<string, { top: number; bottom: number }>();
    for (const n of nodes) {
      const box = out.get(n.flowKey) ?? { top: Infinity, bottom: -Infinity };
      out.set(n.flowKey, { top: Math.min(box.top, n.position.y), bottom: Math.max(box.bottom, n.position.y + NODE_H) });
    }
    return [...out.values()];
  };

  it("leaves wide corridors between columns and never lets two rules share a band", () => {
    expect(COLUMN_X[1] - COLUMN_X[0] - 320).toBeGreaterThanOrEqual(120); // blocks are 320px wide
    const { nodes } = layoutFlows(["a", "b", "c", "d"].map(rule));
    const bands = boxes(nodes);
    for (let i = 1; i < bands.length; i++) expect(bands[i].top - bands[i - 1].bottom).toBeGreaterThanOrEqual(100);
  });

  it("keeps every block the user placed exactly where it was put: nothing is pushed or snapped", () => {
    // the trigger, the wired primary and the backup were all dragged somewhere of the user's choosing
    const positions = { [nodeId.trigger("b")]: { x: 37, y: -500 }, [nodeId.step("b", "bp")]: { x: 999, y: -420 }, [nodeId.step("b", "bf")]: { x: 120, y: 2000 } };
    const { nodes } = layoutFlows([rule("a"), rule("b")], positions);
    for (const [id, pos] of Object.entries(positions)) expect(nodes.find((n) => n.id === id)!.position).toEqual(pos);
    // the never-arranged rule "a" is auto-spaced below everything the user placed
    const aTop = Math.min(...nodes.filter((n) => n.flowKey === "a").map((n) => n.position.y));
    expect(aTop).toBeGreaterThanOrEqual(2000 + NODE_H);
  });

  it("places a block wired into an arranged rule next to that rule's trigger, and a dropped block at its drop spot", () => {
    const positions = { [nodeId.trigger("c")]: { x: 3000, y: 800 } };
    const { nodes } = layoutFlows([rule("c")], positions);
    expect(nodes.find((n) => n.id === nodeId.step("c", "cp"))!.position).toEqual({ x: 3000 + COLUMN_X[1], y: 800 });
    const dropped = standaloneBlock("server", "Default", { x: -250, y: 4321 });
    expect(layoutFlows([dropped]).nodes[0].position).toEqual({ x: -250, y: 4321 });
  });

  it("Auto-Arrange tidies a view into non-overlapping bands, overriding hand-placed spots", () => {
    const flows = ["a", "b", "c"].map(rule);
    const messy = { [nodeId.trigger("b")]: { x: 0, y: 0 }, [nodeId.trigger("c")]: { x: 0, y: 10 } };
    const tidy = autoArrange(flows);
    expect(Object.keys(tidy)).toEqual(expect.arrayContaining([nodeId.trigger("a"), nodeId.trigger("b"), nodeId.step("c", "cf")]));
    const bands = boxes(layoutFlows(flows, { ...messy, ...tidy }).nodes);
    for (let i = 1; i < bands.length; i++) expect(bands[i].top - bands[i - 1].bottom).toBeGreaterThanOrEqual(100);
  });

  it("carries a draft's block positions over to the saved rule's node ids", () => {
    const draft = newFlow({ key: "f1", model: "m", primary: newStep({ key: "s1", backend_id: 2 }), fallback: newStep({ key: "s2", backend_id: 1, pos: { x: 5, y: 6 } }), triggerPos: { x: 1, y: 2 } });
    const saved = flowFromRoute(route({ id: 9, public_model_name: "m", fallback_backend_id: 1, fallback_upstream_model: "m", offline_policy: "FALLBACK_MODEL" }));
    const moved = migratePositions({ [nodeId.step("f1", "s1")]: { x: 3, y: 4 } }, draft, saved);
    expect(moved).toEqual({ [nodeId.trigger("route-9")]: { x: 1, y: 2 }, [nodeId.step("route-9", "r9-primary")]: { x: 3, y: 4 }, [nodeId.step("route-9", "r9-fallback")]: { x: 5, y: 6 } });
  });
});
