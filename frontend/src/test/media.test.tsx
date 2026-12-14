import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyPreset, BackendModal, EMPTY, validateBackend } from "@/components/BackendModal";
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
  defaultCapabilities,
  endpointIcon,
  endpointLabel,
  MEDIA_PRESETS,
  parseModelList,
  presetById,
  providerCapabilities,
} from "@/lib/media";

const llm: Backend = {
  id: 7, name: "ollama-box", provider_type: "ollama", base_url: "http://10.0.0.5:11434", health_check_path: "/api/tags", status: "ONLINE", last_latency_ms: null,
  last_checked_at: null, wol_enabled: false, mac_address: null, broadcast_ip: "255.255.255.255", wol_port: 9, wol_webhook_url: null,
  wol_timeout_seconds: 60, wol_check_interval_seconds: 60, is_enabled: true, discovered_models: ["llama3:8b"], models_synced_at: null, has_api_key: false, has_webhook_token: false, created_at: "", updated_at: "",
};
const whisper: Backend = { ...llm, id: 8, name: "whisper", provider_type: "whispercpp", base_url: "http://whisper:8080", health_check_path: "/health", discovered_models: [], capabilities: ["stt"], manual_models: ["whisper-1"] };

function saving(): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => new Response(JSON.stringify({ ...llm, ...JSON.parse(String(init?.body)) }), { status: 200, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("capabilities", () => {
  it("default to the text endpoints for LLM servers and to what a media server serves", () => {
    expect(defaultCapabilities("vllm")).toEqual(["chat", "completions", "embeddings"]);
    expect(defaultCapabilities("piper")).toEqual(["tts"]);
    expect(defaultCapabilities("voicebox")).toEqual(["stt", "tts"]);
    expect(providerCapabilities("anthropic")).toEqual(["chat", "completions", "embeddings"]);
    expect(providerCapabilities("openai_compat")).toContain("video");
    expect(capabilitiesOf(llm)).toEqual(["chat", "completions", "embeddings"]); // an upgraded server has none stored
    expect(capabilitiesOf({ ...llm, capabilities: ["tts", "chat"] })).toEqual(["chat", "tts"]);
  });

  it("are saved as null while they equal the provider's default", () => {
    expect(capabilitiesForSave("ollama", ["embeddings", "chat", "completions"])).toBeNull();
    expect(capabilitiesForSave("ollama", ["chat", "stt"])).toEqual(["chat", "stt"]);
    expect(capabilitiesForSave("piper", ["tts"])).toBeNull();
    expect(capabilityProblems("ollama", [])).toEqual(["Pick at least one capability (disable the server to stop sending it requests)."]);
    expect(capabilityProblems("gemini", ["chat", "image"], "Google Gemini")).toEqual(["Google Gemini servers cannot serve Images."]);
    expect(validateBackend({ ...EMPTY, name: "x", base_url: "http://x", capabilities: [] })).toHaveLength(1);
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

describe("media presets", () => {
  it("fill in the provider, health path, capabilities and models but never overwrite what was typed", () => {
    expect(MEDIA_PRESETS.map((p) => p.id)).toEqual(["speaches", "piper", "voicebox", "whispercpp", "openai-media"]);
    const whisperPreset = applyPreset(EMPTY, "whispercpp");
    expect(whisperPreset).toMatchObject({ name: "whisper-cpp", provider_type: "whispercpp", base_url: "", health_check_path: "/health", capabilities: ["stt"], manual_models: "whisper-1" });
    expect(applyPreset({ ...EMPTY, name: "mine", base_url: "http://10.0.0.9:9000" }, "speaches")).toMatchObject({ name: "mine", base_url: "http://10.0.0.9:9000", provider_type: "openai_compat", capabilities: ["stt", "tts"] });
    expect(applyPreset(EMPTY, "openai-media")).toMatchObject({ provider_type: "openai", base_url: "https://api.openai.com", capabilities: ["stt", "tts", "image"] });
    expect(applyPreset(EMPTY, "nope")).toBe(EMPTY);
    for (const preset of MEDIA_PRESETS) expect(validateBackend({ ...applyPreset(EMPTY, preset.id), base_url: "http://x" })).toEqual([]);
    expect(presetById("piper")?.placeholderUrl).toBe("e.g. http://localhost:5000");
    expect(PROVIDER_META.whispercpp.healthPath).toBe("/health");
  });
});

describe("the backend modal", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("leaves an upgraded LLM server's capabilities stored as nothing", async () => {
    const fetchMock = saving();
    const onSaved = vi.fn();
    render(<BackendModal open onOpenChange={() => {}} backend={llm} onSaved={onSaved} />);
    expect(screen.queryByLabelText("Preset")).toBeNull(); // presets are for new servers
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
    fireEvent.click(screen.getByLabelText("Speech to text"));
    fireEvent.click(screen.getByLabelText("Embeddings"));
    fireEvent.change(screen.getByLabelText("Manual models / voices (optional)"), { target: { value: "whisper-1, large-v3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({ capabilities: ["chat", "completions", "stt"], manual_models: ["whisper-1", "large-v3"] });
  });

  it("offers only what a media server can serve and refuses saving without a capability", async () => {
    saving();
    render(<BackendModal open onOpenChange={() => {}} backend={whisper} onSaved={() => {}} />);
    expect(screen.getByLabelText("Speech to text")).toBeChecked();
    for (const label of ["Chat", "Text to speech", "Images"]) expect(screen.getByLabelText(label)).toBeDisabled();
    expect(screen.getByLabelText("Manual models / voices (optional)")).toHaveValue("whisper-1");
    expect(screen.getByLabelText("Health check path")).toHaveValue("/health");
    fireEvent.click(screen.getByLabelText("Speech to text"));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Pick at least one capability");
  });

  it("shows the presets when adding a server", () => {
    render(<BackendModal open onOpenChange={() => {}} backend={null} onSaved={() => {}} />);
    expect(screen.getByLabelText("Preset")).toBeInTheDocument();
    expect(screen.getByLabelText("Chat")).toBeChecked();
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
