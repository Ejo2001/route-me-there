import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

function mockApi(responses: Record<string, { status: number; body: unknown }>) {
  const fn = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const match = Object.entries(responses).find(([path]) => url.startsWith(path));
    if (!match) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    return new Response(JSON.stringify(match[1].body), { status: match[1].status, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => vi.unstubAllGlobals());

describe("Login page", () => {
  it("shows an error and shakes on invalid credentials", async () => {
    mockApi({
      "/api/auth/setup-status": { status: 200, body: { needs_setup: false } },
      "/api/auth/me": { status: 401, body: { detail: "Not authenticated" } },
      "/api/auth/login": { status: 401, body: { detail: "Invalid username or password" } },
    });
    render(
      <MemoryRouter initialEntries={["/login"]}>
        <App />
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: /Sign in to RMT/ }, SLOW_WAIT); // the app's first render in this file
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "admin" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: /Sign in/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password");
  });
});

describe("First-run setup wizard", () => {
  // slow: the whole setup wizard, every step (see timeouts.ts)
  it("redirects every page to /setup while no admin exists, then creates the account", async () => {
    const fetchMock = mockApi({
      "/api/auth/setup-status": { status: 200, body: { needs_setup: true } },
      "/api/auth/setup": { status: 201, body: { id: 1, username: "owner", created_at: "2025-01-01T00:00:00Z", last_login_at: null } },
    });
    render(
      <MemoryRouter initialEntries={["/login"]}>
        <App />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByRole("heading", { name: /Welcome to RMT/ })).toBeInTheDocument());
    expect(screen.getByRole("radio", { name: /SQLite/ })).toHaveAttribute("aria-checked", "true");
    // PostgreSQL / MySQL show connection inputs and require a successful connection test before continuing.
    fireEvent.click(screen.getByRole("radio", { name: /PostgreSQL/ }));
    expect(screen.getByLabelText("Port")).toHaveValue("5432");
    expect(screen.getByRole("button", { name: /Test Database Connection/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("radio", { name: /MySQL/ }));
    expect(screen.getByLabelText("Port")).toHaveValue("3306");
    fireEvent.click(screen.getByRole("radio", { name: /SQLite/ }));
    // the code RMT printed in its log proves the visitor runs this server
    fireEvent.click(screen.getByRole("button", { name: /Continue/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter the setup code from the RMT log first.");
    fireEvent.change(screen.getByLabelText("Setup code"), { target: { value: " abcd-efgh-ijkl-mnop " } });
    fireEvent.click(screen.getByRole("button", { name: /Continue/ }));
    await screen.findByRole("heading", { name: /Create the admin account/ }, SLOW_WAIT); // the wizard's next step
    fireEvent.change(screen.getByLabelText("Gateway display name"), { target: { value: "Homelab AI Gateway" } });
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "owner" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "short" } });
    fireEvent.change(screen.getByLabelText("Confirm password"), { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: /Create account/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 8 characters");
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "longpassword1" } });
    fireEvent.change(screen.getByLabelText("Confirm password"), { target: { value: "longpassword1" } });
    fireEvent.click(screen.getByRole("button", { name: /Create account/ }));
    await waitFor(() => {
      const setupCall = fetchMock.mock.calls.find(([url]) => String(url) === "/api/auth/setup");
      expect(setupCall).toBeDefined();
      expect(JSON.parse(String(setupCall![1]?.body))).toEqual({ username: "owner", password: "longpassword1", gateway_name: "Homelab AI Gateway", database: { engine: "sqlite" } });
      expect((setupCall![1]?.headers as Record<string, string>)["X-RMT-Setup-Code"]).toBe("abcd-efgh-ijkl-mnop");
    });
  }, SLOW_TEST);

  it("sends the setup code with the database test and never calls the server without one", async () => {
    const fetchMock = mockApi({
      "/api/auth/setup-status": { status: 200, body: { needs_setup: true } },
      "/api/auth/setup/test-db": { status: 403, body: { detail: "Enter the setup code from the RMT log: it is printed at start-up while no admin account exists" } },
    });
    render(
      <MemoryRouter initialEntries={["/setup"]}>
        <App />
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: /Welcome to RMT/ });
    fireEvent.click(screen.getByRole("radio", { name: /PostgreSQL/ }));
    fireEvent.change(screen.getByLabelText("Host"), { target: { value: "db.lan" } });
    fireEvent.click(screen.getByRole("button", { name: /Test Database Connection/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter the setup code from the RMT log first.");
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/test-db"))).toBe(false);

    fireEvent.change(screen.getByLabelText("Setup code"), { target: { value: "WRONG-CODE" } });
    fireEvent.click(screen.getByRole("button", { name: /Test Database Connection/ }));
    expect(await screen.findByRole("status")).toHaveTextContent("Enter the setup code from the RMT log");
    const probe = fetchMock.mock.calls.find(([url]) => String(url).includes("/test-db"));
    expect((probe![1]?.headers as Record<string, string>)["X-RMT-Setup-Code"]).toBe("WRONG-CODE");
  });

  it("sends a visitor of the dashboard to the wizard as well", async () => {
    mockApi({ "/api/auth/setup-status": { status: 200, body: { needs_setup: true } } });
    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByRole("heading", { name: /Welcome to RMT/ })).toBeInTheDocument());
  });
});
