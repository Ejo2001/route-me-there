import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { adminKeyLock, type ApiKey, type Backend, type Route } from "@/lib/api";
import { ClientIps, KeyModal } from "@/pages/SecurityAndLogs";
import { SLOW_TEST } from "@/test/timeouts";

const backend = { id: 5, name: "gpu-box", provider_type: "llamacpp", base_url: "http://gpu:8080", health_check_path: "/health", status: "ONLINE", last_latency_ms: 10, last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null, wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "" } as Backend;

afterEach(() => vi.unstubAllGlobals());

describe("<KeyModal />", () => {
  // slow: the whole key dialog, every section of it (see timeouts.ts)
  it("creates a key with Enabled toggle, custom ACL, limits and a quick expiry preset", async () => {
    const posted: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        posted.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ id: 1, raw_key: "rmt-sk-abc" }), { status: 201, headers: { "Content-Type": "application/json" } });
      }),
    );
    const onSaved = vi.fn();
    const before = Date.now();
    render(<KeyModal open onOpenChange={() => {}} existing={null} backends={[backend]} models={["llama3:8b", "qwen2:7b"]} users={[]} admin onSaved={onSaved} />);
    // the reason the button is disabled is always visible
    expect(screen.getByRole("button", { name: "Create key" })).toBeDisabled();
    expect(screen.getByTestId("submit-blockers")).toHaveTextContent("Enter a name for the key");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Test" } });
    expect(screen.queryByTestId("submit-blockers")).toBeNull();
    expect(screen.getByRole("switch", { name: "Enabled" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("key-scope")).toHaveTextContent("Full access");
    // discovered models are listed as clickable chips: nothing to type
    const models = screen.getByTestId("key-acl-models");
    expect(within(models).getByRole("checkbox", { name: "All models" })).toHaveAttribute("aria-checked", "true");
    expect(within(models).getByRole("checkbox", { name: "llama3:8b" })).toBeInTheDocument();
    fireEvent.click(within(models).getByRole("checkbox", { name: "qwen2:7b" }));
    expect(within(models).getByRole("checkbox", { name: "qwen2:7b" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("key-scope")).toHaveTextContent("Custom ACL");
    // unticking the last chip leaves nothing selected, which is explained instead of silently blocked
    fireEvent.click(within(models).getByRole("checkbox", { name: "qwen2:7b" }));
    expect(screen.getByTestId("submit-blockers")).toHaveTextContent("No model selected");
    expect(screen.getByRole("button", { name: "Create key" })).toBeDisabled();
    fireEvent.click(within(models).getByRole("checkbox", { name: "qwen2:7b" }));
    const servers = screen.getByTestId("key-acl-backends");
    fireEvent.click(within(servers).getByRole("checkbox", { name: "gpu-box" }));
    // qwen2:7b is not served by gpu-box: restricting the servers removes it from the list and from the selection
    expect(within(models).queryByRole("checkbox", { name: "qwen2:7b" })).toBeNull();
    expect(screen.getByTestId("submit-blockers")).toHaveTextContent("No model selected");
    fireEvent.click(within(models).getByRole("checkbox", { name: "llama3:8b" }));
    fireEvent.change(screen.getByLabelText("Max total uses"), { target: { value: "100" } });
    fireEvent.change(screen.getByLabelText("Requests / min"), { target: { value: "60" } });
    fireEvent.change(screen.getByLabelText("Requests / day"), { target: { value: "500" } });
    fireEvent.change(screen.getByLabelText("Tokens / day"), { target: { value: "20000" } });
    fireEvent.change(screen.getByLabelText("Tokens / month"), { target: { value: "400000" } });
    fireEvent.click(screen.getByRole("button", { name: "7d" }));
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ raw_key: "rmt-sk-abc" })));
    const body = posted[0] as Record<string, unknown>;
    expect(body).toMatchObject({ name: "Test", is_active: true, allowed_models: ["llama3:8b"], allowed_backends: ["5"], max_uses: 100, rate_limit_rpm: 60, rate_limit_rpd: 500, token_limit_day: 20000, token_limit_month: 400000, user_id: null });
    const expires = new Date(String(body.expires_at)).getTime();
    expect(expires - before).toBeGreaterThan(6.9 * 24 * 3600_000);
    expect(expires - before).toBeLessThan(7.1 * 24 * 3600_000);
  }, SLOW_TEST);

  it("switches an existing key back to Full Access and clears expiry with the Never preset", async () => {
    const patched: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        expect(String(input)).toBe("/api/admin/keys/9");
        expect(init?.method).toBe("PATCH");
        patched.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ id: 9 }), { status: 200, headers: { "Content-Type": "application/json" } });
      }),
    );
    const existing = { id: 9, name: "old", key_prefix: "abcdefgh", display_key: "rmt-sk-abcdefgh…", user_id: null, username: null, is_active: false, allowed_models: ["llama3:8b"], allowed_backends: ["*"], full_access: false, max_uses: null, uses_count: 4, rate_limit_rpm: null, rate_limit_rpd: null, token_limit_day: null, token_limit_month: null, expires_at: "2030-01-01T00:00:00Z", expired: false, tokens_last_day: 0, tokens_last_month: 0, prompt_tokens_total: 0, completion_tokens_total: 0, tokens_total: 0, requests_total: 0, last_ip: null, recent_ips: [], created_at: "", last_used_at: null };
    const onSaved = vi.fn();
    render(<KeyModal open onOpenChange={() => {}} existing={existing} backends={[backend]} models={["llama3:8b"]} users={[]} admin={false} onSaved={onSaved} />);
    expect(screen.getByTestId("key-scope")).toHaveTextContent("Custom ACL");
    fireEvent.click(within(screen.getByTestId("key-acl-models")).getByRole("checkbox", { name: "All models" }));
    expect(screen.getByTestId("key-scope")).toHaveTextContent("Full access");
    expect(screen.getByTestId("expiry-summary")).toHaveTextContent(/^Expires /);
    fireEvent.click(screen.getByRole("switch", { name: "Enabled" }));
    fireEvent.click(screen.getByRole("button", { name: "Never" }));
    expect(screen.getByTestId("expiry-summary")).toHaveTextContent("Never expires");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(null));
    expect(patched[0]).toMatchObject({ name: "old", is_active: true, allowed_models: ["*"], allowed_backends: ["*"], expires_at: null });
    expect(patched[0]).not.toHaveProperty("user_id");
  });

  it("shows the latest client IP with a +N badge that reveals every address that used the key", () => {
    const now = new Date().toISOString();
    render(<ClientIps apiKey={{ name: "Test2", last_ip: "192.168.1.77", recent_ips: [{ ip: "192.168.1.77", last_seen: now }, { ip: "10.0.0.5", last_seen: now }, { ip: "172.16.0.9", last_seen: null }] }} />);
    const cell = screen.getByTestId("client-ips");
    expect(cell).toHaveTextContent("192.168.1.77");
    expect(cell).not.toHaveTextContent("10.0.0.5");
    const badge = screen.getByRole("button", { name: "Show all IPs that used Test2" });
    expect(badge).toHaveTextContent("+2 IPs");
    fireEvent.click(badge);
    expect(cell).toHaveTextContent("10.0.0.5");
    expect(cell).toHaveTextContent("172.16.0.9");
  });

  it("shows a dash for a key that was never used and no badge for a single address", () => {
    const { unmount } = render(<ClientIps apiKey={{ name: "fresh", last_ip: null, recent_ips: [] }} />);
    expect(screen.queryByTestId("client-ips")).toBeNull();
    unmount();
    render(<ClientIps apiKey={{ name: "one", last_ip: "10.0.0.5", recent_ips: [{ ip: "10.0.0.5", last_seen: null }] }} />);
    expect(screen.getByTestId("client-ips")).toHaveTextContent("10.0.0.5");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("filters Allowed models by the selected servers, badges custom routes and prunes unreachable picks", () => {
    const cpu = { ...backend, id: 6, name: "cpu-box", discovered_models: ["phi3:mini"] } as Backend;
    const route = (id: number, name: string, primary: number | null, fallback: number | null = null, race: number[] = []) =>
      ({ id, public_model_name: name, routing_mode: race.length ? "RACE_FASTEST" : "PRIMARY_FALLBACK", primary_backend_id: primary, fallback_backend_id: fallback, race_targets: race.map((b, i) => ({ id: i, backend_id: b, upstream_model_name: "x", backend_name: null })), workspace: "Default", is_enabled: true }) as unknown as Route;
    const routes = [route(1, "bonsai-2:27b", 5), route(2, "fast-any", null, null, [6]), route(3, "*", 5)];
    render(<KeyModal open onOpenChange={() => {}} existing={null} backends={[backend, cpu]} models={[]} routes={routes} users={[]} admin onSaved={() => {}} />);
    const models = screen.getByTestId("key-acl-models");
    const servers = screen.getByTestId("key-acl-backends");
    const names = () => within(models).getAllByRole("checkbox").map((c) => c.getAttribute("aria-label"));
    // all servers: every discovered model plus every routing rule name, rules badged "route"
    expect(names()).toEqual(["All models", "bonsai-2:27b", "fast-any", "llama3:8b", "phi3:mini"]);
    expect(within(models).getAllByTestId("route-badge").map((b) => b.textContent)).toEqual(["route", "route"]);
    fireEvent.click(within(models).getByRole("checkbox", { name: "phi3:mini" }));
    fireEvent.click(within(models).getByRole("checkbox", { name: "bonsai-2:27b" }));
    fireEvent.change(within(models).getByLabelText("Add custom allowed models"), { target: { value: "typed-by-hand" } });
    fireEvent.click(within(models).getByRole("button", { name: /Add/ }));
    // restricted to gpu-box: only its models and the rule that routes there; phi3:mini (cpu-box) is pruned
    fireEvent.click(within(servers).getByRole("checkbox", { name: "gpu-box" }));
    expect(names()).toEqual(["All models", "bonsai-2:27b", "llama3:8b", "typed-by-hand"]);
    expect(within(models).getByTestId("route-badge")).toHaveTextContent("custom route ➔ gpu-box");
    expect(within(models).getByRole("checkbox", { name: "llama3:8b" })).toHaveTextContent("gpu-box");
    expect(within(models).getByRole("checkbox", { name: "bonsai-2:27b" })).toHaveAttribute("aria-checked", "true");
    expect(within(models).getByRole("checkbox", { name: "typed-by-hand" })).toHaveAttribute("aria-checked", "true");
    // no server ticked: an explanation instead of a list of models from servers that are not allowed
    fireEvent.click(within(servers).getByRole("checkbox", { name: "gpu-box" }));
    expect(within(models).getByTestId("acl-empty")).toHaveTextContent("Select one or more Allowed Servers on the left to see the models and custom routes they serve.");
    expect(within(models).queryByRole("checkbox", { name: "llama3:8b" })).toBeNull();
  });
});

