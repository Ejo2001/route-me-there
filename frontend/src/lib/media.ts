/* Server capabilities and the endpoint icons of the topology and the request log. The endpoint table mirrors the
 * backend's app/services/endpoints.py; which provider may serve what comes from the server's capability matrix
 * (lib/providers.ts), never from a copy here. */
import { modelNamesOf, type Backend, type Capability, type ProviderType } from "@/lib/api";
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

// ---------------------------------------------------------------------------- what a rule handles
/** "Chat, Text to speech": the request types a rule (a card) handles; "All request types" for none (NULL). */
export function scopeLabel(scope: readonly Capability[] | null | undefined): string {
  if (!scope?.length) return "All request types";
  return canonicalCapabilities(scope).map((c) => CAPABILITY_META[c].label).join(", ");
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

// ---------------------------------------------------------------------------- what a trigger takes
/** The request types a trigger's "Request types" chips offer, in order: chat and completions are one type there. */
export type RequestType = "chat" | "embeddings" | "classify" | "stt" | "tts" | "image" | "video";

export const REQUEST_TYPES: Array<{ id: RequestType; label: string; short: string; icon: string; capabilities: Capability[]; name: "model" | "voice" | "classifier" }> = [
  { id: "chat", label: "Chat & completions", short: "Chat", icon: CAPABILITY_META.chat.icon, capabilities: ["chat", "completions"], name: "model" },
  { id: "embeddings", label: "Embeddings", short: "Embeddings", icon: CAPABILITY_META.embeddings.icon, capabilities: ["embeddings"], name: "model" },
  { id: "classify", label: "Classification", short: "Classify", icon: CAPABILITY_META.classify.icon, capabilities: ["classify"], name: "classifier" },
  { id: "stt", label: "Speech to text", short: "STT", icon: CAPABILITY_META.stt.icon, capabilities: ["stt"], name: "model" },
  { id: "tts", label: "Text to speech", short: "TTS", icon: CAPABILITY_META.tts.icon, capabilities: ["tts"], name: "voice" },
  { id: "image", label: "Images", short: "Images", icon: CAPABILITY_META.image.icon, capabilities: ["image"], name: "model" },
  { id: "video", label: "Video", short: "Video", icon: CAPABILITY_META.video.icon, capabilities: ["video"], name: "model" },
];

/** A request type's chip for a trigger taking `scope` (null = every request type): on, off, or "mixed" (chat without
 * completions, or the other way round). Only what `offered` names counts (a server serving chat alone shows
 * "Chat & completions" on). */
export function requestTypeState(scope: readonly Capability[] | null, type: RequestType, offered?: readonly Capability[]): boolean | "mixed" {
  const caps = REQUEST_TYPES.find((t) => t.id === type)!.capabilities.filter((c) => !offered || offered.includes(c));
  if (scope === null) return true;
  const on = caps.filter((c) => scope.includes(c)).length;
  return on === 0 ? false : on === caps.length ? true : "mixed";
}

/** The request types a scope takes, in chip order (null = all of them). */
export function requestTypesOf(scope: readonly Capability[] | null): Array<(typeof REQUEST_TYPES)[number]> {
  return REQUEST_TYPES.filter((t) => scope === null || t.capabilities.some((c) => scope.includes(c)));
}

/** Capabilities as the trigger's chips name them, in chip order: chat and completions together are "Chat &
 * completions", either one alone keeps its own name. */
export function requestTypeParts(capabilities: readonly Capability[]): Array<{ label: string; short: string; icon: string }> {
  const set = canonicalCapabilities(capabilities);
  const parts: Array<{ label: string; short: string; icon: string }> = [];
  for (const type of REQUEST_TYPES) {
    const mine = type.capabilities.filter((c) => set.includes(c));
    if (mine.length === type.capabilities.length) parts.push({ label: type.label, short: type.short, icon: type.icon });
    else parts.push(...mine.map((c) => ({ label: CAPABILITY_META[c].label, short: CAPABILITY_META[c].short, icon: CAPABILITY_META[c].icon })));
  }
  return parts;
}

/** "Chat & completions, Text to speech" (or "Chat · TTS" short). */
export function requestTypesLabel(capabilities: readonly Capability[], short = false): string {
  return requestTypeParts(capabilities)
    .map((p) => (short ? p.short : p.label))
    .join(short ? " · " : ", ");
}

/** Model pickers' suggestions: names grouped by request type, each tagged with what it is (model, voice, classifier). */
export interface ModelSuggestions {
  options: string[];
  groups: Array<{ label: string; options: string[] }>;
  tags: Record<string, string>;
}

type NamedBackend = Pick<Backend, "provider_type" | "capabilities" | "discovered_models" | "manual_models"> & { is_enabled?: boolean };

/**
 * The names of every enabled server that serves one of the request types of `scope` (null = every type), grouped by
 * type in chip order: a name is listed once, under the first of those types one of its servers serves. `extra` (the
 * names of routing rules) comes last, and only while every request type is taken.
 */
export function modelSuggestions(backends: readonly NamedBackend[], scope: readonly Capability[] | null, extra: readonly string[] = []): ModelSuggestions {
  const placed = new Set<string>();
  const groups: ModelSuggestions["groups"] = [];
  const tags: Record<string, string> = {};
  const enabled = backends.filter((b) => b.is_enabled !== false);
  for (const type of requestTypesOf(scope)) {
    const serving = enabled.filter((b) => capabilitiesOf(b).some((c) => type.capabilities.includes(c) && (scope === null || scope.includes(c))));
    const names = [...new Set(serving.flatMap((b) => modelNamesOf(b)))].filter((n) => !placed.has(n)).sort((a, b) => a.localeCompare(b));
    if (!names.length) continue;
    for (const name of names) {
      placed.add(name);
      tags[name] = serving.some((b) => (b.discovered_models ?? []).includes(name)) ? type.name : `${type.name} · manual`;
    }
    groups.push({ label: type.label, options: names });
  }
  const rest = scope === null ? [...new Set(extra)].filter((n) => !placed.has(n)).sort((a, b) => a.localeCompare(b)) : [];
  if (rest.length) groups.push({ label: "Routing rules", options: rest });
  return { options: groups.flatMap((g) => g.options), groups, tags };
}

/** "Model on Server" suggestions: the server's names under the first request type of `scope` it serves; none when it
 * serves none of them (a name can still be typed). */
export function serverSuggestions(backend: NamedBackend | undefined, scope: readonly Capability[] | null): ModelSuggestions {
  return backend ? modelSuggestions([{ ...backend, is_enabled: true }], scope) : { options: [], groups: [], tags: {} };
}
