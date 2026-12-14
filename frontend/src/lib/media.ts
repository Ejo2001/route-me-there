/* Media endpoints in the UI: server capabilities, the media presets of the backend modal and the endpoint icons of
 * the topology and the request log. Mirrors the backend's app/services/endpoints.py and app/db/models.py. */
import type { Backend, Capability, ProviderType } from "@/lib/api";

export const CAPABILITIES: Capability[] = ["chat", "completions", "embeddings", "stt", "tts", "image", "video"];
/** What every server is sent unless told otherwise: an upgraded install keeps exactly these. */
export const TEXT_CAPABILITIES: Capability[] = ["chat", "completions", "embeddings"];

export const CAPABILITY_META: Record<Capability, { label: string; short: string; icon: string; endpoints: string }> = {
  chat: { label: "Chat", short: "Chat", icon: "💬", endpoints: "/v1/chat/completions" },
  completions: { label: "Completions", short: "Completions", icon: "📝", endpoints: "/v1/completions" },
  embeddings: { label: "Embeddings", short: "Embeddings", icon: "🧮", endpoints: "/v1/embeddings" },
  stt: { label: "Speech to text", short: "STT", icon: "🎤", endpoints: "/v1/audio/transcriptions, /v1/audio/translations" },
  tts: { label: "Text to speech", short: "TTS", icon: "🔊", endpoints: "/v1/audio/speech" },
  image: { label: "Images", short: "Image", icon: "🖼️", endpoints: "/v1/images/generations, /v1/images/edits" },
  video: { label: "Video (experimental)", short: "Video", icon: "🎬", endpoints: "/v1/videos" },
};

/** What a provider's transport can serve at all (the Anthropic / Gemini translators speak text only). */
const PROVIDER_CAPABILITIES: Partial<Record<ProviderType, Capability[]>> = {
  anthropic: TEXT_CAPABILITIES,
  gemini: TEXT_CAPABILITIES,
  piper: ["tts"],
  voicebox: ["stt", "tts"],
  whispercpp: ["stt"],
};
const PROVIDER_DEFAULTS: Partial<Record<ProviderType, Capability[]>> = { piper: ["tts"], voicebox: ["stt", "tts"], whispercpp: ["stt"] };

export function providerCapabilities(provider: ProviderType): Capability[] {
  return PROVIDER_CAPABILITIES[provider] ?? CAPABILITIES;
}

export function defaultCapabilities(provider: ProviderType): Capability[] {
  return PROVIDER_DEFAULTS[provider] ?? TEXT_CAPABILITIES;
}

/** Known names, each once, in CAPABILITIES order. */
export function canonicalCapabilities(values: readonly string[]): Capability[] {
  const set = new Set(values);
  return CAPABILITIES.filter((c) => set.has(c));
}

export function sameCapabilities(a: readonly string[], b: readonly string[]): boolean {
  const x = canonicalCapabilities(a);
  const y = canonicalCapabilities(b);
  return x.length === y.length && x.every((c, i) => c === y[i]);
}

/** What a server is sent: its stored capabilities, or its provider's default. */
export function capabilitiesOf(backend: Pick<Backend, "provider_type" | "capabilities">): Capability[] {
  return backend.capabilities?.length ? canonicalCapabilities(backend.capabilities) : defaultCapabilities(backend.provider_type);
}

/** The value saved: null while the ticks equal the provider's default, so a server nobody customised stays NULL. */
export function capabilitiesForSave(provider: ProviderType, ticked: readonly Capability[]): Capability[] | null {
  return sameCapabilities(ticked, defaultCapabilities(provider)) ? null : canonicalCapabilities(ticked);
}

export function capabilityProblems(provider: ProviderType, ticked: readonly Capability[], providerLabel: string = provider): string[] {
  if (!ticked.length) return ["Pick at least one capability (disable the server to stop sending it requests)."];
  const unsupported = ticked.filter((c) => !providerCapabilities(provider).includes(c));
  return unsupported.length ? [`${providerLabel} servers cannot serve ${unsupported.map((c) => CAPABILITY_META[c].label).join(", ")}.`] : [];
}

/** Capability chips a backend card shows: none for a plain LLM server (chat, completions, embeddings). */
export function capabilityBadges(backend: Pick<Backend, "provider_type" | "capabilities">): Capability[] {
  const caps = capabilitiesOf(backend);
  return sameCapabilities(caps, TEXT_CAPABILITIES) ? [] : caps;
}

