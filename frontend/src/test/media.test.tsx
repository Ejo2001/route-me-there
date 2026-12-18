import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendModal, EMPTY, validateBackend } from "@/components/BackendModal";
import { showCapabilities } from "@/test/backend-modal-helpers";
import { PROVIDER_META } from "@/components/ProviderIcon";
import { TopologyGraph, type TopologyGraphProps } from "@/components/TopologyGraph";
import { allKnownModels, modelNamesOf, type Backend } from "@/lib/api";
import { initialRealtimeState, realtimeReducer, type BackendLive, type LiveEvent } from "@/lib/events";
import { modelMissingOnServer } from "@/lib/flow";
import {
  capabilitiesForSave,
  capabilitiesOf,
  capabilityBadges,
  capabilityProblems,
  capabilityReason,
  defaultCapabilities,
  endpointIcon,
  endpointLabel,
  implicitCapabilities,
  outdatedCapabilities,
  parseModelList,
  providerCapabilities,
} from "@/lib/media";
import { primeProviderMatrix, type ProviderMatrix } from "@/lib/providers";
import fixture from "@/test/fixtures/provider-matrix.json";

const M = fixture as ProviderMatrix;

const llm: Backend = {
  id: 7, name: "ollama-box", provider_type: "ollama", base_url: "http://10.0.0.5:11434", health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: null,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};
const whisper: Backend = { ...llm, id: 8, name: "whisper", provider_type: "whispercpp", base_url: "http://whisper:8080", health_check_path: "/health", discovered_models: [], capabilities: ["stt"], manual_models: ["whisper-1"] };

/** Saves answer with what was sent; the Models section's discovery (Capabilities & models tab) answers with no models. Returns the save mock. */
function saving(): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => new Response(JSON.stringify({ ...llm, ...JSON.parse(String(init?.body)) }), { status: 200, headers: { "Content-Type": "application/json" } }));
  const discovery = () => new Response(JSON.stringify({ ok: true, status: "ONLINE", latency_ms: 3, detail: "Connected", discovered_models: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => (String(input).endsWith("/test-config") ? discovery() : fetchMock(input, init))));
  return fetchMock;
}

