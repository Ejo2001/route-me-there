import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendModal, baseUrlPathWarning, capabilityTabProblems, connectionProblems, EMPTY } from "@/components/BackendModal";
import type { Backend } from "@/lib/api";
import type { ProviderMatrix } from "@/lib/providers";
import { fillConnection, showCapabilities, showConnection } from "@/test/backend-modal-helpers";
import providerMatrix from "@/test/fixtures/provider-matrix.json";
import { SLOW_TEST } from "@/test/timeouts";

const existing: Backend = {
  id: 7, name: "ollama-box", provider_type: "ollama", base_url: "http://10.0.0.5:11434", health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: 3,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
/** fetch stub: the Models section's discovery (test-config) answers with no models, a save echoes what was sent. */
function stubFetch(saved: Partial<Backend> = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
    String(input).endsWith("/test-config") ? json({ ok: true, status: "ONLINE", latency_ms: 3, detail: "Connected", discovered_models: [] }) : json({ id: 1, ...saved, ...JSON.parse(String(init?.body)) }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
type FetchMock = ReturnType<typeof stubFetch>;
/** Requests that save: everything but the Models section's discovery. */
const saves = (mock: FetchMock) => mock.mock.calls.filter(([input]) => !String(input).endsWith("/test-config"));
const discoveries = (mock: FetchMock) => mock.mock.calls.filter(([input]) => String(input).endsWith("/test-config"));
/** The focus moves after the tab renders (a zero-delay timer). */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 5)));
const connectionTab = () => screen.getByRole("tab", { name: /^Connection/ });
const capabilitiesTab = () => screen.getByRole("tab", { name: /^Capabilities & models/ });
/** The marker a tab gets when a save finds something to fix on it. */
const marker = (tab: 0 | 1) => screen.queryByTestId(`backend-tab-problem-${tab}`);
function renderNew() {
  const onSaved = vi.fn();
  render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={onSaved} />);
  return onSaved;
}
/** Enter in a field, as a browser handles it: a field whose keydown is not taken submits through the form's submit button. */
async function pressEnter(user: ReturnType<typeof userEvent.setup>, field: HTMLElement) {
  field.focus();
  await user.keyboard("{Enter}");
}

afterEach(() => vi.unstubAllGlobals());

