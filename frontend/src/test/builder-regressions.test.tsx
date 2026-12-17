import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FlowCanvas } from "@/components/FlowCanvas";
import type { Backend } from "@/lib/api";
import {
  addRaceBlock,
  BLOCK_W,
  cardsOf,
  connect,
  connectAcrossWhy,
  freeSpot,
  HAS_CARD,
  layoutFlows,
  newFlow,
  newStep,
  nodeId,
  NODE_H,
  standaloneBlock,
  wireCard,
  type Box,
  type Flow,
  type FlowHandle,
} from "@/lib/flow";
import { SLOW_TEST } from "@/test/timeouts";

const server = (id: number, name: string, over: Partial<Backend> = {}): Backend => ({
  id, name, provider_type: "ollama", base_url: `http://${name}:11434`, health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["assistant"], models_synced_at: null, has_api_key: false, has_webhook_token: false,
  created_at: "", updated_at: "", ...over,
});
const ollama = server(1, "ollama", { capabilities: ["chat", "completions", "embeddings", "stt", "tts"] });
const piper = server(2, "piper", { provider_type: "piper", capabilities: ["tts"] });
const backends = [ollama, piper];
const byId = new Map(backends.map((b) => [b.id, b]));

/** The canvas with the flows held in state, as RoutesPage holds them; `seen` gets every new list. */
function Stateful({ initial, seen }: { initial: Flow[]; seen: (flows: Flow[]) => void }) {
  const [flows, setFlows] = useState(initial);
  useEffect(() => {
    seen(flows);
  }, [flows, seen]);
  return (
    <FlowCanvas
      flows={flows}
      dirtyKeys={new Set(flows.map((f) => f.key))}
      activeKey={null}
      backends={backends}
      allModels={["assistant"]}
      savingKey={null}
      onChange={(f) => setFlows((list) => (list.some((x) => x.key === f.key) ? list.map((x) => (x.key === f.key ? f : x)) : [...list, f]))}
      onActivate={vi.fn()}
      onSave={vi.fn()}
      onDiscard={(f) => setFlows((list) => list.filter((x) => x.key !== f.key))}
      onDelete={vi.fn()}
      onOpenBuilder={vi.fn()}
    />
  );
}
/** Node positions as rendered (React Flow's transform), by node id. */
function positions(): Record<string, { x: number; y: number }> {
  const out: Record<string, { x: number; y: number }> = {};
  for (const node of document.querySelectorAll<HTMLElement>(".react-flow__node")) {
    const [, x, y] = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/.exec(node.style.transform) ?? [];
    out[node.getAttribute("data-id") ?? ""] = { x: Number(x), y: Number(y) };
  }
  return out;
}
const overlap = (a: { x: number; y: number }, b: { x: number; y: number }) => Math.abs(a.x - b.x) < BLOCK_W && Math.abs(a.y - b.y) < NODE_H;
const ctrlZ = (target: Element = document.body) => fireEvent.keyDown(target, { key: "z", ctrlKey: true });

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("bug: connecting Incoming Model Request to a Piper card was refused with no explanation", () => {
  it("adds the Piper block as a second card for text to speech", () => {
    const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "o", backend_id: 1 }) });
    const block = { ...standaloneBlock("server", "Default"), primary: newStep({ key: "p", backend_id: 2 }) };
    const result = wireCard([host, block], host, { nodeId: nodeId.step(block.key, "p"), flowKey: block.key, kind: "step", stepKey: "p" }, byId);
    expect(result).toMatchObject({ card: { trigger: "h", appliesTo: ["tts"], primary: { backend_id: 2 } } });
  });

  it("never refuses a wire without saying why", () => {
    const flows: Flow[] = [
      newFlow({ key: "blank", model: "m" }),
      newFlow({ key: "direct", model: "m", primary: newStep({ key: "p", backend_id: 1 }), loose: [newStep({ key: "l", backend_id: 2 })] }),
      newFlow({ key: "race", model: "m", kind: "race", race: [newStep({ key: "r1", backend_id: 1 }), newStep({ key: "r2", backend_id: 2 })], loose: [newStep({ key: "l", backend_id: 2 })] }),
      newFlow({ key: "lb", model: "m", kind: "balancer", balancer: {}, race: [newStep({ key: "b1", backend_id: 1 })], loose: [newStep({ key: "l", backend_id: 2 })] }),
      newFlow({ key: "group", model: "m", kind: "group", group: { key: "g", members: [newStep({ backend_id: 1 })] }, loose: [newStep({ key: "l", backend_id: 2 })] }),
      newFlow({ key: "gate", model: "m", timeout: { key: "t", seconds: 5, placement: "gate" }, loose: [newStep({ key: "l", backend_id: 2 })] }),
    ];
    const handles: Array<{ handle: FlowHandle; stepKey?: string }> = [
      { handle: "trigger:out" }, { handle: "server:unavailable", stepKey: "p" }, { handle: "server:unavailable", stepKey: "l" }, { handle: "race:out" }, { handle: "race:unavailable" },
      { handle: "timeout:primary" }, { handle: "timeout:slow" }, { handle: "group:unavailable" }, { handle: "balancer:out" },
    ];
    const targets = ["p", "l", "r1", "b1", "race", "balancer", "group", "timeout", "nowhere"];
    let refused = 0;
    for (const flow of flows)
      for (const source of handles)
        for (const target of targets) {
          const wired = connect(flow, source, target);
          if (wired.flow === flow) {
            refused += 1;
            expect(wired.refused?.trim().length ?? 0, `${flow.key} ${source.handle} -> ${target}`).toBeGreaterThan(20); // a sentence
          } else expect(wired.refused).toBeUndefined();
        }
    expect(refused).toBeGreaterThan(100);
  });
});

