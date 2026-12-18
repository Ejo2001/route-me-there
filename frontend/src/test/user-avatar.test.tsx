import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { AuthProvider } from "@/auth";
import { Navbar } from "@/components/Navbar";
import { ToastProvider } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import Settings from "@/pages/Settings";
import UsersPage from "@/pages/Users";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

const admin = { id: 1, username: "admin", role: "admin", is_active: true, can_create_keys: true, can_manage_routes: true, can_manage_backends: true, allowed_backends: ["*"], allowed_models: ["*"], rate_limit_rpm: null, rate_limit_rph: null, rate_limit_rpd: null, token_limit_hour: null, token_limit_day: null, token_limit_week: null, token_limit_month: null, created_at: "2026-01-01T00:00:00Z", updated_at: null, last_login_at: null, avatar_url: null as string | null };
const bob = { ...admin, id: 2, username: "bob", role: "user" };
const usage = { requests_last_minute: 0, requests_last_hour: 0, requests_last_day: 0, tokens_last_hour: 0, tokens_last_day: 0, tokens_last_week: 0, tokens_last_month: 0, requests_total: 0, prompt_tokens_total: 0, completion_tokens_total: 0, tokens_total: 0, api_keys: 0 };
const gateway = { name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], public_base_url: null, allow_v1_on_admin_port: false, require_api_keys: false, emulate_requested_model: true, log_chat_content: false, admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null };
const EXT: Record<string, string> = { "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif" };