describe("capabilities", () => {
  it("come from the server's capability matrix: new servers, NULL and what may be ticked", () => {
    expect(defaultCapabilities("vllm", M)).toEqual(["chat", "completions", "embeddings"]);
    expect(defaultCapabilities("piper", M)).toEqual(["tts"]);
    expect(defaultCapabilities("voicebox", M)).toEqual(["stt", "tts"]);
    expect(defaultCapabilities("anthropic", M)).toEqual(["chat", "completions"]);
    expect(implicitCapabilities("anthropic", M)).toEqual(["chat", "completions", "embeddings"]); // NULL never changes meaning
    expect(providerCapabilities("anthropic", M)).toEqual(["chat", "completions"]);
    expect(providerCapabilities("openai_compat", M)).toContain("video");
    expect(capabilityReason("anthropic", "image", M)).toBe("Anthropic's API has no image endpoint");
    expect(capabilitiesOf(llm, M)).toEqual(["chat", "completions", "embeddings"]); // an upgraded server has none stored
    expect(capabilitiesOf({ ...llm, capabilities: ["tts", "chat"] })).toEqual(["chat", "tts"]);
    // before the matrix has loaded nothing is refused in the browser: the server still decides
    expect(providerCapabilities("anthropic", null)).toContain("image");
  });

  it("are saved as null while they equal what NULL means for the provider", () => {
    expect(capabilitiesForSave("ollama", ["embeddings", "chat", "completions"], M)).toBeNull();
    expect(capabilitiesForSave("ollama", ["chat", "stt"], M)).toEqual(["chat", "stt"]);
    expect(capabilitiesForSave("piper", ["tts"], M)).toBeNull();
    expect(capabilitiesForSave("anthropic", ["chat", "completions"], M)).toEqual(["chat", "completions"]); // a new Claude server
    expect(capabilityProblems("ollama", [], M)).toEqual(["Pick at least one capability (disable the server to stop sending it requests)."]);
    expect(capabilityProblems("gemini", ["chat", "video"], M, "Google Gemini")).toEqual(["Google Gemini servers cannot serve Video (experimental)."]);
    expect(capabilityProblems("llamacpp", ["chat", "stt"], M, "llama.cpp", ["chat", "stt"])).toEqual([]); // kept from before
    expect(validateBackend({ ...EMPTY, name: "x", base_url: "http://x", capabilities: [] })).toHaveLength(1);
  });

  it("mark only what a server was given beyond the matrix, never a server nobody customised", () => {
    expect(outdatedCapabilities({ provider_type: "llamacpp", capabilities: ["chat", "image"] }, M)).toEqual(["image"]);
    expect(outdatedCapabilities({ provider_type: "llamacpp", capabilities: ["chat", "stt"] }, M)).toEqual([]); // offered since 2026-12-15
    expect(outdatedCapabilities({ provider_type: "anthropic", capabilities: ["chat", "completions", "embeddings"] }, M)).toEqual([]);
    expect(outdatedCapabilities({ provider_type: "anthropic", capabilities: ["chat", "embeddings"] }, M)).toEqual(["embeddings"]);
    expect(outdatedCapabilities({ provider_type: "llamacpp", capabilities: ["chat", "image"] }, null)).toEqual([]);
  });

  it("show as badges only when a server is more than an LLM server", () => {
    expect(capabilityBadges(llm)).toEqual([]);
    expect(capabilityBadges(whisper)).toEqual(["stt"]);
    expect(capabilityBadges({ ...llm, capabilities: ["chat"] })).toEqual(["chat"]);
  });

  it("name an icon for media endpoints only", () => {
    expect(endpointIcon("audio.speech")).toBe("🔊");
    expect(endpointIcon("audio.transcriptions")).toBe("🎤");
    expect(endpointIcon("images.edits")).toBe("🖼️");
    expect(endpointIcon("videos")).toBe("🎬");
    for (const text of ["chat", "completions", "embeddings", undefined, null, "unknown"]) expect(endpointIcon(text)).toBeNull();
    expect(endpointLabel("audio.translations")).toBe("Translation");
    expect(endpointIcon("classify")).toBe("🏷️"); // classification is drawn like media: it is not chat
    expect(endpointLabel("classify")).toBe("Classification");
  });
});

describe("manual models", () => {
  it("are parsed, routed and suggested like discovered ones", () => {
    expect(parseModelList(" whisper-1, tts-1\nwhisper-1 ,, ")).toEqual(["whisper-1", "tts-1"]);
    expect(modelNamesOf({ discovered_models: ["a", "b"], manual_models: ["b", "c"] })).toEqual(["a", "b", "c"]);
    expect(modelNamesOf(llm)).toEqual(["llama3:8b"]);
    expect(allKnownModels([whisper, llm])).toEqual(["llama3:8b", "whisper-1"]);
    expect(modelMissingOnServer(whisper, "", "whisper-1")).toBe(false);
    expect(modelMissingOnServer(whisper, "", "large-v3")).toBe(true);
  });
});

describe("the provider instead of presets", () => {
  it("gives every media server its address placeholder, health path and hint", () => {
    expect(PROVIDER_META.piper).toMatchObject({ placeholderUrl: "e.g. http://localhost:5000", healthPath: "/health" });
    expect(PROVIDER_META.whispercpp).toMatchObject({ placeholderUrl: "e.g. http://localhost:8080", healthPath: "/health" });
    expect(PROVIDER_META.voicebox).toMatchObject({ placeholderUrl: "e.g. http://localhost:17493", healthPath: "/health" });
    expect(PROVIDER_META.whispercpp.hint).toMatch(/Custom models/);
  });
});

