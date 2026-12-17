import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/auth";
import { ToastProvider } from "@/components/ui/toast";
import UsersPage from "@/pages/Users";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

const admin = { id: 1, username: "admin", role: "admin", is_active: true, can_create_keys: true, can_manage_routes: true, can_manage_backends: true, allowed_backends: ["*"], allowed_models: ["*"], rate_limit_rpm: null, rate_limit_rph: null, rate_limit_rpd: null, token_limit_hour: null, token_limit_day: null, token_limit_week: null, token_limit_month: null, created_at: "2026-01-01T00:00:00Z", updated_at: null, last_login_at: null };
const usage = { requests_last_minute: 0, requests_last_hour: 0, requests_last_day: 3, tokens_last_hour: 0, tokens_last_day: 250, tokens_last_week: 900, tokens_last_month: 900, requests_total: 3, prompt_tokens_total: 600, completion_tokens_total: 300, tokens_total: 900, api_keys: 1 };
const bob = { ...admin, id: 2, username: "bob", role: "user", can_manage_routes: false, can_manage_backends: false, allowed_backends: ["5"], allowed_models: ["llama3:8b"], token_limit_day: 1000, usage };
const backend = { id: 5, name: "gpu-box", provider_type: "llamacpp", base_url: "http://gpu:8080", health_check_path: "/health", status: "ONLINE", last_latency_ms: 10, last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null, wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b", "qwen2:7b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "" };

afterEach(() => vi.unstubAllGlobals());

describe("<UsersPage />", () => {
  // slow: the whole Users page, then its create-user dialog step by step (see timeouts.ts)
  it("lists users with quota bars and creates a restricted user with ACLs and quotas", async () => {
    const created: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
        if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
        if (url === "/api/auth/me") return json(admin);
        if (url === "/api/admin/users" && init?.method === "POST") {
          created.push(JSON.parse(String(init.body)));
          return json({ ...bob, id: 3, username: "carol", usage }, 201);
        }
        if (url === "/api/admin/users") return json([{ ...admin, usage: { ...usage, api_keys: 2 } }, bob]);
        if (url === "/api/admin/backends") return json([backend]);
        return json({ detail: "not found" }, 404);
      }),
    );
    render(
      <AuthProvider>
        <ToastProvider>
          <UsersPage />
        </ToastProvider>
      </AuthProvider>,
    );
    const rows = await screen.findAllByTestId("user-row", undefined, SLOW_WAIT); // the page's first render in this file
    expect(rows).toHaveLength(2);
    const bobRow = rows[1];
    expect(within(bobRow).getByText("bob")).toBeInTheDocument();
    expect(within(bobRow).getByText("gpu-box")).toBeInTheDocument(); // allowed server summary
    expect(within(bobRow).getByText("llama3:8b")).toBeInTheDocument();
    expect(within(bobRow).getByTitle("250 of 1000")).toBeInTheDocument(); // day quota bar
    // exact spend per user: prompt, completion and total, never one merged number
    const spend = within(bobRow).getByTestId("token-split");
    expect(spend).toHaveTextContent("Prompt600");
    expect(spend).toHaveTextContent("Completion300");
    expect(spend).toHaveTextContent("Total900");

    fireEvent.click(screen.getByRole("button", { name: "New user" }));
    await screen.findByRole("heading", { name: "Create user" });
    // organised sections with roomy quota grids
    for (const section of ["Account & role", "Permissions & access", "Rate & token quotas"]) expect(screen.getByRole("region", { name: section })).toBeInTheDocument();
    // the submit button is never silently disabled: every reason is spelled out
    const submit = screen.getByRole("button", { name: "Create user" });
    expect(submit).toBeDisabled();
    expect(screen.getByTestId("submit-blockers")).toHaveTextContent("Enter a username");
    expect(screen.getByTestId("submit-blockers")).toHaveTextContent("Password must be at least 8 characters (currently 0/8)");
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "bob" } });
    expect(screen.getAllByText('A user named "bob" already exists').length).toBe(2); // below the input and next to the button
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "abcd" } });
    expect(screen.getAllByText("Password must be at least 8 characters (currently 4/8)").length).toBe(2);
    expect(screen.getByTestId("password-counter")).toHaveTextContent("4/8");
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "carol" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "carols-password" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Manage Model Routes" }));
    // restrict servers to gpu-box, models to a custom alias
    const servers = screen.getByTestId("acl-backends");
    fireEvent.click(within(servers).getByRole("radio", { name: "Custom (restricted)" }));
    expect(screen.getByTestId("submit-blockers")).toHaveTextContent("Custom server access is selected but no server is ticked");
    expect(submit).toBeDisabled();
    fireEvent.click(within(servers).getByRole("checkbox", { name: "gpu-box" }));
    const models = screen.getByTestId("acl-models");
    fireEvent.click(within(models).getByRole("radio", { name: "Custom (restricted)" }));
    fireEvent.change(within(models).getByLabelText("Add custom allowed models"), { target: { value: "my-alias" } });
    fireEvent.click(within(models).getByRole("button", { name: "Add" }));
    fireEvent.change(screen.getByLabelText("Tokens / day"), { target: { value: "5000" } });
    fireEvent.change(screen.getByLabelText("Requests / min"), { target: { value: "30" } });
    expect(screen.queryByTestId("submit-blockers")).toBeNull();
    expect(submit).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Create user" }));
    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ username: "carol", password: "carols-password", role: "user", can_manage_routes: true, can_manage_backends: false, allowed_backends: ["5"], allowed_models: ["my-alias"], token_limit_day: 5000, rate_limit_rpm: 30, rate_limit_rpd: null });
  }, SLOW_TEST);
});