describe("Add backend: the tabs of Edit backend", () => {
  // slow: the backend dialog's first render in this file, both tabs (see timeouts.ts)
  it("shows both tabs, each reachable at once, with Add backend and Cancel and no Next or Back", async () => {
    stubFetch();
    renderNew();
    const [connection, capabilities] = within(screen.getByRole("tablist", { name: "Backend settings" })).getAllByRole("tab");
    expect(connection).toHaveTextContent("Connection");
    expect(connection).toHaveAttribute("aria-selected", "true");
    expect(capabilities).toBeEnabled();
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", connection.id);
    for (const label of ["Name", "Base URL", "Health check path", /^API key/, "Max Concurrent Requests (optional)"]) expect(screen.getByLabelText(label)).toBeInTheDocument();
    expect(screen.queryByTestId("capabilities")).toBeNull();
    expect(screen.getByRole("button", { name: "Add backend" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Next/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Back/ })).toBeNull();
    await settle();
    expect(screen.getByLabelText("Name")).toHaveFocus();

    fillConnection("gpu", "http://gpu.lan:8080");
    fireEvent.click(capabilities);
    expect(capabilities).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
    expect(screen.queryByLabelText("Base URL")).toBeNull();
    expect(screen.getByRole("button", { name: "Add backend" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    await settle();
    expect(screen.getByLabelText("Chat")).toHaveFocus(); // the first capability that can be ticked

    // arrow keys move between the tabs; what was typed stays
    fireEvent.keyDown(capabilities, { key: "ArrowLeft" });
    expect(connection).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText("Name")).toHaveValue("gpu");
    expect(screen.getByLabelText("Base URL")).toHaveValue("http://gpu.lan:8080");
  }, SLOW_TEST);

  // slow: the whole backend dialog, every way of switching tabs (see timeouts.ts)
  it("never creates the server when a tab is clicked or switched with the arrow keys, valid or not", async () => {
    const fetchMock = stubFetch();
    const onSaved = renderNew();
    const switchAround = () => {
      for (let i = 0; i < 3; i++) {
        fireEvent.click(capabilitiesTab());
        fireEvent.click(connectionTab());
        fireEvent.keyDown(connectionTab(), { key: "ArrowRight" });
        fireEvent.keyDown(capabilitiesTab(), { key: "ArrowLeft" });
      }
    };
    switchAround(); // no name, no address
    fillConnection();
    switchAround(); // a server that could be saved
    await settle();
    expect(saves(fetchMock)).toHaveLength(0);
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull(); // nor checked: switching tabs is no save
  }, SLOW_TEST);

  it("has one submit button, the primary one, the same element on both tabs", () => {
    // A button React re-renders from type="button" to type="submit" during its own click (the old Next turning into
    // Add backend) submits the form in a browser, where the flip lands before the click's default action. jsdom's
    // act()-wrapped events never show that, so the structure is checked: nothing but the primary button can submit.
    stubFetch();
    renderNew();
    const primary = screen.getByRole("button", { name: "Add backend" });
    const form = primary.closest("form")!;
    const submitButtons = () => Array.from(form.querySelectorAll("button")).filter((b) => b.type === "submit");
    for (const tab of screen.getAllByRole("tab")) expect(tab).toHaveAttribute("type", "button");
    expect(submitButtons()).toEqual([primary]);
    fireEvent.click(screen.getByRole("switch", { name: "Supports Wake-on-LAN" }));
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    expect(submitButtons()).toEqual([primary]);
    fillConnection();
    showCapabilities();
    fireEvent.click(screen.getByRole("button", { name: /Custom models/ }));
    fireEvent.click(screen.getByRole("button", { name: "Add model" }));
    expect(screen.getByRole("button", { name: "Add backend" })).toBe(primary);
    expect(submitButtons()).toEqual([primary]);
  });

  // slow: the whole backend dialog, Enter in every field (see timeouts.ts)
  it("never creates it with Enter in any field while the form is invalid, and always checks it", async () => {
    const fetchMock = stubFetch();
    const onSaved = renderNew();
    const user = userEvent.setup();
    // Wake-on-LAN on with Advanced open, so every field of the tab is there
    fireEvent.click(screen.getByRole("switch", { name: "Supports Wake-on-LAN" }));
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    const fields = ["Name", "Base URL", /^API key/, "Max Concurrent Requests (optional)", "MAC address", "Broadcast IP", "UDP port", "Webhook / relay URL (Kubernetes-friendly, optional)", "Webhook bearer token", "Wake timeout (s)", "Sleep-safe check (s)"];
    for (const label of fields) {
      await pressEnter(user, screen.getByLabelText(label));
      expect(screen.getByRole("alert")).toHaveTextContent("Name is required."); // checked, never skipped
      await waitFor(() => expect(screen.getByLabelText("Name")).toHaveFocus()); // at the field to fix
    }
    expect(marker(0)).toBeInTheDocument();
    // the provider picker takes Enter itself (it opens, then picks)
    await pressEnter(user, screen.getByRole("combobox", { name: "Provider" }));
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("listbox")).toBeNull();

    // the other tab: Enter on a capability submits like any field and leads back to the problem
    showCapabilities();
    await pressEnter(user, screen.getByLabelText("Chat"));
    expect(connectionTab()).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveFocus());
    // Enter in a custom model row adds the next row
    showCapabilities();
    await settle(); // the tab has focused its first field
    fireEvent.click(screen.getByRole("button", { name: /Custom models/ }));
    fireEvent.click(screen.getByRole("button", { name: "Add model" }));
    await pressEnter(user, screen.getByLabelText("Custom model 1"));
    expect(screen.getByLabelText("Custom model 2")).toBeInTheDocument();
    expect(capabilitiesTab()).toHaveAttribute("aria-selected", "true");

    expect(saves(fetchMock)).toHaveLength(0);
    expect(onSaved).not.toHaveBeenCalled();
  }, SLOW_TEST);

  it("creates it with Enter only once both tabs are valid, going to the tab with the problem first", async () => {
    const fetchMock = stubFetch();
    const onSaved = renderNew();
    const user = userEvent.setup();
    fillConnection("gpu", "http://gpu.lan:8080");
    showCapabilities();
    for (const label of ["Chat", "Completions", "Embeddings"]) fireEvent.click(screen.getByLabelText(label)); // nothing ticked
    showConnection();
    await pressEnter(user, screen.getByLabelText("Base URL"));
    expect(capabilitiesTab()).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(screen.getByLabelText("Chat")).toHaveFocus());
    expect(screen.getByRole("alert")).toHaveTextContent("Pick at least one capability");
    expect(marker(1)).toBeInTheDocument();
    expect(marker(0)).toBeNull();
    expect(saves(fetchMock)).toHaveLength(0);

    fireEvent.click(screen.getByLabelText("Chat"));
    expect(screen.queryByRole("alert")).toBeNull(); // the list and the marker follow the fix
    expect(marker(1)).toBeNull();
    showConnection();
    await pressEnter(user, screen.getByLabelText("Base URL"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(saves(fetchMock)).toHaveLength(1);
    expect(JSON.parse(String(saves(fetchMock)[0][1]?.body))).toMatchObject({ name: "gpu", base_url: "http://gpu.lan:8080", capabilities: ["chat"] });
  });

  it("creates it with the primary button from the Connection tab alone: the provider's default capabilities, no model discovery", async () => {
    const fetchMock = stubFetch();
    const onSaved = renderNew();
    fillConnection("gpu", "http://gpu.lan:8080");
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(discoveries(fetchMock)).toHaveLength(0); // models are asked for when their tab opens, never before
    expect(saves(fetchMock)).toHaveLength(1);
    const [input, init] = saves(fetchMock)[0];
    expect(String(input)).toBe("/api/admin/backends");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toMatchObject({ name: "gpu", base_url: "http://gpu.lan:8080", provider_type: "llamacpp", capabilities: null, manual_models: null });
  });

  it("asks for the models when the Capabilities & models tab opens and saves what is ticked there", async () => {
    const fetchMock = stubFetch();
    const onSaved = renderNew();
    fillConnection("gpu", "http://gpu.lan:8080");
    expect(discoveries(fetchMock)).toHaveLength(0);
    showCapabilities();
    await waitFor(() => expect(discoveries(fetchMock)).toHaveLength(1));
    fireEvent.click(screen.getByLabelText("Embeddings"));
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saves(fetchMock)).toHaveLength(1);
    expect(JSON.parse(String(saves(fetchMock)[0][1]?.body))).toMatchObject({ name: "gpu", capabilities: ["chat", "completions"] });
  });

  it("jumps to the first tab with a problem, focuses the field to fix and marks every tab that has one", async () => {
    stubFetch();
    renderNew();
    showCapabilities();
    for (const label of ["Chat", "Completions", "Embeddings"]) fireEvent.click(screen.getByLabelText(label));
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    expect(connectionTab()).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveFocus());
    expect(marker(0)).toBeInTheDocument();
    expect(marker(1)).toBeInTheDocument();
    expect(connectionTab()).toHaveAccessibleName("Connection (needs fixing)");
    const alert = screen.getByRole("alert");
    for (const problem of ["Name is required.", "Base URL must start with http:// or https://.", "Pick at least one capability"]) expect(alert).toHaveTextContent(problem);

    // what is fixed drops out at once
    fillConnection();
    expect(marker(0)).toBeNull();
    expect(connectionTab()).toHaveAccessibleName("Connection");
    expect(marker(1)).toBeInTheDocument();
    expect(screen.getByRole("alert")).not.toHaveTextContent("Name is required.");
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    expect(capabilitiesTab()).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(screen.getByLabelText("Chat")).toHaveFocus());
  });

  it("focuses the first field to fix on its tab, opening Wake-on-LAN's Advanced for one inside it", async () => {
    stubFetch();
    renderNew();
    fillConnection();
    fireEvent.change(screen.getByLabelText("Max Concurrent Requests (optional)"), { target: { value: "lots" } });
    showCapabilities();
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    expect(connectionTab()).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(screen.getByLabelText("Max Concurrent Requests (optional)")).toHaveFocus());

    fireEvent.change(screen.getByLabelText("Max Concurrent Requests (optional)"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("switch", { name: "Supports Wake-on-LAN" }));
    const advanced = screen.getByRole("button", { name: "Advanced" });
    fireEvent.click(advanced);
    fireEvent.change(screen.getByLabelText("MAC address"), { target: { value: "nope" } });
    fireEvent.click(advanced);
    expect(screen.queryByLabelText("MAC address")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    await waitFor(() => expect(screen.getByLabelText("MAC address")).toHaveFocus());
    expect(screen.getByRole("alert")).toHaveTextContent("MAC address must look like AA:BB:CC:DD:EE:FF.");
  });

  it("lists each tab's problems with the field to fix", () => {
    const valid = { ...EMPTY, name: "gpu", base_url: "http://gpu.lan:8080" };
    expect(connectionProblems(valid)).toEqual([]);
    expect(connectionProblems(EMPTY).map((p) => p.field)).toEqual(["b-name", "b-url"]);
    const wol = { ...valid, max_concurrent: "-1", wol_enabled: true, mac_address: "zz", wol_port: "0", wol_timeout_seconds: "0", wol_check_interval_seconds: "1" };
    expect(connectionProblems(wol).map((p) => p.field)).toEqual(["b-concurrency", "b-mac", "b-port", "b-timeout", "b-interval"]);

    const matrix = providerMatrix as ProviderMatrix;
    expect(capabilityTabProblems(valid, matrix)).toEqual([]);
    expect(capabilityTabProblems({ ...valid, capabilities: [] }, matrix)).toEqual([{ field: "b-cap-chat", message: "Pick at least one capability (disable the server to stop sending it requests)." }]);
    // the first capability that can be ticked: Piper serves text to speech only
    expect(capabilityTabProblems({ ...valid, provider_type: "piper", capabilities: [] }, matrix)[0].field).toBe("b-cap-tts");
    expect(capabilityTabProblems({ ...valid, manual_models: ["ok", "x".repeat(256)] }, matrix)).toEqual([{ field: "b-model-1", message: "Custom model names may be at most 255 characters." }]);
    expect(capabilityTabProblems({ ...valid, manual_models: Array.from({ length: 201 }, (_, i) => `m${i}`) }, matrix)[0].field).toBe("b-custom-models-toggle");
  });
});

