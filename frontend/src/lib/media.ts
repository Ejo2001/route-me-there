/* Server capabilities and the endpoint icons of the topology and the request log. The endpoint table mirrors the
 * backend's app/services/endpoints.py; which provider may serve what comes from the server's capability matrix
 * (lib/providers.ts), never from a copy here. */
import type { Backend, Capability, ProviderType } from "@/lib/api";
import { providerSupport, type ProviderMatrix } from "@/lib/providers";

export const CAPABILITIES: Capability[] = ["chat", "completions", "embeddings", "classify", "stt", "tts", "image", "video"];
/** What every server is sent unless told otherwise: an upgraded install keeps exactly these. */
export const TEXT_CAPABILITIES: Capability[] = ["chat", "completions", "embeddings"];

export const CAPABILITY_META: Record<Capability, { label: string; short: string; icon: string; endpoints: string }> = {
  chat: { label: "Chat", short: "Chat", icon: "💬", endpoints: "/v1/chat/completions" },
  completions: { label: "Completions", short: "Completions", icon: "📝", endpoints: "/v1/completions" },
  embeddings: { label: "Embeddings", short: "Embeddings", icon: "🧮", endpoints: "/v1/embeddings" },
  classify: { label: "Classification", short: "Classify", icon: "🏷️", endpoints: "/v1/classify" },
  stt: { label: "Speech to text", short: "STT", icon: "🎤", endpoints: "/v1/audio/transcriptions, /v1/audio/translations" },
  tts: { label: "Text to speech", short: "TTS", icon: "🔊", endpoints: "/v1/audio/speech" },
  image: { label: "Images", short: "Image", icon: "🖼️", endpoints: "/v1/images/generations, /v1/images/edits" },
  video: { label: "Video (experimental)", short: "Video", icon: "🎬", endpoints: "/v1/videos" },
};

/** What a `provider` server may be given. Until the matrix has loaded everything is offered (the server decides). */
export function providerCapabilities(provider: ProviderType, matrix: ProviderMatrix | null): Capability[] {
  return providerSupport(matrix, provider)?.allowed ?? CAPABILITIES;
}

/** What the form ticks for a new `provider` server. */
export function defaultCapabilities(provider: ProviderType, matrix: ProviderMatrix | null): Capability[] {
  return providerSupport(matrix, provider)?.default ?? TEXT_CAPABILITIES;
}

/** What a `provider` server without stored capabilities (NULL) is sent. */
export function implicitCapabilities(provider: ProviderType, matrix: ProviderMatrix | null): Capability[] {
  return providerSupport(matrix, provider)?.implicit ?? TEXT_CAPABILITIES;
}

