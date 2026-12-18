import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fitNavMode, Navbar } from "@/components/Navbar";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { User } from "@/lib/api";
import { APP_VERSION } from "@/lib/version";
import { danglingAriaControls } from "@/test/aria";

const auth = vi.hoisted(() => ({ user: null as Partial<User> | null }));
vi.mock("@/auth", () => ({ useAuth: () => ({ user: auth.user, logout: async () => undefined }) }));

const renderNavbar = () =>
  render(
    <MemoryRouter>
      <TooltipProvider>
        <Navbar connected />
      </TooltipProvider>
    </MemoryRouter>,
  );

describe("Navbar avatar", () => {
  it("shows the signed-in account's avatar next to its name", () => {
    const pic = `/api/avatars/user-${"d".repeat(32)}.jpg`;
    auth.user = { id: 2, username: "bob", role: "user", avatar_url: pic };
    renderNavbar();
    expect(screen.getByAltText("bob avatar").getAttribute("src")).toBe(pic);
    expect(screen.queryByTestId("navbar-avatar-fallback")).toBeNull();
  });

  it("falls back to a person icon without one", () => {
    auth.user = { id: 2, username: "bob", role: "user", avatar_url: null };
    renderNavbar();
    expect(screen.queryByAltText("bob avatar")).toBeNull();
    expect(screen.getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
  });
});

describe("Navbar version", () => {
  it("shows the web UI's version next to the logo", () => {
    auth.user = { id: 1, username: "admin", role: "admin", avatar_url: null };
    renderNavbar();
    expect(screen.getByTestId("app-version")).toHaveTextContent(`v${APP_VERSION}`);
  });
});

describe("Navbar fits its links to the width it has", () => {
  // jsdom has no layout: the slot's width and each hidden variant's natural width are stubbed, and the
  // ResizeObserver callbacks are run by hand, as a window resize or a zoom change would.
  const widths: Record<string, number> = {};
  let observers: Array<() => void> = [];
  beforeEach(() => {
    Object.assign(widths, { slot: 1000, full: 780, short: 600, icons: 240 });
    observers = [];
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const key = this.dataset.navMeasure ?? (this.dataset.testid === "nav-slot" ? "slot" : "");
      const width = widths[key] ?? 0;
      return { width, height: 0, x: 0, y: 0, top: 0, left: 0, right: width, bottom: 0, toJSON: () => ({}) } as DOMRect;
    });
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: ResizeObserverCallback) {
          observers.push(() => callback([], this as unknown as ResizeObserver));
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  const resize = (slot: number) => {
    widths.slot = slot;
    act(() => observers.forEach((run) => run()));
  };
  const modeOf = () => screen.getByTestId("nav-slot").dataset.mode;
  const alwaysThere = () => {
    expect(screen.getByRole("img", { name: "Route Me There" })).toBeInTheDocument();
    expect(screen.getByTestId("live-indicator")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Switch to (light|dark) mode/ })).toBeInTheDocument();
    expect(screen.getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Log out" })).toBeInTheDocument();
  };

  it("picks the widest variant that fits, else the menu", () => {
    const needs = { full: 780, short: 600, icons: 240 };
    expect(fitNavMode(1000, needs)).toBe("full");
    expect(fitNavMode(780, needs)).toBe("full");
    expect(fitNavMode(779, needs)).toBe("short");
    expect(fitNavMode(600, needs)).toBe("short");
    expect(fitNavMode(400, needs)).toBe("icons");
    expect(fitNavMode(239, needs)).toBe("menu");
    expect(fitNavMode(0, { full: 0, short: 0, icons: 0 })).toBe("full"); // nothing measured (jsdom): today's bar
  });

  it("full labels, then short labels, then icons with tooltips: never wrapped, the rest of the header always there", async () => {
    auth.user = { id: 1, username: "admin", role: "admin", avatar_url: null };
    renderNavbar();
    expect(modeOf()).toBe("full");
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    expect(within(nav).getAllByRole("link")).toHaveLength(6);
    for (const link of within(nav).getAllByRole("link")) expect(link.className).toContain("whitespace-nowrap");
    expect(screen.getByRole("link", { name: "API Keys & Logs" })).toHaveTextContent("API Keys & Logs");
    // the hidden variants carry their labels as CSS content: no link text is in the page twice
    expect(screen.getAllByText("Topology")).toHaveLength(1);
    alwaysThere();

    resize(700);
    expect(modeOf()).toBe("short");
    const keys = screen.getByRole("link", { name: "API Keys & Logs" });
    expect(keys).toHaveTextContent(/^Keys & Logs$/);
    expect(screen.getByRole("link", { name: "Model Routes" })).toHaveTextContent(/^Routes$/);
    expect(screen.getByRole("link", { name: "Users & Access" })).toHaveTextContent(/^Users$/);
    expect(screen.getByRole("link", { name: "Backends" })).toHaveTextContent(/^Backends$/);
    alwaysThere();

    resize(300);
    expect(modeOf()).toBe("icons");
    for (const link of within(nav).getAllByRole("link")) expect(link).toHaveTextContent(/^$/);
    const routes = screen.getByRole("link", { name: "Model Routes" });
    act(() => routes.focus());
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Model Routes");
    alwaysThere();
  });

  it("the narrowest width gets a menu button whose panel lists every link, closing on a link, Escape and outside", () => {
    auth.user = { id: 1, username: "admin", role: "admin", avatar_url: null };
    widths.slot = 100;
    renderNavbar();
    expect(modeOf()).toBe("menu");
    expect(screen.queryByRole("link", { name: "Backends" })).toBeNull();
    alwaysThere();
    const button = screen.getByRole("button", { name: "Navigation menu" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).not.toHaveAttribute("aria-controls"); // its panel is not there while it is closed
    expect(danglingAriaControls()).toEqual([]);

    fireEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(button).toHaveAttribute("aria-controls", "nav-menu");
    expect(danglingAriaControls()).toEqual([]);
    const menu = screen.getByTestId("nav-menu");
    expect(within(menu).getAllByRole("link").map((l) => l.textContent)).toEqual(["Topology", "Backends", "Model Routes", "API Keys & Logs", "Users & Access", "Settings"]);
    fireEvent.click(within(menu).getByRole("link", { name: "Backends" }));
    expect(screen.queryByTestId("nav-menu")).toBeNull();

    fireEvent.click(button);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("nav-menu")).toBeNull();
    expect(button).toHaveFocus();

    fireEvent.click(button);
    fireEvent.pointerDown(screen.getByTestId("live-indicator"));
    expect(screen.queryByTestId("nav-menu")).toBeNull();

    fireEvent.click(button);
    resize(1000); // wide again: the bar comes back and the panel goes
    expect(modeOf()).toBe("full");
    expect(screen.queryByTestId("nav-menu")).toBeNull();
    expect(screen.getByRole("link", { name: "Backends" })).toBeInTheDocument();
  });

  it("a standard account gets its four links", () => {
    auth.user = { id: 2, username: "bob", role: "user", avatar_url: null };
    renderNavbar();
    expect(within(screen.getByRole("navigation", { name: "Main navigation" })).getAllByRole("link").map((l) => l.textContent)).toEqual(["Topology", "Backends", "Model Routes", "API Keys & Logs"]);
  });
});
