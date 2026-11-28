import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TopologyGraph, userCardHeight, type TopologyGraphProps } from "@/components/TopologyGraph";
import type { ApiKey } from "@/lib/api";
import type { BackendLive, InFlightStream } from "@/lib/events";

const backend: BackendLive = { id: 1, name: "gpu-node-1", provider_type: "ollama", status: "ONLINE", latency_ms: 12, wol_enabled: false, mac_address: null };
const key = { id: 7, name: "Test2", user_id: 3, username: "alice", is_active: true } as ApiKey;
const request = (n: number, phase: InFlightStream["phase"]): InFlightStream => ({ requestId: `r${n}`, backendId: 1, backendIds: [1], model: "bonsai-2:27b", upstreamModel: "gemma4:e4b", phase, routingMode: "primary", apiKeyId: 7, apiKeyName: "Test2", userId: 3, username: "alice", startedAt: 1000, lastActivity: 1000 });

const base: TopologyGraphProps = {
  backends: [backend], modelsByBackend: { 1: ["a", "b", "c", "d", "e", "gemma4:e4b", "bonsai-2:27b"] }, totalModels: 7, edges: {}, inFlight: [], now: 5000, activeStreams: 0, rpm: 0,
  totalRequests: 10, totalTokens: 36, promptTokens: 14, completionTokens: 22, requestsByBackend: { 1: 10 }, mode: null, apiKeys: [key], keysSeen: {}, users: [{ id: 3, username: "alice" }], usersSeen: {},
  anonymousRequests: 0, showKeys: true, showUsers: true, userFilter: null,
};