/** Why `provider` servers are not offered `capability` ("" while it is offered or the matrix is not loaded). */
export function capabilityReason(provider: ProviderType, capability: Capability, matrix: ProviderMatrix | null): string {
  return providerSupport(matrix, provider)?.reasons[capability] ?? "";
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

/** What a server is sent: its stored capabilities, or what its provider sends a server without any. */
export function capabilitiesOf(backend: Pick<Backend, "provider_type" | "capabilities">, matrix: ProviderMatrix | null = null): Capability[] {
  return backend.capabilities?.length ? canonicalCapabilities(backend.capabilities) : implicitCapabilities(backend.provider_type, matrix);
}

/** The value saved: null while the ticks equal what NULL means for the provider, so a server nobody customised stays
 * NULL (and an upgraded one keeps exactly what it was sent). */
export function capabilitiesForSave(provider: ProviderType, ticked: readonly Capability[], matrix: ProviderMatrix | null): Capability[] | null {
  return sameCapabilities(ticked, implicitCapabilities(provider, matrix)) ? null : canonicalCapabilities(ticked);
}

/**
 * Why the ticks cannot be saved. Only what is added is checked against the matrix: `kept` (what the server is sent
 * now, when its provider stays) may stay even when the matrix no longer offers it, exactly as the server decides.
 */
export function capabilityProblems(
  provider: ProviderType,
  ticked: readonly Capability[],
  matrix: ProviderMatrix | null,
  providerLabel: string = provider,
  kept: readonly Capability[] = [],
): string[] {
  if (!ticked.length) return ["Pick at least one capability (disable the server to stop sending it requests)."];
  const allowed = providerCapabilities(provider, matrix);
  const unsupported = ticked.filter((c) => !allowed.includes(c) && !kept.includes(c));
  return unsupported.length ? [`${providerLabel} servers cannot serve ${unsupported.map((c) => CAPABILITY_META[c].label).join(", ")}.`] : [];
}

/** Capabilities a server is sent that the matrix no longer offers its provider: they keep working, the UI marks them.
 * A server that only has what NULL always meant for its provider is not marked (nothing was customised). */
export function outdatedCapabilities(backend: Pick<Backend, "provider_type" | "capabilities">, matrix: ProviderMatrix | null): Capability[] {
  const support = providerSupport(matrix, backend.provider_type);
  if (!support) return [];
  const caps = capabilitiesOf(backend, matrix);
  if (sameCapabilities(caps, support.implicit)) return [];
  return caps.filter((c) => !support.allowed.includes(c));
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
  classify: "classify",
  "audio.transcriptions": "stt",
  "audio.translations": "stt",
  "audio.speech": "tts",
  "images.generations": "image",
  "images.edits": "image",
  videos: "video",
};

const ENDPOINT_LABEL: Record<string, string> = {
  classify: "Classification",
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

/** The icon a media or classification request carries on the topology and in the request log; null for chat,
 * completions and embeddings. */
export function endpointIcon(endpoint: string | null | undefined): string | null {
  const capability = endpointCapability(endpoint);
  return capability && !TEXT_CAPABILITIES.includes(capability) ? CAPABILITY_META[capability].icon : null;
}

export function endpointLabel(endpoint: string | null | undefined): string {
  return (endpoint && ENDPOINT_LABEL[endpoint]) ?? "";
}

// ---------------------------------------------------------------------------- what a rule applies to
/** The routing UI's "Applies to" choices: a rule may route every endpoint (as before) or one kind of request. */
export type AppliesTo = "all" | "text" | "embeddings" | "classify" | "stt" | "tts" | "image" | "video";

export const APPLIES_TO: Array<{ value: AppliesTo; label: string; capabilities: Capability[] | null }> = [
  { value: "all", label: "All requests", capabilities: null },
  { value: "text", label: "Chat & completions", capabilities: ["chat", "completions"] },
  { value: "embeddings", label: "Embeddings", capabilities: ["embeddings"] },
  { value: "classify", label: "Classification", capabilities: ["classify"] },
  { value: "stt", label: "Speech to text", capabilities: ["stt"] },
  { value: "tts", label: "Text to speech", capabilities: ["tts"] },
  { value: "image", label: "Images", capabilities: ["image"] },
  { value: "video", label: "Video (experimental)", capabilities: ["video"] },
];

/** The choice a stored scope is; "custom" for a combination only the API can set (kept as it is). */
export function appliesToOf(scope: readonly Capability[] | null | undefined): AppliesTo | "custom" {
  if (!scope?.length) return "all";
  return APPLIES_TO.find((o) => o.capabilities && sameCapabilities(o.capabilities, scope))?.value ?? "custom";
}

export function appliesToCapabilities(value: AppliesTo): Capability[] | null {
  return APPLIES_TO.find((o) => o.value === value)?.capabilities ?? null;
}

/** "All requests", "Text to speech", or the capabilities of a custom scope. */
export function scopeLabel(scope: readonly Capability[] | null | undefined): string {
  const choice = appliesToOf(scope);
  if (choice === "custom") return canonicalCapabilities(scope ?? []).map((c) => CAPABILITY_META[c].label).join(", ");
  return APPLIES_TO.find((o) => o.value === choice)!.label;
}

/** How a server fits a rule's scope: `missing` = what of the scope it cannot serve; `none` = it serves none of it (a
 * request the rule routes always skips it). Every server fits a rule for all requests. */
export function scopeFit(backend: Pick<Backend, "provider_type" | "capabilities"> | undefined, scope: readonly Capability[] | null | undefined): { fit: "full" | "partial" | "none"; missing: Capability[] } {
  if (!backend || !scope?.length) return { fit: "full", missing: [] };
  const caps = capabilitiesOf(backend);
  const missing = canonicalCapabilities(scope).filter((c) => !caps.includes(c));
  return { fit: missing.length === 0 ? "full" : missing.length === scope.length ? "none" : "partial", missing };
}

/** Why a server is greyed out for a scope, or why some of its requests skip it ("" when it fits). */
export function scopeFitReason(name: string, fit: ReturnType<typeof scopeFit>): string {
  if (fit.fit === "full") return "";
  const what = fit.missing.map((c) => CAPABILITY_META[c].label).join(", ");
  return fit.fit === "none" ? `${name} cannot serve ${what}` : `${what} requests will skip ${name} (it cannot serve them)`;
}

/** What a server's names are, for the model pickers: voices on a speech server, classifiers on a classifier, ... */
export function modelKind(backend: Pick<Backend, "provider_type" | "capabilities"> | undefined): string {
  if (!backend) return "model";
  const caps = capabilitiesOf(backend);
  if (caps.length === 1 && caps[0] === "tts") return "voice";
  if (caps.length === 1 && caps[0] === "classify") return "classifier";
  if (caps.every((c) => c === "embeddings" || c === "classify")) return caps.length === 1 ? "embedding model" : "embedding / classifier";
  if (caps.every((c) => c === "stt")) return "speech model";
  if (caps.every((c) => c === "image")) return "image model";
  return "model";
}

/** Tags of a server's model names in the pickers: what they are, and "manual" for names listed by hand. */
export function modelTags(backend: Pick<Backend, "provider_type" | "capabilities" | "discovered_models" | "manual_models"> | undefined): Record<string, string> {
  if (!backend) return {};
  const kind = modelKind(backend);
  const discovered = backend.discovered_models ?? [];
  const tags: Record<string, string> = {};
  for (const name of discovered) tags[name] = kind;
  for (const name of backend.manual_models ?? []) if (!discovered.includes(name)) tags[name] = `${kind} · manual`;
  return tags;
}
