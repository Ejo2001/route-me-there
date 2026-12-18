import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendModal } from "@/components/BackendModal";
import { cleanModelRows, customModelProblems, duplicateRows } from "@/components/BackendModels";
import type { Backend, BackendTestConfigResult } from "@/lib/api";
import { fillConnection, showCapabilities, showConnection } from "@/test/backend-modal-helpers";
import { SLOW_TEST } from "@/test/timeouts";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const online = (models: string[], extra: Partial<BackendTestConfigResult> = {}): BackendTestConfigResult => ({ ok: true, status: "ONLINE", latency_ms: 4, detail: "Connected", discovered_models: models, ...extra });
const saved: Backend = {
  id: 9, name: "piper-box", provider_type: "piper", base_url: "http://piper.lan:5000", health_check_path: "/health", status: "ONLINE", last_latency_ms: 3,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["en_US-lessac-medium"], models_synced_at: null,
  has_api_key: true, has_webhook_token: false, created_at: "", updated_at: "",
};

/** fetch stub: test-config answers with `discovery` (a function of the request body), saves echo what was sent. */
function stub(discovery: (body: Record<string, unknown>) => Response | Promise<Response>) {
  const calls: Array<Record<string, unknown>> = [];
  const savesMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => json({ ...saved, ...JSON.parse(String(init?.body)) }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).endsWith("/test-config")) return savesMock(input, init);
      const body = JSON.parse(String(init?.body));
      calls.push(body);
      return discovery(body);
    }),
  );
  return { calls, savesMock };
}
const state = () => screen.getByTestId("models-state");
const listed = () => within(screen.getByRole("list", { name: "Discovered models" })).getAllByRole("listitem").map((li) => li.textContent);

afterEach(() => vi.unstubAllGlobals());

describe("the Capabilities & models tab: the models the server reports", () => {
  // slow: the backend dialog's first render in this file, through a model probe (see timeouts.ts)
  it("asks an unsaved server with the Connection tab's settings when the tab opens, and labels what each name is", async () => {
    let answer!: (r: Response) => void;
    const { calls } = stub(() => new Promise<Response>((resolve) => (answer = resolve)));
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Provider" }), { key: "p" });
    fireEvent.click(screen.getByRole("option", { name: "Piper (text to speech)" }));
    fireEvent.change(screen.getByLabelText(/^API key/), { target: { value: "sk-typed" } });
    fillConnection();
    showCapabilities();
    expect(state()).toHaveTextContent("Asking the server for its models…"); // loading
    expect(calls).toEqual([{ provider: "piper", base_url: "http://server.lan:8080", health_check_path: "/health", health_check_path_custom: false, api_key: "sk-typed", backend_id: null }]);
    answer(json(online(["en_US-lessac-medium", "de_DE-thorsten-high"])));
    await waitFor(() => expect(listed()).toEqual(["en_US-lessac-mediumvoice", "de_DE-thorsten-highvoice"]));
    expect(screen.getAllByTestId("model-kind").map((t) => t.textContent)).toEqual(["voice", "voice"]);
  }, SLOW_TEST);

  it("asks once per set of settings: Refresh asks again, a changed address on the Connection tab too", async () => {
    const { calls } = stub(() => json(online(["m1"])));
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    expect(calls).toHaveLength(0); // nothing is asked until the tab opens
    fillConnection();
    showCapabilities();
    await waitFor(() => expect(listed()).toEqual(["m1model"]));
    showConnection();
    showCapabilities();
    expect(calls).toHaveLength(1); // same settings: the answer is kept
    fireEvent.click(screen.getByRole("button", { name: "Refresh models" }));
    await waitFor(() => expect(calls).toHaveLength(2));
    showConnection();
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://other.lan:8080" } });
    showCapabilities();
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2]).toMatchObject({ base_url: "http://other.lan:8080" });
  });

  it("says when the server cannot be reached (save anyway), and shows a saved server's last list meanwhile", async () => {
    stub(() => json({ ok: false, status: "OFFLINE", latency_ms: null, detail: "ConnectError: connection refused", discovered_models: [] }));
    render(<BackendModal open onOpenChange={() => {}} backend={saved} onSaved={() => {}} />);
    showCapabilities();
    await waitFor(() => expect(state()).toHaveTextContent("Server not reachable: save anyway; models load once it's online."));
    expect(state()).toHaveTextContent("ConnectError: connection refused");
    expect(screen.getByText("Last discovered while it was online:")).toBeInTheDocument();
    expect(listed()).toEqual(["en_US-lessac-mediumvoice"]);
    expect(screen.getByRole("button", { name: "Save changes" })).not.toBeDisabled();
  });

  it("says why listing failed while the server answers, and when it lists nothing", async () => {
    stub(() => json(online([], { discovery_error: "HTTP 500 from /v1/models" })));
    const { unmount } = render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    fillConnection();
    showCapabilities();
    await waitFor(() => expect(state()).toHaveTextContent("listing its models failed: HTTP 500 from /v1/models"));
    unmount();
    vi.unstubAllGlobals();
    stub(() => json(online([])));
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Provider" }), { key: "w" });
    fireEvent.click(screen.getByRole("option", { name: "whisper.cpp (speech to text)" }));
    fillConnection();
    showCapabilities();
    await waitFor(() => expect(state()).toHaveTextContent("whisper.cpp does not list its models: add the names clients ask for under Custom models below."));
    expect(screen.getByTestId("custom-models")).toBeInTheDocument(); // open by itself for whisper.cpp
  });

  it("does not ask while the Connection tab has no usable address", () => {
    const { calls } = stub(() => json(online([])));
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...saved, base_url: "piper.lan" }} onSaved={() => {}} />);
    showCapabilities();
    expect(state()).toHaveTextContent("Enter a valid Base URL on the Connection tab");
    expect(screen.getByRole("button", { name: "Refresh models" })).toBeDisabled();
    expect(calls).toHaveLength(0);
  });
});

