/* Per-target Advanced Settings: the model behind the builder's "Advanced Settings" drawer.
 *
 * A target (primary, fallback, race / group / load balancer member) can inject generation parameters, a thinking
 * level, an extra body and custom headers into the requests RMT sends it. The rules mirror
 * backend/app/services/target_settings.py; the server validates again on save. Framework-free so it is unit tested
 * directly.
 */
import type { Capability, CustomHeader, ParamName, ParamSetting, ProviderType, SettingMode, TargetSettings, ThinkingLevel } from "./api";

/** What the API shows instead of a stored header value; sending it back keeps the stored value. */
export const MASK = "•".repeat(8);
export const isMasked = (value: string): boolean => value === MASK;

export const MAX_HEADERS = 20;
export const MAX_HEADER_VALUE_LENGTH = 4096;
export const MAX_EXTRA_BODY_BYTES = 16 * 1024;
export const MAX_STOP_SEQUENCES = 4;
export const RESERVED_BODY_KEYS = ["model", "messages", "prompt", "stream", "stream_options"];
/** Headers RMT sends itself (authentication, framing, hop-by-hop): never replaceable. Mirrors the server's list. */
export const DENIED_HEADERS = new Set([
  "authorization", "proxy-authorization", "x-api-key", "x-goog-api-key", "anthropic-version", "cookie", "host", "content-length",
  "content-type", "transfer-encoding", "connection", "keep-alive", "proxy-authenticate", "te", "trailers", "upgrade", "content-encoding",
]);
export const DENIED_HEADER_PREFIX = "x-rmt-";
const HEADER_NAME = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const HEADER_VALUE = /^[\t\x20-\x7e]*$/;

export interface ParamSpec {
  name: ParamName;
  label: string;
  kind: "float" | "int" | "stop";
  min?: number;
  max?: number;
  /** min itself is not allowed (repetition_penalty > 0). */
  aboveMin?: boolean;
  step?: number;
  /** Shown under the name in the drawer's row; `hint` is the full sentence (tooltip, problems). */
  range: string;
  hint: string;
  placeholder: string;
}

export const PARAM_SPECS: ParamSpec[] = [
  { name: "temperature", label: "Temperature", kind: "float", min: 0, max: 2, step: 0.05, range: "0 to 2", hint: "0 to 2. Lower is more focused, higher more varied.", placeholder: "0.7" },
  { name: "top_p", label: "Top P", kind: "float", min: 0, max: 1, step: 0.05, range: "0 to 1", hint: "0 to 1 (nucleus sampling).", placeholder: "0.9" },
  { name: "top_k", label: "Top K", kind: "int", min: 0, step: 1, range: "whole, 0 or more", hint: "A whole number, 0 or more.", placeholder: "40" },
  { name: "min_p", label: "Min P", kind: "float", min: 0, max: 1, step: 0.01, range: "0 to 1", hint: "0 to 1.", placeholder: "0.05" },
  { name: "max_tokens", label: "Max tokens", kind: "int", min: 1, max: 2147483647, step: 1, range: "whole, 1 or more", hint: "A whole number, 1 or more (sent as max_completion_tokens to OpenAI).", placeholder: "1024" },
  { name: "presence_penalty", label: "Presence penalty", kind: "float", min: -2, max: 2, step: 0.1, range: "-2 to 2", hint: "-2 to 2.", placeholder: "0" },
  { name: "frequency_penalty", label: "Frequency penalty", kind: "float", min: -2, max: 2, step: 0.1, range: "-2 to 2", hint: "-2 to 2.", placeholder: "0" },
  { name: "repetition_penalty", label: "Repetition penalty", kind: "float", min: 0, aboveMin: true, step: 0.05, range: "more than 0 (1 = none)", hint: "More than 0 (1 = no penalty).", placeholder: "1.1" },
  { name: "seed", label: "Seed", kind: "int", step: 1, range: "whole number", hint: "A whole number.", placeholder: "42" },
  { name: "stop", label: "Stop sequences", kind: "stop", range: `up to ${MAX_STOP_SEQUENCES}, one per line`, hint: `Up to ${MAX_STOP_SEQUENCES}, one per line.`, placeholder: "</s>" },
];
export const PARAM_NAMES = PARAM_SPECS.map((s) => s.name);