/** A comma- or line-separated model list as typed: trimmed, each name once. */
export function parseModelList(text: string): string[] {
  const names: string[] = [];
  for (const raw of text.split(/[,\n]/)) {
    const name = raw.trim();
    if (name && !names.includes(name)) names.push(name);
  }
  return names;
}

// ---------------------------------------------------------------------------- endpoints
const ENDPOINT_CAPABILITY: Record<string, Capability> = {
  chat: "chat",
  completions: "completions",
  embeddings: "embeddings",
  "audio.transcriptions": "stt",
  "audio.translations": "stt",
  "audio.speech": "tts",
  "images.generations": "image",
  "images.edits": "image",
  videos: "video",
};

const ENDPOINT_LABEL: Record<string, string> = {
  "audio.transcriptions": "Transcription",
  "audio.translations": "Translation",
  "audio.speech": "Speech",
  "images.generations": "Image",
  "images.edits": "Image edit",
  videos: "Video",
};

/** The capability behind a request's endpoint (events and request logs carry the endpoint's name). */
export function endpointCapability(endpoint: string | null | undefined): Capability | null {
  return endpoint ? (ENDPOINT_CAPABILITY[endpoint] ?? null) : null;
}

/** The icon a media request carries on the topology and in the request log; null for chat and other text requests. */
export function endpointIcon(endpoint: string | null | undefined): string | null {
  const capability = endpointCapability(endpoint);
  return capability && !TEXT_CAPABILITIES.includes(capability) ? CAPABILITY_META[capability].icon : null;
}

export function endpointLabel(endpoint: string | null | undefined): string {
  return (endpoint && ENDPOINT_LABEL[endpoint]) ?? "";
}

// ---------------------------------------------------------------------------- presets
export interface BackendPreset {
  id: string;
  label: string;
  provider: ProviderType;
  /** Suggested server name when the Name field is still empty. */
  name: string;
  /** A cloud API's base URL is filled in; a local server's address only shows as a placeholder. */
  baseUrl: string;
  placeholderUrl: string;
  healthPath: string;
  capabilities: Capability[];
  manualModels: string[];
  hint: string;
}

export const MEDIA_PRESETS: BackendPreset[] = [
  {
    id: "speaches", label: "Speaches (speech to text + text to speech)", provider: "openai_compat", name: "speaches", baseUrl: "", placeholderUrl: "e.g. http://localhost:8000",
    healthPath: "/health", capabilities: ["stt", "tts"], manualModels: [],
    hint: "OpenAI-compatible faster-whisper and Kokoro / Piper server: its models are discovered from /v1/models. Also fits faster-whisper-server, openedai-speech, Kokoro-FastAPI and LocalAI.",
  },
  {
    id: "piper", label: "Piper (text to speech)", provider: "piper", name: "piper", baseUrl: "", placeholderUrl: "e.g. http://localhost:5000",
    healthPath: "/health", capabilities: ["tts"], manualModels: [],
    hint: "piper1-gpl HTTP server (python3 -m piper_tts.http_server). Voices are discovered from /voices and routed as models: the model picks the voice (a request's `voice` is ignored); it returns WAV only.",
  },
  {
    id: "voicebox", label: "Voicebox (text to speech + speech to text)", provider: "voicebox", name: "voicebox", baseUrl: "", placeholderUrl: "e.g. http://localhost:17493",
    healthPath: "/health", capabilities: ["stt", "tts"], manualModels: [],
    hint: "Uses Voicebox's OpenAI-compatible routes (voice = a voice profile name or id), and its native API on older builds.",
  },
  {
    id: "whispercpp", label: "whisper.cpp server (speech to text)", provider: "whispercpp", name: "whisper-cpp", baseUrl: "", placeholderUrl: "e.g. http://localhost:8080",
    healthPath: "/health", capabilities: ["stt"], manualModels: ["whisper-1"],
    hint: "whisper.cpp has no model list: the names clients ask for (e.g. whisper-1) go under Manual models.",
  },
  {
    id: "openai-media", label: "OpenAI (audio + images)", provider: "openai", name: "openai-media", baseUrl: "https://api.openai.com", placeholderUrl: "https://api.openai.com",
    healthPath: "/v1/models", capabilities: ["stt", "tts", "image"], manualModels: [],
    hint: "Transcription, speech and image generation on api.openai.com. Tick Chat too to also send it chat requests.",
  },
];

export function presetById(id: string): BackendPreset | undefined {
  return MEDIA_PRESETS.find((p) => p.id === id);
}