/** The avatar endpoints as the server answers them: every upload gets a new generated name, DELETE clears it. */
function fakeServer() {
  const users = new Map([admin, bob].map((u) => [u.id, { ...u }]));
  const calls: string[] = [];
  let uploads = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push(`${method} ${url}`);
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    const avatar = /^\/api\/(?:auth\/me|admin\/users\/(\d+))\/avatar$/.exec(url);
    if (avatar) {
      const user = users.get(Number(avatar[1] ?? admin.id))!;
      const type = (init?.headers as Record<string, string>)["Content-Type"];
      user.avatar_url = method === "PUT" ? `/api/avatars/user-${(++uploads).toString(16).padStart(32, "0")}.${EXT[type]}` : null;
      return json(avatar[1] ? { ...user, usage } : user);
    }
    if (url === "/api/auth/setup-status") return json({ needs_setup: false, database_url_forced: false, database_engine: "sqlite" });
    if (url === "/api/auth/me") return json(users.get(admin.id));
    if (url === "/api/admin/users") return json([...users.values()].map((u) => ({ ...u, usage })));
    if (url === "/api/admin/gateway") return json(gateway);
    if (url === "/api/admin/backends" || url.startsWith("/api/admin/routes") || url.startsWith("/api/admin/keys")) return json([]);
    if (url === "/api/kiosk/status") return json({ enabled: false, unlocked: false });
    return json({ detail: "Not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls };
}

const pick = (input: HTMLElement, type: string) => fireEvent.change(input, { target: { files: [new File([new Uint8Array(8)], "me", { type })] } });
const headerAvatar = () => within(screen.getByRole("banner", { hidden: true })).queryByAltText("admin avatar")?.getAttribute("src") ?? null;

afterEach(() => vi.unstubAllGlobals());

/** The header beside one page under one signed-in session: what these tests look at, without the app shell's routes,
 * live socket and page transitions around them. */
function renderWithHeader(page: ReactNode) {
  return render(
    <AuthProvider>
      <MemoryRouter>
        <TooltipProvider>
          <ToastProvider>
            <Navbar connected />
            {page}
          </ToastProvider>
        </TooltipProvider>
      </MemoryRouter>
    </AuthProvider>,
  );
}

/** The live topology socket is not part of these tests. */
class SilentSocket {
  static OPEN = 1;
  readyState = 0;
  onopen: unknown = null;
  onclose: unknown = null;
  onmessage: unknown = null;
  onerror: unknown = null;
  send() {}
  close() {}
}

describe("the app shell", () => {
  // slow: the whole app (routes, the signed-in shell around Settings) (see timeouts.ts)
  it("wires the header to the signed-in account: an avatar uploaded in Settings shows in the header at once", async () => {
    vi.stubGlobal("WebSocket", SilentSocket);
    const { calls } = fakeServer();
    render(
      <MemoryRouter initialEntries={["/settings"]}>
        <App />
      </MemoryRouter>,
    );
    const input = await screen.findByLabelText("Upload your avatar", undefined, SLOW_WAIT); // the app's first render
    expect(within(screen.getByRole("banner", { hidden: true })).getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
    const mark = calls.length;
    pick(input, "image/png");
    await waitFor(() => expect(headerAvatar()).toMatch(/^\/api\/avatars\/user-[0-9a-f]{32}\.png$/), SLOW_WAIT);
    // the header follows the upload's own answer (the shell may poll other things meanwhile, never the account)
    expect(calls.slice(mark)).toContain("PUT /api/auth/me/avatar");
    expect(calls.slice(mark)).not.toContain("GET /api/auth/me");
  }, SLOW_TEST);
});

describe("user avatar in the UI", () => {
  // slow: the whole Settings page beside the header, through three uploads (see timeouts.ts)
  it("Settings → Your account: upload, replace and clear show in the header at once, without another round trip", async () => {
    const { calls } = fakeServer();
    renderWithHeader(<Settings />);
    const input = await screen.findByLabelText("Upload your avatar", undefined, SLOW_WAIT); // the Settings page's first render
    expect(within(screen.getByRole("banner", { hidden: true })).getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
    const preview = () => within(screen.getByTestId("s-avatar-avatar")).queryByAltText("your avatar")?.getAttribute("src") ?? null;

    let mark = calls.length;
    pick(input, "image/png");
    await waitFor(() => expect(headerAvatar()).toMatch(/^\/api\/avatars\/user-[0-9a-f]{32}\.png$/));
    const first = headerAvatar();
    expect(preview()).toBe(first);
    expect(within(screen.getByRole("banner", { hidden: true })).queryByTestId("navbar-avatar-fallback")).toBeNull();
    expect(calls.slice(mark)).toEqual(["PUT /api/auth/me/avatar"]); // the response itself updates the header

    mark = calls.length;
    pick(input, "image/jpeg");
    await waitFor(() => expect(headerAvatar()).toMatch(/\.jpg$/));
    expect(headerAvatar()).not.toBe(first);
    expect(preview()).toBe(headerAvatar());
    expect(document.querySelector(`img[src="${first}"]`)).toBeNull();
    expect(calls.slice(mark)).toEqual(["PUT /api/auth/me/avatar"]);

    mark = calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Remove your avatar" }));
    await waitFor(() => expect(headerAvatar()).toBeNull());
    expect(within(screen.getByRole("banner", { hidden: true })).getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
    expect(preview()).toBeNull();
    expect(calls.slice(mark)).toEqual(["DELETE /api/auth/me/avatar"]);
  }, SLOW_TEST);

  // slow: the whole Users page and its dialog beside the header, through four uploads (see timeouts.ts)
  it("Users & Access: the modal, the table row and (for your own account) the header follow every change", async () => {
    const { calls } = fakeServer();
    renderWithHeader(<UsersPage />);
    // `hidden`: while the modal is open the page behind it is aria-hidden
    const row = async (name: string) => (await screen.findAllByTestId("user-row")).find((r) => within(r).queryByRole("button", { name: `Edit ${name}`, hidden: true }))!;
    const rowAvatar = async (name: string) => within(await row(name)).queryByAltText(`${name} avatar`)?.getAttribute("src") ?? null;
    await screen.findByTestId("navbar-avatar-fallback", undefined, SLOW_WAIT); // the Users page's first render
    expect(await rowAvatar("admin")).toBeNull();

    // someone else's picture: their row and the modal, never the signed-in header
    fireEvent.click(within(await row("bob")).getByRole("button", { name: "Edit bob" }));
    let mark = calls.length;
    pick(await screen.findByLabelText("Upload bob avatar", undefined, SLOW_WAIT), "image/webp");
    await waitFor(async () => expect(await rowAvatar("bob")).toMatch(/\.webp$/));
    const modal = screen.getByRole("dialog");
    expect(within(modal).getByAltText("bob avatar").getAttribute("src")).toBe(await rowAvatar("bob"));
    expect(headerAvatar()).toBeNull();
    expect(calls.slice(mark)).toEqual(["PUT /api/admin/users/2/avatar"]); // no list reload needed
    fireEvent.keyDown(modal, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // your own picture: the header follows too, for upload, replace and clear
    fireEvent.click(within(await row("admin")).getByRole("button", { name: "Edit admin" }));
    pick(await screen.findByLabelText("Upload admin avatar"), "image/png");
    await waitFor(() => expect(headerAvatar()).toMatch(/\.png$/));
    expect(await rowAvatar("admin")).toBe(headerAvatar());
    const first = headerAvatar();
    pick(screen.getByLabelText("Upload admin avatar"), "image/gif");
    await waitFor(() => expect(headerAvatar()).toMatch(/\.gif$/));
    expect(await rowAvatar("admin")).toBe(headerAvatar());
    expect(document.querySelector(`img[src="${first}"]`)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove admin avatar" }));
    await waitFor(() => expect(headerAvatar()).toBeNull());
    expect(await rowAvatar("admin")).toBeNull();
    expect(screen.getByTestId("navbar-avatar-fallback")).toBeInTheDocument();
    expect(await rowAvatar("bob")).toMatch(/\.webp$/);
  }, SLOW_TEST);
});
