import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { isFramed, safeRedirectPath } from "@/lib/utils";

// Only App's routing is under test here. The real Topology dashboard and navigation bar the redirect lands on took
// ~0.75 s of the 1 s wait in a fresh worker (far more with every file running in parallel), so they are stand-ins.
vi.mock("@/pages/Dashboard", () => ({ default: () => <h1>Topology</h1> }));
vi.mock("@/components/Navbar", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/components/Navbar")>()), Navbar: () => <header /> }));

describe("isFramed", () => {
  it("tells a page inside another page's frame from a top-level one", () => {
    const top = {} as Window;
    expect(isFramed({ self: top, top } as unknown as Window)).toBe(false);
    expect(isFramed({ self: {}, top } as unknown as Window)).toBe(true); // an iframe card on a dashboard
    expect(isFramed(window)).toBe(false);
  });
});

describe("safeRedirectPath", () => {
  it("keeps paths inside the app", () => {
    expect(safeRedirectPath("/")).toBe("/");
    expect(safeRedirectPath("/backends")).toBe("/backends");
    expect(safeRedirectPath("/kioskTopology")).toBe("/kioskTopology");
    expect(safeRedirectPath("/routes?workspace=Lab%20A#rule-3")).toBe("/routes?workspace=Lab%20A#rule-3");
  });

  it("falls back for anything that could leave the origin", () => {
    for (const hostile of [
      "//evil.example",
      "/\\evil.example",
      "\\\\evil.example",
      "/\t/evil.example",
      "/\n/evil.example",
      "https://evil.example",
      "javascript:alert(1)",
      "evil.example",
      "",
    ]) {
      expect(safeRedirectPath(hostile)).toBe("/");
    }
    expect(safeRedirectPath(undefined)).toBe("/");
    expect(safeRedirectPath(null)).toBe("/");
    expect(safeRedirectPath({ pathname: "//evil.example" })).toBe("/");
    expect(safeRedirectPath("//evil.example", "/login")).toBe("/login");
  });
});

function Where() {
  return <output data-testid="where">{useLocation().pathname}</output>;
}

afterEach(() => vi.unstubAllGlobals());

/** The shell's live socket is not part of this test (jsdom's own would try to connect). */
class SilentSocket {
  onopen: unknown = null;
  onclose: unknown = null;
  onmessage: unknown = null;
  onerror: unknown = null;
  send() {}
  close() {}
}

describe("post-login redirect", () => {
  it("ignores a `from` that points at another origin", async () => {
    vi.stubGlobal("WebSocket", SilentSocket);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/auth/setup-status")) return Response.json({ needs_setup: false });
      if (url.startsWith("/api/auth/me")) return Response.json({ id: 1, username: "admin", role: "admin" });
      return Response.json({ detail: "not found" }, { status: 404 });
    }));
    render(
      <MemoryRouter initialEntries={[{ pathname: "/login", state: { from: "/\\evil.example" } }]}>
        <App />
        <Where />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/$/));
    expect(screen.getByRole("heading", { name: "Topology" })).toBeInTheDocument(); // the signed-in shell, not the login form
  });
});
