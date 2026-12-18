import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { anonymousCardHeight, CARD_GAP, INGRESS_CARD_HEIGHT, stackColumn, titleLines, TopologyGraph, userCardHeight, type TopologyGraphProps } from "@/components/TopologyGraph";
import type { ApiKey } from "@/lib/api";
import type { BackendLive } from "@/lib/events";

const server = (id: number): BackendLive => ({ id, name: `S${id}`, provider_type: "ollama" as const, status: "ONLINE", latency_ms: 1, wol_enabled: false, mac_address: null });
/** A fresh install: no users or keys shown, so the column is Incoming Requests above Anonymous clients. */
const fresh: TopologyGraphProps = {
  backends: [server(1)], modelsByBackend: {}, totalModels: 0, edges: {}, inFlight: [], now: 5000, activeStreams: 0,
  rpm: 0, totalRequests: 0, totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {},
  anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null,
};

/** Rendered node positions (React Flow's transform on each node), by node id, in column order. */
function positions(props: TopologyGraphProps): Array<{ id: string; y: number }> {
  const { container, unmount } = render(<TopologyGraph {...props} />);
  const out: Array<{ id: string; y: number }> = [];
  for (const node of container.querySelectorAll<HTMLElement>(".react-flow__node")) {
    const [, , y] = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/.exec(node.style.transform) ?? [];
    out.push({ id: node.getAttribute("data-id") ?? "", y: Number(y) });
  }
  unmount();
  return out;
}

describe("client column: cards never overlap", () => {
  it("stacks every card at least as tall as measured, CARD_GAP apart", () => {
    const cards = [{ id: "ingress", height: INGRESS_CARD_HEIGHT }, { id: "user-1", height: 116 }, { id: "anonymous", height: anonymousCardHeight(false) }];
    // the user's long name wrapped and its key list was expanded: React Flow reports a taller card than guessed
    const stack = stackColumn(cards, new Map([["user-1", 410], ["anonymous", 90]]));
    expect(stack.heights.get("user-1")).toBe(410);
    expect(stack.heights.get("anonymous")).toBe(anonymousCardHeight(false)); // never shorter than its estimate
    const ordered = cards.map((c) => ({ top: stack.tops.get(c.id)!, height: stack.heights.get(c.id)! }));
    for (let i = 1; i < ordered.length; i++) expect(ordered[i].top - (ordered[i - 1].top + ordered[i - 1].height)).toBe(CARD_GAP);
    expect(stack.total).toBe(ordered.at(-1)!.top + ordered.at(-1)!.height);
  });

  it("fresh install: Incoming Requests and Anonymous clients are sized for two-line titles and kept CARD_GAP apart", () => {
    // both titles wrap at 30px in a 400px card: the estimates hold two title lines
    expect(titleLines("Incoming Requests")).toBe(2);
    expect(titleLines("Anonymous clients")).toBe(2);
    expect(anonymousCardHeight(false)).toBeGreaterThanOrEqual(142);
    expect(INGRESS_CARD_HEIGHT).toBeGreaterThanOrEqual(341);
    const at = Object.fromEntries(positions(fresh).map((n) => [n.id, n.y]));
    expect(at.anonymous - (at.ingress + INGRESS_CARD_HEIGHT)).toBeGreaterThanOrEqual(CARD_GAP);
  });

  for (const kiosk of [false, true]) {
    it(`${kiosk ? "kiosk" : "dashboard"}: 30 users with many keys each never overlap`, () => {
      const users = Array.from({ length: 30 }, (_, i) => ({ id: i + 1, username: i % 3 ? `user-${i + 1}` : `a-rather-long-user-name-${i + 1}` }));
      const keys = users.flatMap((u) => Array.from({ length: 6 }, (_, k) => ({ id: u.id * 10 + k, name: `key-${u.id}-${k}`, user_id: u.id, username: u.username, is_active: true }) as ApiKey));
      const props = { ...fresh, kiosk, users, apiKeys: keys, showKeys: true, showUsers: true, backends: [server(1), server(2)] };
      const column = positions(props).filter((n) => n.id.startsWith("user-") || n.id === "anonymous");
      expect(column).toHaveLength(31);
      const heightOf = (id: string) => (id === "anonymous" ? anonymousCardHeight(false) : userCardHeight(6, true, false, titleLines(`User: ${users.find((u) => `user-${u.id}` === id)!.username}`)));
      for (let i = 1; i < column.length; i++) expect(column[i].y - (column[i - 1].y + heightOf(column[i - 1].id))).toBeGreaterThanOrEqual(CARD_GAP);
    });
  }
});

describe("client names stay readable", () => {
  it("wraps a name onto two lines instead of cutting it, with the full name as a tooltip", () => {
    const long = "a-very-long-user-name-that-will-not-fit-on-two-lines-of-the-card";
    render(<TopologyGraph {...fresh} showUsers users={[{ id: 3, username: long }]} />);
    const anonymous = within(screen.getByTestId("client-node-anonymous")).getByTestId("client-title");
    expect(anonymous).toHaveTextContent("Anonymous clients");
    expect(anonymous).toHaveAttribute("title", "Anonymous clients");
    expect(anonymous.className).toContain("line-clamp-2");
    expect(anonymous.className).not.toMatch(/\btruncate\b/);
    const user = within(screen.getByTestId(`user-keys-node-${long}`)).getByTestId("client-title");
    expect(user).toHaveAttribute("title", `User: ${long}`);
    expect(user.className).toContain("line-clamp-2");
    expect(user.className).not.toMatch(/\btruncate\b/);
  });

  it("gives the Incoming Requests title room to wrap, with a tooltip", () => {
    render(<TopologyGraph {...fresh} />);
    const title = screen.getByTitle("Incoming Requests");
    expect(title.className).toContain("line-clamp-2");
    expect(title.parentElement?.className).toContain("min-w-0");
  });
});