export const THINKING_LEVELS: Array<{ value: ThinkingLevel; label: string }> = [
  { value: "off", label: "Off" },
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
];

export const MODE_LABELS: Record<SettingMode, string> = {
  override: "Override",
  default: "Default",
};
export const MODE_HINTS: Record<SettingMode, string> = {
  override: "Override: always replaces what the client sent",
  default: "Default: only fills it in when the client sent nothing",
};

// ------------------------------------------------------------------ validation
export function headerNameProblem(name: string): string | null {
  const trimmed = name.trim();
  if (!trimmed) return "Enter a header name.";
  if (trimmed.length > 256 || !HEADER_NAME.test(trimmed)) return `"${trimmed}" is not a valid HTTP header name (letters, digits and !#$%&'*+-.^_\`|~).`;
  const lowered = trimmed.toLowerCase();
  if (DENIED_HEADERS.has(lowered) || lowered.startsWith(DENIED_HEADER_PREFIX)) return `"${trimmed}" is set by RMT itself and cannot be overridden.`;
  return null;
}

/** Never quotes the value. */
export function headerValueProblem(value: string): string | null {
  if (isMasked(value)) return null;
  if (!value) return "Enter a value.";
  if (value.length > MAX_HEADER_VALUE_LENGTH) return `At most ${MAX_HEADER_VALUE_LENGTH} characters.`;
  if (/[\r\n]/.test(value)) return "No line breaks.";
  if (!HEADER_VALUE.test(value)) return "Printable ASCII characters only.";
  return null;
}

/** The parameter value typed in the drawer, or the reason it is not valid. */
export function parseParamValue(spec: ParamSpec, text: string): { value: ParamSetting["value"] | null; problem: string | null } {
  if (spec.kind === "stop") {
    const lines = text.split("\n").filter((line) => line.length > 0);
    if (!lines.length) return { value: null, problem: `${spec.label}: enter at least one stop sequence.` };
    if (lines.length > MAX_STOP_SEQUENCES) return { value: null, problem: `${spec.label}: at most ${MAX_STOP_SEQUENCES} stop sequences.` };
    return { value: lines.length === 1 ? lines[0] : lines, problem: null };
  }
  const trimmed = text.trim();
  const value = Number(trimmed);
  if (!trimmed || !Number.isFinite(value)) return { value: null, problem: `${spec.label}: enter a number.` };
  if (spec.kind === "int" && !Number.isInteger(value)) return { value: null, problem: `${spec.label}: enter a whole number.` };
  if (spec.min !== undefined && (spec.aboveMin ? value <= spec.min : value < spec.min)) return { value: null, problem: `${spec.label}: ${spec.hint}` };
  if (spec.max !== undefined && value > spec.max) return { value: null, problem: `${spec.label}: ${spec.hint}` };
  return { value, problem: null };
}

export function extraBodyProblem(body: unknown): string | null {
  if (body === null || typeof body !== "object" || Array.isArray(body)) return "Extra body must be a JSON object, e.g. {\"logit_bias\": {}}.";
  const reserved = Object.keys(body).filter((k) => RESERVED_BODY_KEYS.includes(k));
  if (reserved.length) return `Extra body may not set ${reserved.join(", ")}: RMT sets ${reserved.length === 1 ? "it" : "them"} itself.`;
  const size = new TextEncoder().encode(JSON.stringify(body)).length;
  if (size > MAX_EXTRA_BODY_BYTES) return `Extra body is ${size} bytes; at most ${MAX_EXTRA_BODY_BYTES} are allowed.`;
  return null;
}

/** The extra body typed as JSON text ("" = none), or the reason it is not valid. */
export function parseExtraBody(text: string): { value: Record<string, unknown> | null; problem: string | null } {
  if (!text.trim()) return { value: null, problem: null };
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch (e) {
    return { value: null, problem: `Extra body is not valid JSON${e instanceof Error ? `: ${e.message}` : "."}` };
  }
  const problem = extraBodyProblem(parsed);
  return problem ? { value: null, problem } : { value: parsed as Record<string, unknown>, problem: null };
}

