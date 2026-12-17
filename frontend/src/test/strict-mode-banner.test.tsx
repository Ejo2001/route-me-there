import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { ToastProvider } from "@/components/ui/toast";
import { unroutedModels, type Backend, type Route } from "@/lib/api";
import RoutesPage, { STRICT_BANNER_KEY, STRICT_ROUTING_BANNER, STRICT_ROUTING_SUMMARY } from "@/pages/RoutesPage";
import { danglingAriaControls } from "@/test/aria";
import { SLOW_WAIT } from "@/test/timeouts";

const backend = (id: number, models: string[], over: Partial<Backend> = {}): Backend => ({
  id, name: `Server ${id}`, provider_type: "llamacpp", base_url: `http://s${id}:8080`, health_check_path: "/health", status: "ONLINE", last_latency_ms: 10,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: models, models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "", ...over,
});
const route = (id: number, name: string, over: Partial<Route> = {}): Route => ({
  id, public_model_name: name, routing_mode: "PRIMARY_FALLBACK", primary_backend_id: 1, primary_upstream_model: name, fallback_backend_id: null, fallback_upstream_model: null,
  offline_policy: "FALLBACK_MODEL", fallback_wake_primary: false, fallback_wake_if_sleeping: false, is_enabled: true, workspace: "Default", race_targets: [],
  race_strategy: "complete", timeout_seconds: null, primary_backend_name: "Server 1", fallback_backend_name: null, created_at: "", updated_at: "", ...over,
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("unroutedModels", () => {
  const servers = [backend(1, ["a", "b", "c"]), backend(2, ["c", "d"]), backend(3, ["z"], { is_enabled: false })];
  it("lists the models no enabled rule names, on servers that are routed", () => {
    expect(unroutedModels(servers, [route(1, "a"), route(2, "b", { is_enabled: false })])).toEqual(["b", "c", "d"]);
    expect(unroutedModels(servers, [])).toEqual(["a", "b", "c", "d"]);
  });
  it("is empty while an enabled * rule catches every model", () => {
    expect(unroutedModels(servers, [route(1, "*")])).toEqual([]);
    expect(unroutedModels(servers, [route(1, "*", { is_enabled: false })])).toEqual(["a", "b", "c", "d"]);
  });
});

describe("strict-mode banner", () => {
  // 1 enabled rule (a); b's rule is off, so b, c and d are unreachable
  let servers: Backend[];
  let role: "admin" | "user";
  beforeEach(() => {
    window.localStorage.setItem("rmt-routes-view", "cards");
    servers = [backend(1, ["a", "b", "c"]), backend(2, ["c", "d"])];
    role = "admin";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/auth/setup-status") return json({ needs_setup: false });
        if (url === "/api/auth/me") return json({ id: 1, username: "admin", role, is_active: true, can_manage_routes: true, allowed_backends: ["*"], allowed_models: ["*"] });
        if (url === "/api/admin/routes") return json([route(1, "a"), route(2, "b", { is_enabled: false })]);
        if (url === "/api/admin/backends") return json(servers);
        if (url === "/api/admin/gateway") return json({ name: "RMT Gateway", api_paths: ["/v1"], smart_auto_routing_enabled: false, require_api_keys: true, admin_port: 8443, api_port: 8000 });
        return json({ detail: "not found" }, 404);
      }),
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
  const renderPage = () =>
    render(
      <MemoryRouter>
        <AuthProvider>
          <ToastProvider>
            <RoutesPage />
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>,
    );
  const stored = () => JSON.parse(window.localStorage.getItem(STRICT_BANNER_KEY) ?? "null") as unknown;

  it("is one line with the counts, the details behind an expander, and folds into a badge on Keep strict mode", async () => {
    renderPage();
    const banner = await screen.findByTestId("strict-routing-banner", undefined, SLOW_WAIT); // the page's first render in this file
    expect(banner).toHaveTextContent(STRICT_ROUTING_SUMMARY);
    expect(within(banner).getByTestId("strict-routing-counts")).toHaveTextContent("1 enabled rule · 3 models unreachable");
    expect(banner).not.toHaveTextContent(STRICT_ROUTING_BANNER);
    const details = within(banner).getByRole("button", { name: /Details/ });
    expect(details).toHaveAttribute("aria-expanded", "false");
    expect(danglingAriaControls()).toEqual([]); // the details are not there while folded
    fireEvent.click(details);
    expect(details).toHaveAttribute("aria-expanded", "true");
    expect(details).toHaveAttribute("aria-controls", "strict-routing-details");
    expect(danglingAriaControls()).toEqual([]);
    expect(within(banner).getByTestId("strict-routing-details")).toHaveTextContent(STRICT_ROUTING_BANNER);
    expect(within(banner).getByTestId("strict-routing-details")).toHaveTextContent("Unreachable: b, c, d");
    expect(within(banner).getByRole("button", { name: /Restore Default Auto-Routing Rule/ })).toBeInTheDocument();

    fireEvent.click(within(banner).getByRole("button", { name: "Keep strict mode" }));
    expect(screen.queryByTestId("strict-routing-banner")).toBeNull();
    const badge = screen.getByTestId("strict-mode-badge");
    expect(badge).toHaveTextContent("Strict mode · 3 models unreachable");
    expect(badge.closest("div")).toContainElement(screen.getByRole("heading", { name: "Model Routes" }));
    expect(stored()).toEqual({ collapsed: true, unreachable: 3 });
  });

  it("stays folded on the next visit; the badge opens it again", async () => {
    window.localStorage.setItem(STRICT_BANNER_KEY, JSON.stringify({ collapsed: true, unreachable: 3 }));
    renderPage();
    const badge = await screen.findByTestId("strict-mode-badge", undefined, SLOW_WAIT);
    expect(screen.queryByTestId("strict-routing-banner")).toBeNull();
    fireEvent.click(badge);
    expect(screen.getByTestId("strict-routing-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("strict-mode-badge")).toBeNull();
    expect(stored()).toBeNull();
  });

  it("opens again, once, when more models became unreachable than when it was folded", async () => {
    window.localStorage.setItem(STRICT_BANNER_KEY, JSON.stringify({ collapsed: true, unreachable: 2 }));
    const first = renderPage();
    const banner = await screen.findByTestId("strict-routing-banner", undefined, SLOW_WAIT);
    expect(stored()).toBeNull();
    fireEvent.click(within(banner).getByRole("button", { name: "Keep strict mode" }));
    expect(stored()).toEqual({ collapsed: true, unreachable: 3 });
    first.unmount();
    renderPage(); // same count: stays folded
    expect(await screen.findByTestId("strict-mode-badge", undefined, SLOW_WAIT)).toHaveTextContent("3 models unreachable");
    expect(screen.queryByTestId("strict-routing-banner")).toBeNull();
  });

  it("follows a falling count while folded, so a later rise opens it", async () => {
    window.localStorage.setItem(STRICT_BANNER_KEY, JSON.stringify({ collapsed: true, unreachable: 5 }));
    const first = renderPage();
    expect(await screen.findByTestId("strict-mode-badge", undefined, SLOW_WAIT)).toHaveTextContent("3 models unreachable");
    expect(stored()).toEqual({ collapsed: true, unreachable: 3 });
    first.unmount();
    servers = [...servers, backend(3, ["e"])]; // a new server: one more model without a rule
    renderPage();
    expect(await screen.findByTestId("strict-routing-banner", undefined, SLOW_WAIT)).toHaveTextContent("4 models unreachable");
  });

  it("works without the browser's storage, folding for this visit only", async () => {
    // only the banner's key is blocked: the rest (the cards view) still loads, so the canvas is never drawn here
    const { getItem, setItem } = Storage.prototype;
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, key: string) {
      if (key === STRICT_BANNER_KEY) throw new Error("blocked");
      return getItem.call(this, key);
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === STRICT_BANNER_KEY) throw new Error("blocked");
      setItem.call(this, key, value);
    });
    renderPage();
    const banner = await screen.findByTestId("strict-routing-banner", undefined, SLOW_WAIT);
    fireEvent.click(within(banner).getByRole("button", { name: "Keep strict mode" }));
    expect(screen.getByTestId("strict-mode-badge")).toHaveTextContent("Strict mode · 3 models unreachable");
  });

  it("a standard account can fold it but not restore the rule", async () => {
    role = "user";
    renderPage();
    const banner = await screen.findByTestId("strict-routing-banner");
    expect(banner).toHaveTextContent("Ask an admin to restore it.");
    expect(within(banner).queryByRole("button", { name: /Restore Default/ })).toBeNull();
    fireEvent.click(within(banner).getByRole("button", { name: "Collapse" }));
    expect(screen.getByTestId("strict-mode-badge")).toBeInTheDocument();
  });
});
