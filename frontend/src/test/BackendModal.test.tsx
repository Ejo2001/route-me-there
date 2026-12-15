import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendModal, concurrencyLimit, droppedSecrets, EMPTY, hasCustomWol, healthPathLocked, validateBackend } from "@/components/BackendModal";
import type { Backend } from "@/lib/api";

const existing: Backend = {
  id: 7, name: "ollama-box", provider_type: "ollama", base_url: "http://10.0.0.5:11434", health_check_path: "/api/tags", status: "OFFLINE", last_latency_ms: null,
  last_checked_at: null, wol_enabled: true, mac_address: "AA:BB:CC:DD:EE:FF", broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};

describe("health path locking", () => {
  it("is locked to the provider default and open for the custom provider", () => {
    expect(healthPathLocked("llamacpp", false)).toBe(true);
    expect(healthPathLocked("anthropic", false)).toBe(true);
    expect(healthPathLocked("openai_compat", false)).toBe(false);
    expect(healthPathLocked("vllm", true)).toBe(false);
  });

  it("locks the health path input to the provider default and shows the WoL tip", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={existing} onSaved={() => {}} />);
    const input = screen.getByLabelText("Health check path") as HTMLInputElement;
    expect(input).toBeDisabled();
    expect(input.value).toBe("/api/tags");
    expect(screen.getByRole("note")).toHaveTextContent("ethtool -s <nic> wol g");
    // the toggle states a capability of the server; rules and auto-routing decide when it is woken
    expect(screen.getByRole("switch", { name: "Supports Wake-on-LAN" })).toBeChecked();
    expect(screen.getByText("This server can be woken remotely via Magic Packet (UDP) or webhook when sleeping.")).toBeInTheDocument();
    expect(screen.queryByText("Wake this server when a request arrives while it sleeps.")).toBeNull();
    // custom tuning lives behind "Advanced"
    expect(screen.queryByLabelText("Sleep-safe check (s)")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    expect(screen.getByLabelText("Sleep-safe check (s)")).toHaveValue("60");
    expect(screen.getByRole("button", { name: "Override default health path" })).toHaveTextContent("Provider default");
    expect(screen.queryByText("Preset")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Override default health path" }));
    expect(screen.getByLabelText("Health check path")).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "Restore default health path" })).toHaveTextContent("Custom");
    fireEvent.click(screen.getByRole("button", { name: "Restore default health path" }));
    expect(screen.getByLabelText("Health check path")).toBeDisabled();
  });

  it("starts with llama.cpp's defaults and an editable path only for Custom", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    const input = screen.getByLabelText("Health check path") as HTMLInputElement;
    expect(input.value).toBe("/health");
    expect(input).toBeDisabled();
    expect(screen.queryByRole("note")).toBeNull(); // WoL off by default -> no tip
  });
});


describe("Add backend server", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("starts with an EMPTY Base URL (placeholder only) and never pre-fills a random LAN IP", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    const url = screen.getByLabelText("Base URL") as HTMLInputElement;
    expect(url.value).toBe("");
    expect(url.placeholder).toBe("e.g. http://localhost:8080");
    expect(url.placeholder).not.toMatch(/192\.168/);
  });

  it("tests the connection inline before saving and shows a green status pill", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      expect(String(input)).toBe("/api/admin/backends/test-config");
      expect(JSON.parse(String(init?.body))).toMatchObject({ provider: "llamacpp", base_url: "http://gpu.local:8080", health_check_path: "/health" });
      return new Response(JSON.stringify({ ok: true, status: "ONLINE", latency_ms: 14, detail: "Connected (14 ms) · 13 models discovered", discovered_models: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Test Connection" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter a Base URL");
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://gpu.local:8080" } });
    fireEvent.click(screen.getByRole("button", { name: "Test Connection" }));
    await waitFor(() => expect(screen.getByTestId("test-connection-result")).toHaveTextContent("Connected (14 ms) · 13 models discovered"));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, status: "OFFLINE", latency_ms: null, detail: "ConnectError: connection refused", discovered_models: [] }), { status: 200, headers: { "Content-Type": "application/json" } })));
    fireEvent.click(screen.getByRole("button", { name: "Test Connection" }));
    await waitFor(() => expect(screen.getByTestId("test-connection-result")).toHaveTextContent("ConnectError: connection refused"));
  });
});