/** Every reason these settings would be refused by the server (shown in the drawer and as save blockers). */
export function settingsProblems(settings: TargetSettings | null | undefined): string[] {
  if (!settings) return [];
  const problems: string[] = [];
  const names = (settings.params ?? []).map((p) => p.name);
  if (new Set(names).size !== names.length) problems.push("Each parameter may be set once.");
  for (const p of settings.params ?? []) {
    const spec = PARAM_SPECS.find((s) => s.name === p.name);
    if (!spec) problems.push(`Unknown parameter "${p.name}".`);
    else {
      const text = Array.isArray(p.value) ? p.value.join("\n") : String(p.value);
      const { problem } = parseParamValue(spec, text);
      if (problem) problems.push(problem);
    }
  }
  const headers = settings.headers ?? [];
  if (headers.length > MAX_HEADERS) problems.push(`At most ${MAX_HEADERS} custom headers.`);
  const seen = new Set<string>();
  for (const h of headers) {
    const nameProblem = headerNameProblem(h.name);
    if (nameProblem) problems.push(nameProblem);
    else if (seen.has(h.name.trim().toLowerCase())) problems.push(`Custom header "${h.name.trim()}" is listed twice.`);
    seen.add(h.name.trim().toLowerCase());
    const valueProblem = headerValueProblem(h.value);
    if (valueProblem) problems.push(`Custom header "${h.name.trim() || "(unnamed)"}": ${valueProblem}`);
  }
  if (settings.extra_body) {
    const problem = extraBodyProblem(settings.extra_body);
    if (problem) problems.push(problem);
  }
  return problems;
}

// ------------------------------------------------------------------ shape helpers
/** The settings as sent to the API: empty parts left out, null when nothing is set. */
export function normalizeSettings(settings: TargetSettings | null | undefined): TargetSettings | null {
  if (!settings) return null;
  const out: TargetSettings = { v: 1 };
  if (settings.params?.length) out.params = settings.params.map((p) => ({ name: p.name, value: p.value, mode: p.mode }));
  if (settings.thinking) out.thinking = { level: settings.thinking.level, mode: settings.thinking.mode };
  if (settings.extra_body && Object.keys(settings.extra_body).length) out.extra_body = settings.extra_body;
  if (settings.headers?.length) out.headers = settings.headers.map((h) => ({ name: h.name.trim(), value: h.value, ...(h.ref ? { ref: h.ref } : {}) }));
  return Object.keys(out).length > 1 ? out : null;
}

export const hasSettings = (settings: TargetSettings | null | undefined): boolean => normalizeSettings(settings) !== null;

const SHORT_NAMES: Record<ParamName, string> = {
  temperature: "temp", top_p: "top-p", top_k: "top-k", min_p: "min-p", max_tokens: "max tokens", presence_penalty: "presence",
  frequency_penalty: "frequency", repetition_penalty: "repetition", seed: "seed", stop: "stop",
};
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** One setting as the card's summary shows it: "Thinking off", "temp 0.2", "2 stop sequences". */
export function paramSummary(p: ParamSetting): string {
  return p.name === "stop" ? plural(Array.isArray(p.value) ? p.value.length : 1, "stop sequence") : `${SHORT_NAMES[p.name]} ${p.value}`;
}

/** The compact summary a card shows: "Thinking off · temp 0.2 · 2 headers". Never shows a header name or value. */
export function settingsSummary(settings: TargetSettings | null | undefined): string {
  const s = normalizeSettings(settings);
  if (!s) return "No advanced settings";
  const parts: string[] = [];
  if (s.thinking) parts.push(`Thinking ${s.thinking.level}`);
  parts.push(...(s.params ?? []).map(paramSummary));
  if (s.extra_body) parts.push("extra body");
  if (s.headers?.length) parts.push(plural(s.headers.length, "header"));
  return parts.join(" · ");
}