describe("limits an admin set on a user's key", () => {
  const limited: ApiKey = {
    id: 12, name: "issued", key_prefix: "abcdefgh", display_key: "rmt-sk-abcdefgh…", user_id: 3, username: "bob", is_active: false, allowed_models: ["*"], allowed_backends: ["*"], full_access: true,
    max_uses: null, uses_count: 0, rate_limit_rpm: 10, rate_limit_rpd: null, token_limit_day: null, token_limit_month: null, expires_at: null, expired: false, tokens_last_day: 0,
    tokens_last_month: 0, prompt_tokens_total: 0, completion_tokens_total: 0, tokens_total: 0, requests_total: 0, last_ip: null, recent_ips: [], created_at: "", last_used_at: null,
    admin_limits: { is_active: false, rate_limit_rpm: 10, allowed_models: ["*"], max_uses: null },
  };

  it("tells which keys an admin bound and which ones an admin paused", () => {
    expect(adminKeyLock(limited)).toEqual({ paused: true, bound: true });
    expect(adminKeyLock({ admin_limits: { is_active: true, rate_limit_rpm: null, allowed_models: ["*"], expires_at: null } })).toEqual({ paused: false, bound: false });
    expect(adminKeyLock({ admin_limits: { allowed_backends: ["2"] } })).toEqual({ paused: false, bound: true });
    expect(adminKeyLock({ admin_limits: { expires_at: "2030-01-01T00:00:00+00:00" } })).toEqual({ paused: false, bound: true });
    expect(adminKeyLock({})).toEqual({ paused: false, bound: false }); // older servers send nothing
  });

  it("shows the owner what binds them and keeps an admin's pause from being undone", () => {
    render(<KeyModal open onOpenChange={() => {}} existing={limited} backends={[backend]} models={[]} users={[]} admin={false} onSaved={() => {}} />);
    expect(screen.getByRole("switch", { name: "Enabled" })).toBeDisabled();
    expect(screen.getByText("paused by an admin")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("An admin set limits on this key");
  });

  it("leaves admins free to change everything", () => {
    render(<KeyModal open onOpenChange={() => {}} existing={limited} backends={[backend]} models={[]} users={[]} admin onSaved={() => {}} />);
    expect(screen.getByRole("switch", { name: "Enabled" })).not.toBeDisabled();
    expect(screen.queryByText("An admin set limits on this key", { exact: false })).toBeNull();
  });
});