describe("the backend modal", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("leaves an upgraded LLM server's capabilities stored as nothing", async () => {
    const fetchMock = saving();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={llm} onSaved={onSaved} />);
    showCapabilities();
    for (const label of ["Chat", "Completions", "Embeddings"]) expect(screen.getByLabelText(label)).toBeChecked();
    for (const label of ["Speech to text", "Text to speech", "Images", "Video (experimental)"]) expect(screen.getByLabelText(label)).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({ capabilities: null, manual_models: null });
  });

  it("saves ticked capabilities and hand-listed models", async () => {
    const fetchMock = saving();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={llm} onSaved={onSaved} />);
    showCapabilities();
    fireEvent.click(screen.getByLabelText("Speech to text"));
    fireEvent.click(screen.getByLabelText("Embeddings"));
    fireEvent.click(screen.getByRole("button", { name: /Custom models/ }));
    fireEvent.click(screen.getByRole("button", { name: "Add model" }));
    fireEvent.change(screen.getByLabelText("Custom model 1"), { target: { value: "whisper-1" } });
    fireEvent.keyDown(screen.getByLabelText("Custom model 1"), { key: "Enter" });
    fireEvent.change(screen.getByLabelText("Custom model 2"), { target: { value: "large-v3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({ capabilities: ["chat", "completions", "stt"], manual_models: ["whisper-1", "large-v3"] });
  });

  it("disables what the provider cannot serve and says why", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...llm, provider_type: "anthropic", capabilities: ["chat", "completions"] }} onSaved={() => {}} />);
    showCapabilities();
    expect(screen.getByLabelText("Images")).toBeDisabled();
    expect(screen.getByLabelText("Images")).toHaveAccessibleDescription("Anthropic's API has no image endpoint");
    expect(screen.getByTestId("capability-option-image")).toHaveAttribute("title", "Anthropic's API has no image endpoint");
    expect(screen.getByLabelText("Chat")).not.toBeDisabled();
    expect(screen.getByLabelText("Chat")).toHaveAccessibleDescription("/v1/chat/completions");
    expect(screen.getByLabelText("Classification")).toBeDisabled();
    expect(screen.getByLabelText("Classification")).toHaveAccessibleDescription("Anthropic's API has no classification endpoint");
  });

  it("offers a classifier server embeddings and classification, and nothing is ever classified by default elsewhere", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...llm, provider_type: "tei", capabilities: ["embeddings", "classify"] }} onSaved={() => {}} />);
    showCapabilities();
    expect(screen.getByLabelText("Classification")).toBeChecked();
    expect(screen.getByLabelText("Classification")).toHaveAccessibleDescription("/v1/classify");
    expect(screen.getByLabelText("Chat")).toBeDisabled();
    for (const provider of ["llamacpp", "vllm", "ollama", "openai", "anthropic", "gemini", "openai_compat"] as const) {
      expect(implicitCapabilities(provider, M)).not.toContain("classify");
      expect(defaultCapabilities(provider, M)).not.toContain("classify");
    }
    expect(providerCapabilities("vllm", M)).toContain("classify");
  });

  it("keeps a capability stored before the matrix stopped offering it, with a warning, and saves it back", async () => {
    const fetchMock = saving();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={{ ...llm, provider_type: "llamacpp", capabilities: ["chat", "image"] }} onSaved={onSaved} />);
    showCapabilities();
    expect(screen.getByLabelText("Images")).toBeChecked();
    expect(screen.getByLabelText("Images")).not.toBeDisabled();
    expect(screen.getByTestId("capability-outdated-image")).toHaveTextContent("Kept from an earlier setup: llama.cpp's server has no image endpoint");
    expect(screen.getByLabelText("Video (experimental)")).toBeDisabled();
    expect(screen.getByLabelText("Speech to text")).not.toBeDisabled(); // llama-server transcribes over HTTP: offered
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({ capabilities: ["chat", "image"] });
  });

  it("opens a server whose capability the matrix no longer offers, warns, and saves it back unchanged", async () => {
    // Images on llama.cpp: accepted by 1.2.0 (and by the 1.x API, with a warning), not offered by the matrix. The body
    // below is what backend/tests/test_capability_compat.py replays against the real API (FORM_FIELDS).
    const old: Backend = { ...llm, name: "old-llama", provider_type: "llamacpp", base_url: "http://10.0.0.5:8080", health_check_path: "/health", capabilities: ["chat", "image"], manual_models: null };
    const fetchMock = saving();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={old} onSaved={onSaved} />);
    showCapabilities();
    expect(screen.getByLabelText("Images")).toBeChecked();
    expect(screen.getByTestId("capability-outdated-image")).toHaveTextContent("Kept from an earlier setup: llama.cpp's server has no image endpoint");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).toBeNull(); // nothing refused
    const [url, init] = fetchMock.mock.calls[0];
    expect([String(url), init?.method]).toEqual(["/api/admin/backends/7", "PUT"]);
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "old-llama", provider_type: "llamacpp", base_url: "http://10.0.0.5:8080", health_check_path: "/health", health_check_path_custom: false,
      wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null, wol_timeout_seconds: 60,
      wol_check_interval_seconds: 60, max_concurrent_requests: null, capabilities: ["chat", "image"], manual_models: null,
    });
    expect(onSaved.mock.calls[0][0].capabilities).toEqual(["chat", "image"]);
  });

  it("starts a new server with what its provider serves once the matrix arrives", () => {
    primeProviderMatrix(null);
    const { rerender } = render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    showCapabilities();
    expect(screen.getByLabelText("Chat")).toBeChecked();
    act(() => primeProviderMatrix(M));
    rerender(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    expect(screen.getByLabelText("Chat")).toBeChecked();
    expect(screen.getByLabelText("Images")).toBeDisabled(); // llama.cpp: no image endpoint
    expect(screen.getByLabelText("Speech to text")).not.toBeChecked(); // offered, never ticked by default
  });

  it("offers only what a media server can serve and refuses saving without a capability", async () => {
    saving();
    render(<BackendModal open onOpenChange={() => {}} backend={whisper} onSaved={() => {}} />);
    expect(screen.getByLabelText("Health check path")).toHaveValue("/health");
    expect(screen.getByTestId("provider-hint")).toHaveTextContent("whisper.cpp has no model list");
    expect(screen.getByLabelText("Base URL")).toHaveAttribute("placeholder", "e.g. http://localhost:8080");
    showCapabilities();
    expect(screen.getByLabelText("Speech to text")).toBeChecked();
    for (const label of ["Chat", "Text to speech", "Images"]) expect(screen.getByLabelText(label)).toBeDisabled();
    expect(screen.getByLabelText("Custom model 1")).toHaveValue("whisper-1"); // open: it has names (and is whisper.cpp)
    fireEvent.click(screen.getByLabelText("Speech to text"));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Pick at least one capability");
  });

  it("has no presets when adding a server: the provider fills in the placeholder and ticks its default capabilities", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    expect(screen.queryByLabelText("Preset")).toBeNull();
    expect(screen.queryByText("Preset (optional)")).toBeNull();
    showCapabilities();
    expect(screen.getByLabelText("Chat")).toBeChecked();
    expect(screen.getByLabelText("Text to speech")).not.toBeChecked();
  });
});