/** Typed header values that are not stored yet become "" (re-entered after a reload): drafts in localStorage never hold one. */
export function scrubHeaderValues(settings: TargetSettings | null | undefined): TargetSettings | null | undefined {
  if (!settings?.headers?.some((h) => !isMasked(h.value) && h.value)) return settings;
  return { ...settings, headers: settings.headers.map((h) => (isMasked(h.value) ? h : { ...h, value: "" })) };
}

// ------------------------------------------------------------------ drawer draft
export interface ParamDraft {
  on: boolean;
  text: string;
  mode: SettingMode;
}
export interface HeaderDraft {
  id: string;
  name: string;
  value: string;
  ref?: string | null;
}
export interface SettingsDraft {
  params: Record<ParamName, ParamDraft>;
  thinking: { level: ThinkingLevel | ""; mode: SettingMode };
  headers: HeaderDraft[];
  extraBody: string;
}

let headerCounter = 0;
export const newHeaderDraft = (partial: Partial<HeaderDraft> = {}): HeaderDraft => ({ id: `h${++headerCounter}`, name: "", value: "", ...partial });

export function draftFromSettings(settings: TargetSettings | null | undefined): SettingsDraft {
  const params = Object.fromEntries(PARAM_SPECS.map((spec) => [spec.name, { on: false, text: "", mode: "override" as SettingMode }])) as Record<ParamName, ParamDraft>;
  for (const p of settings?.params ?? []) {
    if (params[p.name]) params[p.name] = { on: true, text: Array.isArray(p.value) ? p.value.join("\n") : String(p.value), mode: p.mode };
  }
  return {
    params,
    thinking: { level: settings?.thinking?.level ?? "", mode: settings?.thinking?.mode ?? "override" },
    headers: (settings?.headers ?? []).map((h: CustomHeader) => newHeaderDraft({ name: h.name, value: h.value, ref: h.ref ?? null })),
    extraBody: settings?.extra_body ? JSON.stringify(settings.extra_body, null, 2) : "",
  };
}

/** The drawer's draft as settings (null = none), with every reason it cannot be applied yet. */
export function settingsFromDraft(draft: SettingsDraft): { settings: TargetSettings | null; problems: string[] } {
  const problems: string[] = [];
  const params: ParamSetting[] = [];
  for (const spec of PARAM_SPECS) {
    const p = draft.params[spec.name];
    if (!p.on) continue;
    const { value, problem } = parseParamValue(spec, p.text);
    if (problem) problems.push(problem);
    else params.push({ name: spec.name, value: value!, mode: p.mode });
  }
  const extra = parseExtraBody(draft.extraBody);
  if (extra.problem) problems.push(extra.problem);
  const settings = normalizeSettings({
    params,
    thinking: draft.thinking.level ? { level: draft.thinking.level, mode: draft.thinking.mode } : null,
    extra_body: extra.value,
    headers: draft.headers.map((h) => ({ name: h.name, value: h.value, ref: h.ref ?? null })),
  });
  problems.push(...settingsProblems(settings).filter((p) => !problems.includes(p)));
  return { settings, problems };
}

// ------------------------------------------------------------------ provider notes
// Media requests get a target's custom headers and (JSON bodies) its extra body; parameters and thinking never.
const MEDIA_NOTE = "Media server: only custom headers and the extra body (JSON requests) apply; parameters and thinking are for chat.";
const THINKING_NOTES: Record<ProviderType, string> = {
  vllm: "vLLM: chat_template_kwargs.enable_thinking, plus reasoning_effort for Low / Medium / High. Templates that read another switch ignore it.",
  llamacpp: "llama.cpp: chat_template_kwargs.enable_thinking; Off also sends reasoning_effort \"none\". Levels need server flags.",
  strata: "chat_template_kwargs.enable_thinking (the model's chat template must read it).",
  openai_compat: "chat_template_kwargs.enable_thinking (the model's chat template must read it).",
  ollama: "Ollama: reasoning_effort on /v1 (\"none\" for Off), think on the native API.",
  openai: "OpenAI: reasoning_effort (\"none\" for Off). Models that cannot switch reasoning off answer HTTP 400.",
  anthropic: "Claude: thinking disabled / adaptive with an effort (a token budget on 4.5 and older). Always-on models refuse Off. Temperature and Top K are dropped while thinking.",
  gemini: "Gemini: thinkingBudget on 2.5 (Off = 0; 2.5 Pro cannot switch off), thinkingLevel on 3 and later (Off = MINIMAL, near-off).",
  piper: MEDIA_NOTE,
  voicebox: MEDIA_NOTE,
  whispercpp: MEDIA_NOTE,
  tei: "Embedding / classifier server: only custom headers and the extra body apply; parameters and thinking are for chat.",
  infinity: "Embedding / classifier server: only custom headers and the extra body apply; parameters and thinking are for chat.",
};
/** Parameters the provider cannot take: RMT does not send them. */
const UNSUPPORTED: Partial<Record<ProviderType, ParamName[]>> = {
  openai: ["top_k", "min_p", "repetition_penalty"],
  anthropic: ["min_p", "seed", "presence_penalty", "frequency_penalty", "repetition_penalty"],
  gemini: ["min_p", "repetition_penalty"],
};

