import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendModal, baseUrlPathWarning, capabilityStepProblems, connectionProblems, EMPTY } from "@/components/BackendModal";
import type { Backend } from "@/lib/api";

const existing: Backend = {
  id: 7, name: "ollama-box", provider_type: "ollama", base_url: "http://10.0.0.5:11434", health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 3,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
/** Fetch calls other than the Models section's discovery (test-config). */
const saves = (mock: ReturnType<typeof vi.fn>) => mock.mock.calls.filter(([input]) => !String(input).endsWith("/test-config"));
const discovered = () => json({ ok: true, status: "ONLINE", latency_ms: 3, detail: "Connected", discovered_models: [] });
/** The focus moves after the step renders (a zero-delay timer). */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 5)));

afterEach(() => vi.unstubAllGlobals());

describe("Add backend: two steps", () => {
  it("shows a step indicator and only step 1's fields, then step 2 after Next", async () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    const steps = screen.getByTestId("backend-steps");
    expect(within(steps).getByRole("button", { name: /Connection/ })).toHaveAttribute("aria-current", "step");
    expect(within(steps).getByRole("button", { name: /Capabilities & models/ })).not.toHaveAttribute("aria-current");
    expect(within(steps).getByRole("button", { name: /Capabilities & models/ })).toBeDisabled(); // going on is Next
    for (const label of ["Name", "Base URL", "Health check path", /^API key/, "Max Concurrent Requests (optional)"]) expect(screen.getByLabelText(label)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Supports Wake-on-LAN" })).toBeInTheDocument();
    expect(screen.queryByTestId("capabilities")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add backend" })).toBeNull(); // Save only on the last step
    await settle();
    expect(screen.getByLabelText("Name")).toHaveFocus();

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gpu" } });
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://gpu.lan:8080" } });
    fireEvent.click(screen.getByRole("button", { name: /^Next/ }));
    expect(within(steps).getByRole("button", { name: /Capabilities & models/ })).toHaveAttribute("aria-current", "step");
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
    expect(screen.queryByLabelText("Base URL")).toBeNull();
    expect(screen.getByRole("button", { name: "Add backend" })).toBeInTheDocument();
    await settle();
    expect(screen.getByLabelText("Chat")).toHaveFocus(); // the first capability that can be ticked

    // Back keeps what was typed
    fireEvent.click(screen.getByRole("button", { name: /Back/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("gpu");
    expect(screen.getByLabelText("Base URL")).toHaveValue("http://gpu.lan:8080");
  });

  it("blocks Next only on step 1's own problems", () => {
    // step 2 has a problem (no capability at all), step 1 has none: Next goes on
    const form = { ...EMPTY, name: "gpu", base_url: "http://gpu.lan:8080", capabilities: [] };
    expect(connectionProblems(form)).toEqual([]);
    expect(capabilityStepProblems(form).length).toBeGreaterThan(0);
    expect(connectionProblems({ ...form, name: "" })).toEqual(["Name is required."]);

    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /^Next/ }));
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Name is required.");
    expect(alert).toHaveTextContent("Base URL must start with http:// or https://.");
    expect(screen.queryByTestId("capabilities")).toBeNull(); // still on step 1
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gpu" } });
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://gpu.lan:8080" } });
    fireEvent.click(screen.getByRole("button", { name: /^Next/ }));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
    // step 2's own problem shows on step 2 when saving
    for (const label of ["Chat", "Completions", "Embeddings"]) fireEvent.click(screen.getByLabelText(label));
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Pick at least one capability");
  });

  it("goes on with Enter on step 1 and saves from step 2", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => (String(input).endsWith("/test-config") ? discovered() : json({ ...JSON.parse(String(init?.body)), id: 1 }, 201)));
    vi.stubGlobal("fetch", fetchMock);
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={onSaved} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gpu" } });
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://gpu.lan:8080" } });
    fireEvent.submit(screen.getByLabelText("Name").closest("form")!);
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
    expect(saves(fetchMock)).toHaveLength(0); // Enter on step 1 is Next, never a save
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(saves(fetchMock)[0][1]?.body))).toMatchObject({ name: "gpu", base_url: "http://gpu.lan:8080", capabilities: null });
  });
});

describe("Edit backend: both steps as tabs", () => {
  it("reaches either step directly and can save from both", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => (String(input).endsWith("/test-config") ? discovered() : json({ ...existing, ...JSON.parse(String(init?.body)) })));
    vi.stubGlobal("fetch", fetchMock);
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={existing} onSaved={onSaved} />);
    const tabs = screen.getByRole("tablist", { name: "Backend settings" });
    const [connection, capabilities] = within(tabs).getAllByRole("tab");
    expect(connection).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", connection.id);
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument();
    fireEvent.click(capabilities);
    expect(capabilities).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Next/ })).toBeNull();
    // arrow keys move between the tabs
    fireEvent.keyDown(capabilities, { key: "ArrowLeft" });
    expect(connection).toHaveAttribute("aria-selected", "true");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(saves(fetchMock)[0][1]?.body))).toMatchObject({ name: "renamed" });
  });

  it("jumps to the step with a problem when saving from the other one", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={existing} onSaved={() => {}} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: " " } });
    fireEvent.click(screen.getByRole("tab", { name: "Capabilities & models" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("tab", { name: "Connection" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("Name is required.");
  });
});

describe("Base URL with a path RMT adds itself", () => {
  it("warns (never blocks) about /v1, /api, /synthesize, /inference and friends", () => {
    for (const url of ["http://box:8080/v1", "http://box:8080/v1/", "http://box:11434/api", "http://piper:5000/synthesize", "http://whisper:8080/inference", "https://generativelanguage.googleapis.com/v1beta"]) {
      expect(baseUrlPathWarning(url)).toMatch(/enter the server's root address/);
    }
    expect(baseUrlPathWarning("http://box:8080/v1")).toContain("e.g. http://box:8080");
    for (const url of ["http://box:8080", "http://box:8080/", "https://proxy.lan/ollama", "not a url", ""]) expect(baseUrlPathWarning(url)).toBe("");
    expect(connectionProblems({ ...EMPTY, name: "x", base_url: "http://box:8080/v1" })).toEqual([]);
  });

  it("shows the warning under the field and still lets the admin go on", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    expect(screen.queryByTestId("base-url-warning")).toBeNull();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "piper" } });
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://piper.lan:5000/synthesize" } });
    expect(screen.getByTestId("base-url-warning")).toHaveTextContent("RMT adds /synthesize");
    fireEvent.click(screen.getByRole("button", { name: /^Next/ }));
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
  });
});