describe("bug: a new server block landed on top of the existing one, a race was created and both were wired to it", () => {
  it("never turns a trigger's second wire into a race or a load balancer", () => {
    const direct = newFlow({ key: "d", model: "m", primary: newStep({ key: "p", backend_id: 1 }), loose: [newStep({ key: "x", backend_id: 2 })] });
    expect(connect(direct, { handle: "trigger:out" }, "x")).toEqual({ flow: direct, refused: HAS_CARD });
    for (const block of [standaloneBlock("race", "Default"), standaloneBlock("balancer", "Default")]) {
      expect(connectAcrossWhy(direct, { handle: "trigger:out" }, block, block.kind === "race" ? "race" : "balancer")).toEqual({ flow: direct, refused: HAS_CARD });
    }
  });

  it("puts a block dropped on another one on the nearest free spot", () => {
    const taken: Box[] = [{ x: 100, y: 100, w: BLOCK_W, h: NODE_H }];
    expect(freeSpot({ x: 900, y: 100 }, { w: BLOCK_W, h: NODE_H }, taken)).toEqual({ x: 900, y: 100 }); // free: right there
    const spot = freeSpot({ x: 120, y: 110 }, { w: BLOCK_W, h: NODE_H }, taken);
    expect(overlap(spot, taken[0])).toBe(false);
    expect(Math.hypot(spot.x - 120, spot.y - 110)).toBeLessThanOrEqual(BLOCK_W + 24 + 40); // the nearest: just beside it
  });

  it("never lets a new Race block cover the server it was put in front of", () => {
    // the server was placed by hand at the trigger's column 1 spot; the race block has no spot of its own yet
    const flow = { ...addRaceBlock(newFlow({ key: "f", model: "m", primary: newStep({ key: "p", backend_id: 1 }) })), triggerPos: { x: 0, y: 0 } };
    const pinned = { [nodeId.step("f", "p")]: { x: 520, y: 0 } };
    const at = new Map(layoutFlows([flow], pinned).nodes.map((n) => [n.id, n.position]));
    expect(at.get(nodeId.step("f", "p"))).toEqual({ x: 520, y: 0 }); // the placed block stays put
    expect(overlap(at.get(nodeId.race("f"))!, at.get(nodeId.step("f", "p"))!)).toBe(false);
    expect(overlap(at.get(nodeId.race("f"))!, at.get(nodeId.trigger("f"))!)).toBe(false);
  });

  // slow: the canvas with several rules, block by block (see timeouts.ts)
  it("drops a clicked block on a free spot, wires nothing and moves nothing else", async () => {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ x: 0, y: 0, left: 0, top: 0, right: 1200, bottom: 800, width: 1200, height: 800, toJSON: () => ({}) } as DOMRect);
    const existing = newFlow({ key: "e", model: "assistant", primary: newStep({ key: "p", backend_id: 1 }) });
    let latest: Flow[] = [];
    render(<Stateful initial={[existing]} seen={(f) => (latest = f)} />);
    const before = positions();
    for (let i = 0; i < 3; i++) fireEvent.click(screen.getByRole("button", { name: "Add Route to Server" }));
    await waitFor(() => expect(latest).toHaveLength(4));
    const added = latest.filter((f) => f.key !== "e");
    expect(added.every((f) => f.standalone && f.kind === "direct" && !f.trigger)).toBe(true); // nothing wired, nothing raced
    const after = positions();
    for (const [id, at] of Object.entries(before)) if (id.startsWith("e:")) expect(after[id]).toEqual(at); // nothing else moved
    const boxes = Object.entries(after).filter(([id]) => !id.startsWith("band:")).map(([, p]) => p);
    for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) expect(overlap(boxes[i], boxes[j])).toBe(false);
  }, SLOW_TEST);
});