export function providerNotes(provider: ProviderType | undefined): { thinking: string; unsupported: ParamName[] } {
  if (!provider) return { thinking: "Pick a server to see how its thinking switch is sent.", unsupported: [] };
  return { thinking: THINKING_NOTES[provider], unsupported: UNSUPPORTED[provider] ?? [] };
}

// ------------------------------------------------------------------ what each request type gets
/** A part of a target's settings, as the drawer shows them (one section each). */
export type SettingsPart = "params" | "thinking" | "headers" | "extraBody";
const ALL_PARTS: SettingsPart[] = ["params", "thinking", "headers", "extraBody"];

/**
 * The parts that reach a request of each type. Mirrors target_settings.resolve and media_transport on the server:
 * parameters go to chat and completions, thinking to chat only; classification and media get the custom headers and,
 * for a JSON body, the extra body (speech to text is always an upload); embeddings pass untouched.
 */
export const PARTS_BY_TYPE: Record<Capability, SettingsPart[]> = {
  chat: ["params", "thinking", "headers", "extraBody"],
  completions: ["params", "headers", "extraBody"],
  embeddings: [],
  classify: ["headers", "extraBody"],
  stt: ["headers"],
  tts: ["headers", "extraBody"],
  image: ["headers", "extraBody"],
  video: ["headers", "extraBody"],
};

/** The parts some request of `capabilities` gets (undefined = not known yet, e.g. no server picked: every part). */
export function partsFor(capabilities: readonly Capability[] | undefined): Set<SettingsPart> {
  return new Set(capabilities ? capabilities.flatMap((c) => PARTS_BY_TYPE[c]) : ALL_PARTS);
}

/** Chat or completions among `capabilities` (undefined = not known yet, so yes). */
export const takesChat = (capabilities: readonly Capability[] | undefined): boolean => !capabilities || capabilities.some((c) => c === "chat" || c === "completions");

/** Request types as the drawer's sentences name them. */
export const TYPE_NOUNS: Record<Capability, string> = {
  chat: "chat", completions: "completions", embeddings: "embeddings", classify: "classification", stt: "speech-to-text", tts: "text-to-speech", image: "image", video: "video",
};
const PART_NOUNS: Record<SettingsPart, string> = { params: "parameters", thinking: "thinking", headers: "custom headers", extraBody: "extra body" };