describe("Edit backend: unchanged", () => {
  it("reaches either tab directly, saves only with Save changes and from both tabs", async () => {
    const fetchMock = stubFetch(existing);
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={existing} onSaved={onSaved} />);
    const [connection, capabilities] = within(screen.getByRole("tablist", { name: "Backend settings" })).getAllByRole("tab");
    expect(connection).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", connection.id);
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add backend" })).toBeNull();
    fireEvent.click(capabilities);
    expect(capabilities).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("capabilities")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Next/ })).toBeNull();
    // arrow keys move between the tabs
    fireEvent.keyDown(capabilities, { key: "ArrowLeft" });
    expect(connection).toHaveAttribute("aria-selected", "true");
    await settle();
    expect(saves(fetchMock)).toHaveLength(0); // switching tabs saves nothing
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "renamed" } });
    fireEvent.click(capabilities);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saves(fetchMock)).toHaveLength(1);
    const [input, init] = saves(fetchMock)[0];
    expect(String(input)).toBe("/api/admin/backends/7");
    expect(init?.method).toBe("PUT");
    expect(JSON.parse(String(init?.body))).toMatchObject({ name: "renamed" });
  });

  it("saves with Enter in a field", async () => {
    const fetchMock = stubFetch(existing);
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={existing} onSaved={onSaved} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "renamed" } });
    await pressEnter(userEvent.setup(), screen.getByLabelText("Name"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(JSON.parse(String(saves(fetchMock)[0][1]?.body))).toMatchObject({ name: "renamed" });
  });

  it("jumps to the tab with a problem when saving from the other one", async () => {
    stubFetch(existing);
    render(<BackendModal open onOpenChange={() => {}} backend={existing} onSaved={() => {}} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: " " } });
    fireEvent.click(capabilitiesTab());
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(connectionTab()).toHaveAttribute("aria-selected", "true");
    expect(marker(0)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Name is required.");
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveFocus());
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

  it("shows the warning under the field and still saves the address as typed", async () => {
    const fetchMock = stubFetch();
    const onSaved = renderNew();
    expect(screen.queryByTestId("base-url-warning")).toBeNull();
    fillConnection("piper", "http://piper.lan:5000/synthesize");
    expect(screen.getByTestId("base-url-warning")).toHaveTextContent("RMT adds /synthesize");
    fireEvent.click(screen.getByRole("button", { name: "Add backend" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(saves(fetchMock)[0][1]?.body))).toMatchObject({ base_url: "http://piper.lan:5000/synthesize" });
  });
});
