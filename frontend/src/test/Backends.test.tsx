import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { ToastProvider } from "@/components/ui/toast";
import BackendsPage from "@/pages/Backends";
import { SLOW_WAIT } from "@/test/timeouts";

const admin = { id: 1, username: "admin", role: "admin", is_active: true, can_create_keys: true, can_manage_routes: true, can_manage_backends: true, allowed_backends: ["*"], allowed_models: ["*"], created_at: "2026-01-01T00:00:00Z", updated_at: null, last_login_at: null };
const backend = { id: 5, name: "gpu-box", provider_type: "llamacpp", base_url: "http://gpu:8080", health_check_path: "/health", status: "ONLINE", last_latency_ms: 10, last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null, wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: [], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "" };

afterEach(() => vi.unstubAllGlobals());

describe("<BackendsPage />", () => {
  it("offers Wake only on servers with Wake-on-LAN switched on", async () => {
    const backends = [
      backend,
      { ...backend, id: 6, name: "stale-mac", mac_address: "AA:BB:CC:DD:EE:FF" }, // WoL off, a MAC left over from before
      { ...backend, id: 7, name: "sleeper", status: "OFFLINE", wol_enabled: true, mac_address: "AA:BB:CC:DD:EE:01" },
      // stored by an older RMT: the capability matrix no longer offers llama.cpp speech to text, so the card warns
      { ...backend, id: 8, name: "old-image", capabilities: ["chat", "image"] },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
        if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
        if (url === "/api/auth/me") return json(admin);
        if (url === "/api/admin/backends") return json(backends);
        if (url === "/api/admin/routes") return json([]);
        return json({ detail: "not found" }, 404);
      }),
    );
    render(
      <MemoryRouter>
        <AuthProvider>
          <ToastProvider>
            <BackendsPage />
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>,
    );
    const sleeper = within(await screen.findByTestId("backend-card-7", undefined, SLOW_WAIT)); // the page's first render in this file
    expect(sleeper.getByRole("button", { name: /Wake/ })).toBeEnabled();
    for (const id of [5, 6]) {
      const card = within(screen.getByTestId(`backend-card-${id}`));
      expect(card.queryByRole("button", { name: /Wake/ })).toBeNull();
      expect(card.getByRole("button", { name: /Test/ })).toBeInTheDocument();
      expect(card.getByRole("button", { name: /Discover/ })).toBeInTheDocument();
    }
    const outdated = within(screen.getByTestId("backend-card-8")).getByTestId("capability-outdated-8-image");
    expect(outdated).toHaveTextContent("no longer offered");
    expect(outdated).toHaveAttribute("title", expect.stringContaining("llama.cpp's server has no image endpoint"));
    expect(screen.queryByTestId("capability-outdated-5-chat")).toBeNull();
  });
});
