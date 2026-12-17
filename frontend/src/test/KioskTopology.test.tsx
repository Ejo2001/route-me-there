import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { SLOW_TEST, SLOW_WAIT } from "@/test/timeouts";

// Whether the page runs inside another page's frame (jsdom's window.top cannot be replaced).
const frame = vi.hoisted(() => ({ framed: false }));
vi.mock("@/lib/utils", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/utils")>()), isFramed: () => frame.framed }));
// The header tests land on "/" for the navigation bar only: the real Topology dashboard there cost them seconds with
// every file running in parallel, so it is a stand-in unless a test is about the dashboard itself.
const page = vi.hoisted(() => ({ realDashboard: false }));
vi.mock("@/pages/Dashboard", async (importOriginal) => {
  const { default: Dashboard } = await importOriginal<typeof import("@/pages/Dashboard")>();
  return { default: () => (page.realDashboard ? <Dashboard /> : <h1>Topology</h1>) };
});

class FakeSocket {
  static instances: FakeSocket[] = [];
  constructor() {
    FakeSocket.instances.push(this);
  }
  onopen: (() => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  close() {}
  send() {}
}

const GATEWAY = { name: "RMT Gateway", endpoint_slug: null, api_paths: ["/v1"], public_base_url: null, allow_v1_on_admin_port: true, require_api_keys: true, emulate_requested_model: true, log_chat_content: false, admin_port: 8443, admin_tls: true, api_port: 8000, api_tls: false, api_enabled: true, database_engine: "sqlite", database_url_forced: false, updated_at: null };
const PASSCODE = "4829103847";
const KIOSK_DATA = {
  gateway_name: "Homelab", show_users: true, show_keys: false, show_models: true, auto_fit: true,
  backends: [], users: [{ id: 1, username: "admin" }], keys: [], models_by_backend: {}, total_models: 0,
  stats: { requests_total: 12, tokens_total: 0, prompt_tokens_total: 0, completion_tokens_total: 0, requests_by_backend: {}, active_connections: 0 },
};

function stubServer(user: { id: number; username: string; role: "admin" | "user" } | null, kiosk: { enabled: boolean; unlocked?: boolean } = { enabled: false }) {
  const state = { session: user, unlocked: Boolean(kiosk.unlocked) };
  const calls: string[] = [];
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push(url);
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
      if (url.endsWith("/api/auth/setup-status")) return json({ needs_setup: false });
      if (url.endsWith("/api/auth/me")) return state.session ? json({ ...state.session, is_active: true }) : json({ detail: "not logged in" }, 401);
      if (url.endsWith("/api/kiosk/status")) return json({ enabled: kiosk.enabled, passcode_set: true, unlocked: state.unlocked, gateway_name: "Homelab" });
      if (url.endsWith("/api/auth/kiosk-login")) {
        if (JSON.parse(String(init?.body)).passcode !== PASSCODE) return json({ detail: "Wrong kiosk passcode." }, 401);
        state.unlocked = true;
        state.session = null; // the admin session in this browser ends
        return json({ message: "Kiosk unlocked" });
      }
      if (url.endsWith("/api/auth/kiosk-logout")) {
        state.unlocked = false;
        return json({ message: "Kiosk locked" });
      }
      if (url.endsWith("/api/kiosk/topology")) return state.unlocked ? json(KIOSK_DATA) : json({ detail: "locked" }, 401);
      if (url.endsWith("/api/admin/gateway")) return json({ ...GATEWAY, kiosk_enabled: kiosk.enabled });
      if (url.includes("/api/admin/stats")) return json({ requests_total: 0, tokens_total: 0, prompt_tokens_total: 0, completion_tokens_total: 0, requests_by_backend: {} });
      return json([]);
    }),
  );
  return { state, calls };
}

/** Taps the digits on the lock screen's keypad (looked up in the keypad, not the whole page: ten lookups per code). */
function typePasscode(code: string) {
  const keypad = within(screen.getByRole("group", { name: "Keypad" }));
  for (const digit of code) fireEvent.click(keypad.getByRole("button", { name: digit }));
}

const renderAt = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );

beforeEach(() => vi.useRealTimers());
afterEach(() => {
  vi.unstubAllGlobals();
  frame.framed = false;
  page.realDashboard = false;
});

