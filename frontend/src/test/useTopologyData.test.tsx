import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "@/auth";
import { ToastProvider } from "@/components/ui/toast";
import { useTopologyData } from "@/hooks/useTopologyData";

const pic = (c: string, ext = "png") => `/api/avatars/user-${c.repeat(32)}.${ext}`;
const account = { is_active: true, can_create_keys: true, can_manage_routes: false, can_manage_backends: false, allowed_backends: ["*"], allowed_models: ["*"], created_at: "2026-01-01T00:00:00Z" };
const admin = { ...account, id: 1, username: "admin", role: "admin", avatar_url: pic("a") };
const bob = { ...account, id: 2, username: "bob", role: "user", avatar_url: pic("b", "jpg") };
const carol = { ...account, id: 3, username: "carol", role: "user", avatar_url: null };

function serve(me: Record<string, unknown>) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      calls.push(url);
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
      if (url === "/api/auth/setup-status") return json({ needs_setup: false });
      if (url === "/api/auth/me") return json(me);
      // the list lags behind the session on purpose: the signed-in account must come from the session
      if (url === "/api/admin/users") return json([{ ...admin, avatar_url: null }, bob, carol]);
      if (url === "/api/admin/stats") return json({ requests_last_minute: 0 });
      if (url === "/api/admin/gateway") return json({ topology_max_lanes: 5 });
      if (["/api/admin/keys", "/api/admin/routes", "/api/admin/backends"].includes(url)) return json([]);
      return json({ detail: "Not found" }, 404);
    }),
  );
  return calls;
}

const wrapper = ({ children }: { children: ReactNode }) => (
  <AuthProvider>
    <ToastProvider>{children}</ToastProvider>
  </AuthProvider>
);
const render = () => renderHook(() => ({ topology: useTopologyData(), auth: useAuth() }), { wrapper });

afterEach(() => vi.unstubAllGlobals());

describe("useTopologyData users", () => {
  it("hands every account's avatar to the topology, the signed-in one from the session", async () => {
    serve(admin);
    const { result } = render();
    await waitFor(() => expect(result.current.topology.users).toHaveLength(3));
    expect(result.current.topology.users).toEqual([
      { id: 1, username: "admin", avatar_url: pic("a") },
      { id: 2, username: "bob", avatar_url: pic("b", "jpg") },
      { id: 3, username: "carol", avatar_url: null },
    ]);
    // an upload, a replace or a removal of your own picture reaches your card without waiting for the next poll
    act(() => result.current.auth.updateUser({ ...admin, avatar_url: pic("c", "gif") } as never));
    expect(result.current.topology.users[0].avatar_url).toBe(pic("c", "gif"));
    act(() => result.current.auth.updateUser({ ...admin, avatar_url: null } as never));
    expect(result.current.topology.users[0].avatar_url).toBeNull();
  });

  it("gives a standard user their own picture without listing accounts", async () => {
    const calls = serve(bob);
    const { result } = render();
    await waitFor(() => expect(result.current.topology.users).toEqual([{ id: 2, username: "bob", avatar_url: pic("b", "jpg") }]));
    await waitFor(() => expect(calls).toContain("/api/admin/backends"));
    expect(calls).not.toContain("/api/admin/users");
  });
});