describe("media requests on the topology", () => {
  const ev = (type: string, payload: Record<string, unknown>): LiveEvent => ({ type, ts: 1, request_id: "r1", model: "tts-1", ...payload });
  const live: BackendLive = { id: 1, name: "kokoro", provider_type: "openai_compat", status: "ONLINE", latency_ms: 5, wol_enabled: false, mac_address: null };

  function graph(endpoint: string, showModels = true) {
    let state = realtimeReducer(initialRealtimeState, { type: "event", event: ev("REQUEST_STARTED", { endpoint }), now: 1000 });
    state = realtimeReducer(state, { type: "event", event: ev("ROUTE_DECISION", { backend_id: 1, routing_mode: "primary", endpoint }), now: 1001 });
    const props: TopologyGraphProps = {
      backends: [live], modelsByBackend: {}, totalModels: 0, edges: {}, inFlight: [state.inFlight.r1], now: 2000, activeStreams: 0, rpm: 0, totalRequests: 0,
      totalTokens: 0, requestsByBackend: {}, mode: null, apiKeys: [], keysSeen: {}, users: [], usersSeen: {}, anonymousRequests: 0, showKeys: false, showUsers: false, userFilter: null,
    };
    return { state, ...render(<TopologyGraph {...props} showModels={showModels} />) };
  }

  it("remembers the endpoint and marks the server's line with its icon", () => {
    const { state, unmount } = graph("audio.speech");
    expect(state.inFlight.r1.endpoint).toBe("audio.speech");
    expect(screen.getByTestId("backend-endpoint-1")).toHaveTextContent("🔊");
    unmount();
  });

  it("draws chat as before and hides the icon wherever model names are hidden", () => {
    const chat = graph("chat");
    expect(screen.queryByTestId("backend-endpoint-1")).toBeNull();
    chat.unmount();
    graph("audio.transcriptions", false);
    expect(screen.queryByTestId("backend-endpoint-1")).toBeNull();
  });
});
