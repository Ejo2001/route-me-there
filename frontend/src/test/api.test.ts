import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, endpointUrls, expiryFromPreset, request, setUnauthorizedHandler, type GatewaySettings } from "@/lib/api";

function mockFetch(status: number, body: unknown) {
  const text = body === undefined ? null : typeof body === "string" ? body : JSON.stringify(body);
  const fn = vi.fn(async () => new Response(text, { status, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
  setUnauthorizedHandler(null);
});

describe("api client", () => {
  it("sends JSON with credentials and parses responses", async () => {
    const fetchMock = mockFetch(200, { id: 1, username: "admin" });
    const user = await api.auth.login("admin", "pw");
    expect(user.username).toBe("admin");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/auth/login");
    expect(init.credentials).toBe("include");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ username: "admin", password: "pw" });
  });

  it("invokes the unauthorized handler on 401 (except for login)", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    mockFetch(401, { detail: "Not authenticated" });
    await expect(api.auth.me()).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledTimes(1);
    await expect(api.auth.login("a", "b")).rejects.toMatchObject({ status: 401, message: "Not authenticated" });
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("flattens FastAPI validation errors into a readable message", async () => {
    mockFetch(422, { detail: [{ loc: ["body", "race_targets"], msg: "Value error, RACE_FASTEST routes require at least 2 race_targets" }] });
    await expect(api.routes.list()).rejects.toMatchObject({ status: 422, message: "race_targets: RACE_FASTEST routes require at least 2 race_targets" });
  });

  it("handles 204 and OpenAI-style error payloads", async () => {
    mockFetch(204, undefined);
    await expect(api.backends.remove(1)).resolves.toBeUndefined();
    mockFetch(404, { error: { message: "The model 'x' does not exist", type: "invalid_request_error" } });
    await expect(request("/v1/models/x")).rejects.toMatchObject({ message: "The model 'x' does not exist" });
  });
});


describe("endpointUrls", () => {
  const settings: GatewaySettings = {
    name: "RMT", endpoint_slug: "lab", api_paths: ["/v1", "/api/lab/v1"], public_base_url: null, allow_v1_on_admin_port: true, require_api_keys: true, emulate_requested_model: true, log_chat_content: false,
    smart_auto_routing_enabled: true, kiosk_enabled: false, kiosk_show_users: true, kiosk_shown_users: [], kiosk_show_keys: false, kiosk_hidden_keys: [], kiosk_show_models: true, kiosk_show_tags: false, kiosk_show_hardware: false, kiosk_auto_fit: true, topology_max_lanes: 5, kiosk_passcode_set: false, kiosk_passcode_set_at: null,
    admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null,
  };
  const loc = { protocol: "https:", hostname: "192.168.1.10", origin: "https://192.168.1.10:8443" };

  it("derives the inference URL from the browser host, never from 127.0.0.1", () => {
    const urls = endpointUrls(settings, loc);
    expect(urls.apiUrl).toBe("http://192.168.1.10:8000/v1");
    expect(urls.adminUrl).toBe("https://192.168.1.10:8443/v1");
    expect(urls.aliasUrl).toBe("http://192.168.1.10:8000/api/lab/v1");
    expect(urls.primaryUrl).toBe(urls.apiUrl);
    expect(urls.primaryTls).toBe(false);
  });

  it("honours the public base URL override, TLS on the API port, IPv6 hosts and a disabled admin /v1", () => {
    expect(endpointUrls({ ...settings, public_base_url: "https://ai.example.com" }, loc).apiUrl).toBe("https://ai.example.com/v1");
    expect(endpointUrls({ ...settings, api_tls: true }, loc).apiUrl).toBe("https://192.168.1.10:8000/v1");
    expect(endpointUrls(settings, { ...loc, hostname: "fd00::10" }).apiUrl).toBe("http://[fd00::10]:8000/v1");
    const noAdmin = endpointUrls({ ...settings, allow_v1_on_admin_port: false }, loc);
    expect(noAdmin.adminUrl).toBeNull();
    expect(noAdmin.primaryUrl).toBe("http://192.168.1.10:8000/v1");
    const single = endpointUrls({ ...settings, api_enabled: false, api_port: null }, loc);
    expect(single.apiUrl).toBeNull();
    expect(single.primaryUrl).toBe("https://192.168.1.10:8443/v1");
    // without a dedicated inference port the admin port always serves /v1, whatever the switch says
    expect(endpointUrls({ ...settings, api_enabled: false, api_port: null, allow_v1_on_admin_port: false }, loc).adminUrl).toBe("https://192.168.1.10:8443/v1");
    expect(endpointUrls(null, loc).primaryUrl).toBe("https://192.168.1.10:8443/v1");
  });

  // Browsers give `location.hostname` an IPv6 literal in brackets ("[fd00::10]"); a caller may pass it bare.
  it.each([
    { host: "192.168.1.10", url: "192.168.1.10" },
    { host: "[fd00::10]", url: "[fd00::10]" },
    { host: "fd00::10", url: "[fd00::10]" },
    { host: "[::1]", url: "[::1]" },
    { host: "[::ffff:c0a8:10a]", url: "[::ffff:c0a8:10a]" },
    { host: "rmt.local", url: "rmt.local" },
  ])("brackets the host $host exactly once next to every port", ({ host, url }) => {
    const at = { protocol: "https:", hostname: host, origin: `https://${url}:8443` };
    for (const [port, tls] of [[8000, false], [443, true], [65535, false]] as const) {
      const urls = endpointUrls({ ...settings, api_port: port, api_tls: tls }, at);
      expect(urls.apiUrl).toBe(`${tls ? "https" : "http"}://${url}:${port}/v1`);
      expect(urls.aliasUrl).toBe(`${tls ? "https" : "http"}://${url}:${port}/api/lab/v1`);
      expect(urls.primaryUrl).toBe(urls.apiUrl);
      expect(urls.adminUrl).toBe(`https://${url}:8443/v1`);
    }
    expect(endpointUrls({ ...settings, public_base_url: "http://[fd00::20]:9000/" }, at).apiUrl).toBe("http://[fd00::20]:9000/v1");
  });

  it("computes expiry presets", () => {
    const now = new Date("2026-01-01T00:00:00Z");
    expect(expiryFromPreset(null, now)).toBeNull();
    expect(expiryFromPreset(24, now)).toBe("2026-01-02T00:00:00.000Z");
    expect(expiryFromPreset(24 * 30, now)).toBe("2026-01-31T00:00:00.000Z");
  });
});