describe("<TopologyGraph />", () => {
  it("renders the full chain with in-flight requests in every toggle combination", () => {
    for (const [showKeys, showUsers] of [[true, true], [false, true], [true, false], [false, false]]) {
      const { unmount } = render(<TopologyGraph {...base} showKeys={showKeys} showUsers={showUsers} inFlight={[request(1, "response"), request(2, "request"), request(3, "request")]} activeStreams={1} />);
      expect(screen.getByText("RMT Gateway")).toBeInTheDocument();
      expect(screen.getByText("Prompt tokens")).toBeInTheDocument();
      expect(screen.getByText("Completion tokens")).toBeInTheDocument();
      unmount();
    }
  });

  it("brands the gateway card with the RMT app icon and shows a server's avatar instead of its provider badge", () => {
    const pic = `/api/avatars/backend-${"c".repeat(32)}.png`;
    render(<TopologyGraph {...base} backends={[{ ...backend, avatar_url: pic }, { ...backend, id: 2, name: "plain" }]} />);
    expect(screen.getByTestId("gateway-logo").getAttribute("src")).toBe("/rmt-icon-192.png");
    expect(within(screen.getByTestId("backend-node-1")).getByAltText("gpu-node-1 avatar").getAttribute("src")).toBe(pic);
    expect(within(screen.getByTestId("backend-node-2")).queryByRole("img")).toBeNull(); // no avatar: the provider badge stays
  });

  it("draws server cards without action buttons, a sleeping Wake-on-LAN server included", () => {
    const sleeping: BackendLive = { ...backend, id: 2, name: "sleepy", status: "OFFLINE", latency_ms: null, wol_enabled: true, mac_address: "aa:bb:cc:dd:ee:ff" };
    render(<TopologyGraph {...base} backends={[backend, sleeping]} />);
    for (const id of [1, 2]) {
      const card = within(screen.getByTestId(`backend-node-${id}`));
      expect(card.queryAllByRole("button", { hidden: true })).toHaveLength(0);
      expect(card.queryByText(/^(Wake|Waking…|Configure)$/)).toBeNull();
    }
  });

  it("never shows a server's MAC address on its card, asleep or awake", () => {
    const mac = "aa:bb:cc:dd:ee:ff";
    const sleeping: BackendLive = { ...backend, id: 2, name: "sleepy", status: "OFFLINE", latency_ms: null, wol_enabled: true, mac_address: mac };
    const awake: BackendLive = { ...backend, id: 3, name: "awake", wol_enabled: true, mac_address: mac };
    render(<TopologyGraph {...base} backends={[sleeping, awake]} />);
    for (const id of [2, 3]) expect(screen.getByTestId(`backend-node-${id}`)).not.toHaveTextContent(new RegExp(mac, "i"));
  });

  it("shows a user's avatar on their card and falls back to the user badge without a usable one", () => {
    const pic = `/api/avatars/user-${"a".repeat(32)}.webp`;
    const keys = [key, { ...key, id: 8, name: "Dave's", user_id: 9, username: "dave" }, { ...key, id: 11, name: "Spare", user_id: null, username: null }] as ApiKey[];
    const users = [{ id: 3, username: "alice", avatar_url: pic }, { id: 4, username: "bob", avatar_url: null }, { id: 5, username: "carol", avatar_url: "https://cdn.example/carol.png" }];
    render(<TopologyGraph {...base} apiKeys={keys} users={users} />);
    const alice = screen.getByTestId("user-keys-node-alice");
    expect(within(alice).getByAltText("alice avatar").getAttribute("src")).toBe(pic);
    expect(alice.querySelector("svg.lucide-user-round")).toBeNull();
    // no avatar, a URL that is not a generated one (never used as src), a user known only from a key: the badge
    for (const name of ["bob", "carol", "dave"]) {
      const card = screen.getByTestId(`user-keys-node-${name}`);
      expect(within(card).queryByRole("img", { hidden: true })).toBeNull();
      expect(card.querySelector("svg.lucide-user-round")).not.toBeNull();
    }
    expect(screen.getByTestId("user-keys-node-unowned").querySelector("img")).toBeNull();
    // a picture that no longer loads falls back too
    fireEvent.error(within(alice).getByAltText("alice avatar"));
    expect(within(alice).queryByAltText("alice avatar")).toBeNull();
    expect(alice.querySelector("svg.lucide-user-round")).not.toBeNull();
  });

  it("names the model that is really answering on the server node and highlights its pill", () => {
    render(<TopologyGraph {...base} inFlight={[request(1, "response"), request(2, "request")]} activeStreams={1} />);
    const list = screen.getByTestId("backend-requests-1");
    expect(list).toHaveTextContent("⬅ bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1) · key Test2 · alice · 4.00s");
    expect(list).toHaveTextContent("⏳ bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)"); // waiting for its first token
    const node = screen.getByTestId("backend-node-1");
    const active = node.querySelectorAll("li[data-active]");
    expect([...active].map((li) => li.textContent)).toEqual(["gemma4:e4b"]); // moved to the front although it was 6th
  });

  it("bakes the API keys into the user's card: one client column, no separate key nodes", () => {
    const keys = [key, { ...key, id: 8, name: "Laptop" }, { ...key, id: 9, name: "CI" }, { ...key, id: 10, name: "Phone" }, { ...key, id: 11, name: "Spare", user_id: null, username: null }] as ApiKey[];
    render(<TopologyGraph {...base} apiKeys={keys} inFlight={[request(1, "response")]} activeStreams={1} />);
    expect(screen.queryByTestId("client-node-key")).toBeNull();
    expect(screen.queryByTestId("client-node-user")).toBeNull();
    const card = screen.getByTestId("user-keys-node-alice");
    expect(card).toHaveTextContent("User: alice");
    // the key carrying the request is highlighted and listed first; the rest collapse behind "+N more"
    const chips = card.querySelectorAll("li[data-in-use]");
    expect([...chips].map((li) => li.textContent)).toEqual(["Test2 (in use)"]);
    expect(card).toHaveTextContent("Laptop (active)");
    expect(card).toHaveTextContent("+1 more");
    fireEvent.click(within(card).getByText("+1 more"));
    expect(card).toHaveTextContent("Phone (active)");
    expect(within(card).getByText("show less")).toHaveAttribute("aria-expanded", "true");
    // keys without an owner get a card of their own instead of floating
    expect(screen.getByTestId("user-keys-node-unowned")).toHaveTextContent("Spare (active)");
  });

  it("lists every user with Show Users alone, hiding the key chips until keys are switched on", () => {
    render(<TopologyGraph {...base} showKeys={false} users={[{ id: 3, username: "alice" }, { id: 4, username: "nokeys" }]} />);
    expect(screen.getByTestId("user-keys-node-nokeys")).toBeInTheDocument();
    expect(screen.queryByTestId("user-keys-list")).toBeNull();
  });

  it("stacks cards by their own height so a long key list never overlaps the next card", () => {
    expect(userCardHeight(10, true, false)).toBeGreaterThan(userCardHeight(1, true, false));
    expect(userCardHeight(1, false, true)).toBeGreaterThan(userCardHeight(1, false, false));
  });

  it("shows the gateway host's CPU and memory on the gateway card with Show Hardware Metrics on", () => {
    const GIB = 1024 ** 3;
    const hardware = { cpuPercent: 23.4, cpuCount: 8, memoryPercent: 91.2, memoryUsedBytes: 14.6 * GIB, memoryTotalBytes: 16 * GIB };
    const { rerender } = render(<TopologyGraph {...base} showHardware hardware={hardware} />);
    expect(screen.getByTestId("gateway-cpu")).toHaveTextContent("23%");
    expect(screen.getByTestId("gateway-cpu")).toHaveTextContent("8 cores");
    const memory = screen.getByTestId("gateway-memory");
    expect(memory).toHaveTextContent("91%");
    expect(memory).toHaveTextContent("14.6 GB / 16.0 GB");
    expect(within(memory).getByRole("meter", { hidden: true })).toHaveAttribute("aria-valuenow", "91.2");
    expect(memory.querySelector(".text-red-600")).not.toBeNull(); // 90 % and above reads red
    rerender(<TopologyGraph {...base} showHardware hardware={null} />);
    expect(screen.getByTestId("gateway-cpu")).toHaveTextContent("—"); // nothing reported yet
    rerender(<TopologyGraph {...base} showHardware={false} hardware={hardware} />);
    expect(screen.queryByTestId("gateway-hardware")).toBeNull();
  });

  it("counts requests held for a free slot on the gateway card and on the server they wait for", () => {
    const held: InFlightStream = { ...request(4, "request"), backendId: null, backendIds: [], queuedAt: 1 };
    render(<TopologyGraph {...base} inFlight={[held, request(5, "response")]} activeStreams={1} />);
    expect(screen.getByTestId("gateway-held")).toHaveTextContent("1 waiting for a slot");
    expect(screen.getByTestId("backend-queued-1")).toHaveTextContent("1 queued");
  });
});