describe("the Models section: a stored API key is used to ask only for its own address and provider", () => {
  it("reuses it while both are unchanged, never once either changed, and sends a newly typed key", async () => {
    const { calls } = stub(() => json(online(["v"])));
    render(<BackendModal open onOpenChange={() => {}} backend={saved} onSaved={() => {}} />);
    showCapabilities();
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ base_url: "http://piper.lan:5000", api_key: null, backend_id: 9 }); // the server reuses the stored key
    expect(screen.queryByText(/stored API key is not used/)).toBeNull();
    // moved address: asked without the stored key, and the dialog says so
    showConnection();
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://elsewhere.lan:5000" } });
    showCapabilities();
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1]).toMatchObject({ base_url: "http://elsewhere.lan:5000", api_key: null, backend_id: null });
    expect(state()).toHaveTextContent("The stored API key is not used to ask this server");
    // other provider, saved address: without the stored key too
    showConnection();
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://piper.lan:5000" } });
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Provider" }), { key: "v" });
    fireEvent.click(screen.getByRole("option", { name: "Voicebox" }));
    showCapabilities();
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2]).toMatchObject({ provider: "voicebox", base_url: "http://piper.lan:5000", backend_id: null });
    // a key typed again goes along wherever it is pointed
    showConnection();
    fireEvent.change(screen.getByLabelText(/^API key/), { target: { value: "sk-new" } });
    showCapabilities();
    await waitFor(() => expect(calls).toHaveLength(4));
    expect(calls[3]).toMatchObject({ api_key: "sk-new", backend_id: null });
  });
});

describe("the Capabilities & models tab: custom models", () => {
  it("cleans, checks and flags the rows", () => {
    expect(cleanModelRows([" a ", "", "b", "a", "  "])).toEqual(["a", "b"]);
    expect(duplicateRows(["a", "b", " a"])).toEqual(new Set(["a"]));
    expect(customModelProblems(["x".repeat(256)])).toEqual(["Custom model names may be at most 255 characters."]);
    expect(customModelProblems(Array.from({ length: 201 }, (_, i) => `m${i}`))).toEqual(["At most 200 custom models can be listed."]);
    expect(customModelProblems(["ok"])).toEqual([]);
  });

  it("is folded at first, adds and removes one name per row, and saves them as the server's manual models", async () => {
    const { savesMock } = stub(() => json(online(["en_US-lessac-medium"])));
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={saved} onSaved={onSaved} />);
    showCapabilities();
    const toggle = screen.getByRole("button", { name: /Custom models/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveTextContent("(0)");
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: "Add model" }));
    await waitFor(() => expect(screen.getByLabelText("Custom model 1")).toHaveFocus());
    fireEvent.change(screen.getByLabelText("Custom model 1"), { target: { value: "tts-1" } });
    fireEvent.keyDown(screen.getByLabelText("Custom model 1"), { key: "Enter" }); // the next row, never a submit
    await waitFor(() => expect(screen.getByLabelText("Custom model 2")).toHaveFocus());
    fireEvent.change(screen.getByLabelText("Custom model 2"), { target: { value: "tts-1" } });
    expect(screen.getByText("Listed more than once (saved once): tts-1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add model" }));
    fireEvent.change(screen.getByLabelText("Custom model 3"), { target: { value: "alloy" } });
    fireEvent.click(screen.getByRole("button", { name: "Remove alloy" }));
    expect(screen.queryByLabelText("Custom model 3")).toBeNull();
    expect(toggle).toHaveTextContent("(1)");
    expect(savesMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(savesMock.mock.calls[0][1]?.body))).toMatchObject({ manual_models: ["tts-1"] });
  });

  it("refuses a name longer than the API allows, at that row", async () => {
    stub(() => json(online([])));
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...saved, manual_models: ["x".repeat(300)] }} onSaved={() => {}} />);
    showCapabilities();
    expect(screen.getByTestId("custom-models")).toBeInTheDocument(); // open: it has names
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Custom model names may be at most 255 characters.");
    expect(screen.getByTestId("backend-tab-problem-1")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Custom model 1")).toHaveFocus());
  });
});