/** "a", "a and b", "a, b and c". */
export const listWords = (items: readonly string[]): string => (items.length <= 1 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`);
const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/**
 * The drawer's subtitle: what RMT adds to the requests of `capabilities` it sends this target, e.g. "Applied to the
 * text-to-speech requests RMT sends to this target: custom headers and extra body." Request types that get the same
 * parts share a clause; chat and completions are one ("thinking (chat only)"). undefined = not known yet.
 */
export function appliedSentence(capabilities: readonly Capability[] | undefined): string {
  if (!capabilities?.length)
    return "Applied only to the requests RMT sends to this target: parameters and thinking to chat and completions, custom headers and the extra body to the other request types too (embeddings pass unchanged).";
  const groups: Array<{ types: Capability[]; parts: string[] }> = [];
  const chat: Capability[] = capabilities.filter((c) => c === "chat" || c === "completions");
  if (chat.length) groups.push({ types: chat, parts: chat.length === 2 ? ["parameters", "thinking (chat only)", "custom headers", "extra body"] : PARTS_BY_TYPE[chat[0]].map((p) => PART_NOUNS[p]) });
  for (const c of capabilities) {
    if (chat.includes(c) || !PARTS_BY_TYPE[c].length) continue;
    const parts = c === "stt" ? ["custom headers (uploads take no extra body)"] : PARTS_BY_TYPE[c].map((p) => PART_NOUNS[p]);
    const same = groups.find((g) => !chat.includes(g.types[0]) && g.parts.join() === parts.join());
    if (same) same.types.push(c);
    else groups.push({ types: [c], parts });
  }
  const nouns = (types: readonly Capability[]) => listWords(types.map((t) => TYPE_NOUNS[t]));
  const untouched = capabilities.filter((c) => !PARTS_BY_TYPE[c].length);
  if (!groups.length) return `This target is sent ${nouns(untouched)} requests here, and they pass unchanged: none of these settings are applied.`;
  const sentences = [
    groups.length === 1
      ? `Applied to the ${nouns(groups[0].types)} requests RMT sends to this target: ${listWords(groups[0].parts)}.`
      : `Applied to the requests RMT sends to this target: ${groups.map((g) => `${nouns(g.types)} ${g.types.length === 1 ? "gets" : "get"} ${listWords(g.parts)}`).join("; ")}.`,
  ];
  const uploads = capabilities.flatMap((c) => (c === "image" ? ["an image edit"] : c === "video" ? ["a video from a file"] : []));
  if (uploads.length) sentences.push(`${capitalize(uploads.join(" or "))} is an upload: it gets the custom headers only.`);
  if (untouched.length) sentences.push(`${capitalize(nouns(untouched))} requests pass unchanged.`);
  return sentences.join(" ");
}

/** The b64_json extra body an image target can use, so clients get images inline rather than URLs. */
export const B64_EXTRA_BODY = '{\n  "response_format": "b64_json"\n}';
const TEMPLATE_THINKING_OFF = '{\n  "chat_template_kwargs": { "enable_thinking": false }\n}';
const EFFORT_NONE = '{\n  "reasoning_effort": "none"\n}';
/** How each provider's thinking switch looks in its final request (translators.py), for the extra body's example. */
const THINKING_OFF_BODY: Partial<Record<ProviderType, string>> = {
  ollama: EFFORT_NONE,
  openai: EFFORT_NONE,
  anthropic: '{\n  "thinking": { "type": "disabled" }\n}',
  gemini: '{\n  "generationConfig": { "thinkingConfig": { "thinkingLevel": "MINIMAL" } }\n}',
};

/**
 * The extra body's placeholder for a target sent `capabilities` (never a value): a chat target sees its provider's
 * raw thinking switch, an image target the b64_json answer, other JSON request types a neutral example, and a target
 * whose requests never take an extra body (speech to text, embeddings) none.
 */
export function extraBodyPlaceholder(capabilities: readonly Capability[] | undefined, provider: ProviderType | undefined): string {
  if (takesChat(capabilities)) return (provider && THINKING_OFF_BODY[provider]) || TEMPLATE_THINKING_OFF;
  if (capabilities!.includes("image")) return B64_EXTRA_BODY;
  return partsFor(capabilities).has("extraBody") ? '{\n  "field": "value"\n}' : "";
}

/** What `settings` hold in `parts`, the way the card's summary says it ("temp 0.2", "thinking off", "extra body"). */
export function partsSummary(settings: TargetSettings | null | undefined, parts: ReadonlySet<SettingsPart>): string[] {
  const s = normalizeSettings(settings);
  if (!s) return [];
  const out: string[] = [];
  if (parts.has("params")) out.push(...(s.params ?? []).map(paramSummary));
  if (parts.has("thinking") && s.thinking) out.push(`thinking ${s.thinking.level}`);
  if (parts.has("extraBody") && s.extra_body) out.push("extra body");
  if (parts.has("headers") && s.headers?.length) out.push(plural(s.headers.length, "header"));
  return out;
}
