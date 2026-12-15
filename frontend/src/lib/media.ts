/* Media endpoints in the UI: server capabilities and the endpoint icons of the topology and the request log. Mirrors
 * the backend's app/services/endpoints.py and app/db/models.py. */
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