describe("/kioskTopology", () => {
  it("is off by default: a locked screen, and no TV icon in the header", async () => {
    stubServer({ id: 1, username: "admin", role: "admin" });
    const { unmount } = renderAt("/kioskTopology");
    expect(await screen.findByText("Kiosk Mode is disabled")).toBeInTheDocument();
    expect(screen.queryByTestId("kiosk-topology")).toBeNull();
    unmount();
    renderAt("/");
    expect(await screen.findByRole("button", { name: "Log out" }, SLOW_WAIT)).toBeInTheDocument(); // the app shell around a stand-in dashboard
    expect(screen.queryByRole("link", { name: "Kiosk mode" })).toBeNull();
  });

  it("is linked from the header with a TV icon once an admin enabled it", async () => {
    stubServer({ id: 1, username: "admin", role: "admin" }, { enabled: true });
    renderAt("/");
    expect(await screen.findByRole("link", { name: "Kiosk mode" }, SLOW_WAIT)).toHaveAttribute("href", "/kioskTopology"); // the app shell around a stand-in dashboard
  });

  // slow: three whole screens: the lock, the kiosk topology and the sign-in page (see timeouts.ts)
  it("unlocks with the 10-digit passcode into a read-only kiosk whose controls hide 5 s after the mouse stops", async () => {
    const { calls } = stubServer(null, { enabled: true });
    renderAt("/kioskTopology");
    expect(await screen.findByLabelText("Kiosk passcode")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Kiosk passcode"), { target: { value: "1111111111" } });
    fireEvent.click(screen.getByRole("button", { name: "Unlock kiosk" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong kiosk passcode.");
    typePasscode(PASSCODE);
    fireEvent.click(screen.getByRole("button", { name: "Unlock kiosk" }));

    expect(await screen.findByTestId("kiosk-topology", undefined, SLOW_WAIT)).toBeInTheDocument(); // the kiosk topology's first render
    expect(screen.queryByRole("button", { name: "Log out" })).toBeNull(); // no navigation shell
    expect(screen.getByRole("status", { name: "Live stats" })).toHaveTextContent("Total requests");
    await waitFor(() => expect(calls.some((u) => u.endsWith("/api/kiosk/topology"))).toBe(true));
    expect(calls.some((u) => u.includes("/api/admin/"))).toBe(false); // read-only kiosk data only
    // no privacy switches on the kiosk itself: those are set by the admin in Settings
    expect(screen.queryByRole("switch")).toBeNull();

    const toolbar = screen.getByLabelText("Kiosk toolbar", { selector: "header" });
    expect(toolbar).toHaveAttribute("data-visible", "false"); // hidden until the mouse moves
    expect(toolbar.className).toContain("opacity-0");
    vi.useFakeTimers();
    fireEvent.mouseMove(window);
    expect(toolbar).toHaveAttribute("data-visible", "true");
    await act(async () => {
      vi.advanceTimersByTime(4900);
    });
    expect(toolbar).toHaveAttribute("data-visible", "true");
    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    vi.useRealTimers();
    expect(toolbar).toHaveAttribute("data-visible", "false");
    expect(screen.getByTestId("kiosk-topology").className).toContain("cursor-none");

    // leaving the kiosk locks it and lands on the sign-in page, never in the admin UI
    fireEvent.mouseMove(window);
    fireEvent.click(screen.getByRole("button", { name: "Lock / Exit Kiosk" }));
    expect(await screen.findByText("Sign in to RMT", undefined, SLOW_WAIT)).toBeInTheDocument(); // from the kiosk to the sign-in page
    expect(calls.some((u) => u.endsWith("/api/auth/kiosk-logout"))).toBe(true);
  }, SLOW_TEST);

  it("shows the passcode lock screen to a signed-in admin too: there is no way around the passcode", async () => {
    const { state, calls } = stubServer({ id: 1, username: "admin", role: "admin" }, { enabled: true });
    renderAt("/kioskTopology");
    expect(await screen.findByLabelText("Kiosk passcode")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Enter Kiosk Lock" })).toBeNull();
    expect(screen.queryByTestId("kiosk-topology")).toBeNull();
    expect(calls.some((u) => u.endsWith("/api/kiosk/topology"))).toBe(false); // no data before the passcode
    typePasscode(PASSCODE);
    fireEvent.click(screen.getByRole("button", { name: "Unlock kiosk" }));
    expect(await screen.findByTestId("kiosk-topology", undefined, SLOW_WAIT)).toBeInTheDocument(); // the kiosk topology's first render
    expect(state.session).toBeNull(); // unlocking ended the admin session in this browser
  });

  it("draws the servers from the kiosk snapshot at once, while the live socket has not opened yet", async () => {
    stubServer(null, { enabled: true, unlocked: true });
    const served = globalThis.fetch;
    const gpuNode2 = { id: 1, name: "gpu-node-2", provider_type: "ollama", status: "ONLINE", latency_ms: 7, wol_enabled: false, last_checked_at: null };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
        String(input).endsWith("/api/kiosk/topology")
          ? new Response(JSON.stringify({ ...KIOSK_DATA, backends: [gpuNode2] }), { status: 200, headers: { "Content-Type": "application/json" } })
          : served(input, init),
      ),
    );
    renderAt("/kioskTopology");
    expect(await screen.findByTestId("backend-node-1", undefined, SLOW_WAIT)).toHaveTextContent("gpu-node-2"); // the kiosk topology's first render
    expect(screen.getByText("reconnecting…")).toBeInTheDocument(); // no socket frame has arrived
  });

  it("shows the gateway host's CPU and memory under the clock only when the admin allows it", async () => {
    stubServer(null, { enabled: true, unlocked: true });
    const served = globalThis.fetch;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
        String(input).endsWith("/api/kiosk/topology")
          ? new Response(JSON.stringify({ ...KIOSK_DATA, show_hardware: true }), { status: 200, headers: { "Content-Type": "application/json" } })
          : served(input, init),
      ),
    );
    renderAt("/kioskTopology");
    const widget = await screen.findByTestId("kiosk-hardware", undefined, SLOW_WAIT); // the kiosk topology's first render
    expect(widget).toHaveTextContent("CPU —"); // no reading yet
    expect(screen.getByTestId("gateway-hardware")).toBeInTheDocument();
    const socket = FakeSocket.instances[FakeSocket.instances.length - 1];
    act(() => {
      socket.onopen?.();
      socket.onmessage?.({ data: JSON.stringify({ type: "HARDWARE", ts: 1, cpu_percent: 42, cpu_count: 4, memory_percent: 63.4, memory_used_bytes: 1, memory_total_bytes: 2 }) } as MessageEvent);
    });
    await waitFor(() => expect(widget).toHaveTextContent("CPU 42%"));
    expect(widget).toHaveTextContent("MEM 63%");
  });

  it("shows no hardware metrics on the kiosk by default", async () => {
    stubServer(null, { enabled: true, unlocked: true });
    renderAt("/kioskTopology");
    expect(await screen.findByTestId("kiosk-topology")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Homelab")).toBeInTheDocument());
    expect(screen.queryByTestId("kiosk-hardware")).toBeNull();
    expect(screen.queryByTestId("gateway-hardware")).toBeNull();
  });

  it("goes back to the passcode screen when the kiosk session is no longer valid", async () => {
    const { state } = stubServer(null, { enabled: true, unlocked: true });
    renderAt("/kioskTopology");
    expect(await screen.findByTestId("kiosk-topology")).toBeInTheDocument();
    state.unlocked = false; // e.g. a new passcode was generated or the token expired
    const sockets = FakeSocket.instances;
    act(() => sockets[sockets.length - 1].onopen?.());
    act(() => sockets[sockets.length - 1].onclose?.());
    expect(await screen.findByLabelText("Kiosk passcode")).toBeInTheDocument();
  });
});

describe("/kioskTopology inside a dashboard frame (Home Assistant)", () => {
  it("is all a frame ever shows: leaving the kiosk locks it and comes back to the keypad, never the admin UI", async () => {
    frame.framed = true;
    // the worst case: an admin is signed in in the browser that shows the dashboard
    const { calls } = stubServer({ id: 1, username: "admin", role: "admin" }, { enabled: true, unlocked: true });
    const { unmount } = renderAt("/kioskTopology");
    expect(await screen.findByTestId("kiosk-topology")).toBeInTheDocument();
    fireEvent.mouseMove(window);
    fireEvent.click(screen.getByRole("button", { name: "Lock / Exit Kiosk" }));
    expect(await screen.findByLabelText("Kiosk passcode")).toBeInTheDocument(); // not "Sign in to RMT"
    expect(calls.some((u) => u.endsWith("/api/auth/kiosk-logout"))).toBe(true);
    expect(screen.queryByText("Sign in to RMT")).toBeNull();
    unmount();

    for (const path of ["/", "/settings", "/login", "/nowhere"]) {
      const { unmount: close } = renderAt(path);
      expect(await screen.findByLabelText("Kiosk passcode")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Log out" })).toBeNull();
      expect(screen.queryByText("Sign in to RMT")).toBeNull();
      close();
    }
    expect(calls.some((u) => u.includes("/api/admin/"))).toBe(false); // no admin page ever mounted
  });

  it("leaves a page that is not framed alone", async () => {
    stubServer({ id: 1, username: "admin", role: "admin" }, { enabled: true });
    renderAt("/");
    expect(await screen.findByRole("button", { name: "Log out" })).toBeInTheDocument();
  });
});

describe("Show Hardware Metrics (dashboard toolbar)", () => {
  beforeEach(() => {
    window.localStorage.removeItem("rmt-topology-hardware");
    page.realDashboard = true;
  });

  it("is on by default, shows the live reading on the gateway card and remembers when it is switched off", async () => {
    stubServer({ id: 1, username: "admin", role: "admin" });
    renderAt("/");
    const toggle = await screen.findByRole("switch", { name: "Show Hardware Metrics" }, SLOW_WAIT); // the real dashboard's first render
    expect(toggle).toHaveAttribute("aria-checked", "true");
    const socket = FakeSocket.instances[FakeSocket.instances.length - 1];
    act(() => {
      socket.onopen?.();
      socket.onmessage?.({ data: JSON.stringify({ type: "HARDWARE", ts: 1, cpu_percent: 17, cpu_count: 12, memory_percent: 55, memory_used_bytes: 8 * 1024 ** 3, memory_total_bytes: 16 * 1024 ** 3 }) } as MessageEvent);
    });
    await waitFor(() => expect(screen.getByTestId("gateway-cpu")).toHaveTextContent("17%"));
    expect(screen.getByTestId("gateway-memory")).toHaveTextContent("8.0 GB / 16.0 GB");
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.queryByTestId("gateway-hardware")).toBeNull());
    expect(window.localStorage.getItem("rmt-topology-hardware")).toBe("0");
  });
});