describe("explicit racing", () => {
  it("puts a Race block in front of a card's server on request, beside it, with a second server to pick", async () => {
    const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 1 }) });
    let latest: Flow[] = [];
    render(<Stateful initial={[host]} seen={(f) => (latest = f)} />);
    fireEvent.click(screen.getByTestId("card-convert").querySelector("button")!); // "Race with…"
    await waitFor(() => expect(latest[0].kind).toBe("race"));
    expect(latest[0].race.map((s) => s.backend_id)).toEqual([1, null]);
    expect(screen.getByTestId("canvas-notice")).toHaveTextContent("Race block added");
    const at = positions();
    expect(overlap(at[nodeId.race("h")], at[nodeId.step("h", "p")])).toBe(false);
    // and it is one step of the undo
    ctrlZ();
    await waitFor(() => expect(latest[0].kind).toBe("direct"));
    expect(latest[0].primary?.key).toBe("p");
  });
});

describe("undo (Ctrl+Z)", () => {
  it("takes back adding and removing blocks, one action at a time", async () => {
    const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 1 }) });
    let latest: Flow[] = [];
    render(<Stateful initial={[host]} seen={(f) => (latest = f)} />);
    const undo = screen.getByTestId("canvas-undo");
    expect(undo).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Add Route to Server" }));
    await waitFor(() => expect(latest).toHaveLength(2));
    await waitFor(() => expect(undo).toBeEnabled());
    // remove the trigger's card (the × of the server block)
    fireEvent.click(document.querySelector(`.react-flow__node[data-id="${nodeId.step("h", "p")}"] [aria-label="Remove block"]`)!);
    await waitFor(() => expect(latest.find((f) => f.key === "h")?.primary).toBeNull());
    ctrlZ();
    await waitFor(() => expect(latest.find((f) => f.key === "h")?.primary?.key).toBe("p"));
    ctrlZ();
    await waitFor(() => expect(latest).toHaveLength(1));
    await waitFor(() => expect(undo).toBeDisabled());
  });

  it("leaves Ctrl+Z in a text field to the field", async () => {
    const host = newFlow({ key: "h", model: "assistant", primary: newStep({ key: "p", backend_id: 1 }) });
    let latest: Flow[] = [];
    render(<Stateful initial={[host]} seen={(f) => (latest = f)} />);
    fireEvent.click(screen.getByRole("button", { name: "Add Route to Server" }));
    await waitFor(() => expect(latest).toHaveLength(2));
    const input = document.querySelector<HTMLInputElement>(`#trigger-h`)!;
    input.focus();
    await act(async () => {
      ctrlZ(input);
    });
    expect(latest).toHaveLength(2);
    expect(cardsOf(latest, latest[0])).toHaveLength(1);
  });
});