describe("Wake-on-LAN: one toggle, details under Advanced", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("needs nothing but the toggle: standard magic packet on port 9, MAC detected by the server", () => {
    const form = { ...EMPTY, name: "gpu", base_url: "http://gpu.lan:8080", wol_enabled: true };
    expect(validateBackend(form)).toEqual([]);
    expect(hasCustomWol(form)).toBe(false);
    expect(hasCustomWol({ ...form, wol_port: "7" })).toBe(true);
    expect(validateBackend({ ...form, mac_address: "nope" })).toEqual(["MAC address must look like AA:BB:CC:DD:EE:FF."]);
  });

  it("keeps the custom fields collapsed until Advanced is clicked and saves the defaults", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => new Response(JSON.stringify({ ...JSON.parse(String(init?.body)), id: 1 }), { status: 201, headers: { "Content-Type": "application/json" } }));
    // step 2 asks the server for its models (test-config); only the save is checked here
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => (String(input).endsWith("/test-config") ? new Response(JSON.stringify({ ok: false, status: "OFFLINE", latency_ms: null, detail: "offline", discovered_models: [] }), { status: 200, headers: { "Content-Type": "application/json" } }) : fetchMock(input, init))));
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={onSaved} />);
    expect(screen.queryByRole("button", { name: "Advanced" })).toBeNull(); // nothing to tune while WoL is off
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gpu" } });
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://gpu.lan:8080" } });
    fireEvent.click(screen.getByRole("switch", { name: "Supports Wake-on-LAN" }));
    expect(screen.getByTestId("wol-summary")).toHaveTextContent("255.255.255.255:9");
    expect(screen.getByTestId("wol-summary")).toHaveTextContent("MAC address detected automatically");
    expect(screen.queryByLabelText("MAC address")).toBeNull();
    const advanced = screen.getByRole("button", { name: "Advanced" });
    expect(advanced).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(advanced);
    expect(advanced).toHaveAttribute("aria-expanded", "true");
    for (const label of ["MAC address", "Broadcast IP", "UDP port", "Webhook / relay URL (Kubernetes-friendly, optional)", "Wake timeout (s)", "Sleep-safe check (s)"]) expect(screen.getByLabelText(label)).toBeInTheDocument();
    fireEvent.click(advanced);
    expect(screen.queryByLabelText("MAC address")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Next/ }));
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({ wol_enabled: true, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9 });
  });

  it("opens Advanced by itself when a field in it needs fixing", () => {
    const { unmount } = render(<BackendModal open onOpenChange={() => {}} backend={{ ...existing, wol_port: 7 }} onSaved={() => {}} />);
    expect(screen.getByLabelText("UDP port")).toHaveValue("7"); // custom values are never hidden
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    expect(screen.queryByLabelText("UDP port")).toBeNull();
    unmount();
    // defaults only -> collapsed, but an invalid MAC re-opens it on submit
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...existing, mac_address: "zz" }} onSaved={() => {}} />);
    expect(screen.queryByLabelText("MAC address")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByLabelText("MAC address")).toHaveValue("zz");
    expect(screen.getByRole("alert")).toHaveTextContent("MAC address must look like");
  });
});

describe("Max Concurrent Requests", () => {
  const valid = { ...EMPTY, name: "strata", base_url: "http://10.0.0.5:8080" };

  it("accepts empty or 0 as unlimited (sent as null) and whole numbers up to 10000", () => {
    expect(validateBackend({ ...valid, max_concurrent: "" })).toEqual([]);
    expect(validateBackend({ ...valid, max_concurrent: "0" })).toEqual([]);
    expect(validateBackend({ ...valid, max_concurrent: "4" })).toEqual([]);
    for (const bad of ["-1", "1.5", "lots", "10001"]) expect(validateBackend({ ...valid, max_concurrent: bad })).toHaveLength(1);
    expect(concurrencyLimit("")).toBeNull();
    expect(concurrencyLimit("0")).toBeNull();
    expect(concurrencyLimit(" 4 ")).toBe(4);
  });
});

describe("stored secrets stay with the address they were saved for", () => {
  const keyed: Backend = { ...existing, has_api_key: true, has_webhook_token: true, wol_webhook_url: "https://relay.lan/wake" };
  const form = (over: Partial<Parameters<typeof droppedSecrets>[1]> = {}) => ({
    base_url: keyed.base_url, provider_type: keyed.provider_type, api_key: "", wol_webhook_url: "https://relay.lan/wake", wol_webhook_token: "", ...over,
  });

  it("knows which stored secret a save would drop", () => {
    expect(droppedSecrets(keyed, form())).toEqual({ apiKey: false, webhookToken: false });
    expect(droppedSecrets(keyed, form({ base_url: "http://10.0.0.5:11434/ " }))).toEqual({ apiKey: false, webhookToken: false });
    expect(droppedSecrets(keyed, form({ base_url: "http://elsewhere:11434" })).apiKey).toBe(true);
    expect(droppedSecrets(keyed, form({ provider_type: "openai_compat" })).apiKey).toBe(true);
    expect(droppedSecrets(keyed, form({ base_url: "http://elsewhere:11434", api_key: "sk-new" })).apiKey).toBe(false); // a new key goes along
    expect(droppedSecrets(keyed, form({ base_url: "http://elsewhere:11434" }), true).apiKey).toBe(false); // removed on purpose anyway
    expect(droppedSecrets({ ...keyed, has_api_key: false }, form({ base_url: "http://elsewhere:11434" })).apiKey).toBe(false);
    expect(droppedSecrets(keyed, form({ wol_webhook_url: "https://other.lan/wake" })).webhookToken).toBe(true);
    expect(droppedSecrets(keyed, form({ wol_webhook_url: "" })).webhookToken).toBe(true);
    expect(droppedSecrets(keyed, form({ wol_webhook_url: "https://other.lan/wake", wol_webhook_token: "t" })).webhookToken).toBe(false);
    expect(droppedSecrets(null, form({ base_url: "http://elsewhere:11434" }))).toEqual({ apiKey: false, webhookToken: false });
  });

  it("says so under the API key field before the change is saved", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={keyed} onSaved={() => {}} />);
    const warning = /stored key is only sent to the address and provider it was saved for/;
    expect(screen.queryByText(warning)).toBeNull();
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://elsewhere:11434" } });
    expect(screen.getByText(warning)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/^API key/), { target: { value: "sk-typed-again" } });
    expect(screen.queryByText(warning)).toBeNull();
  });
});
