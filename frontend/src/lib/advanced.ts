/* Per-target Advanced Settings: the model behind the builder's "Advanced Settings" drawer.
 *
 * A target (primary, fallback, race / group / load balancer member) can inject generation parameters, a thinking
 * level, an extra body and custom headers into the requests RMT sends it. The rules mirror
 * backend/app/services/target_settings.py; the server validates again on save. Framework-free so it is unit tested
 * directly.
 */
import type { CustomHeader, ParamName, ParamSetting, ProviderType, SettingMode, TargetSettings, ThinkingLevel } from "./api";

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
  hint: string;
  placeholder: string;
}

export const PARAM_SPECS: ParamSpec[] = [
  { name: "temperature", label: "Temperature", kind: "float", min: 0, max: 2, step: 0.05, hint: "0 to 2. Lower is more focused, higher more varied.", placeholder: "0.7" },
  { name: "top_p", label: "Top P", kind: "float", min: 0, max: 1, step: 0.05, hint: "0 to 1 (nucleus sampling).", placeholder: "0.9" },
  { name: "top_k", label: "Top K", kind: "int", min: 0, step: 1, hint: "A whole number, 0 or more.", placeholder: "40" },
  { name: "min_p", label: "Min P", kind: "float", min: 0, max: 1, step: 0.01, hint: "0 to 1.", placeholder: "0.05" },
  { name: "max_tokens", label: "Max tokens", kind: "int", min: 1, max: 2147483647, step: 1, hint: "A whole number, 1 or more (sent as max_completion_tokens to OpenAI).", placeholder: "1024" },
  { name: "presence_penalty", label: "Presence penalty", kind: "float", min: -2, max: 2, step: 0.1, hint: "-2 to 2.", placeholder: "0" },
  { name: "frequency_penalty", label: "Frequency penalty", kind: "float", min: -2, max: 2, step: 0.1, hint: "-2 to 2.", placeholder: "0" },
  { name: "repetition_penalty", label: "Repetition penalty", kind: "float", min: 0, aboveMin: true, step: 0.05, hint: "More than 0 (1 = no penalty).", placeholder: "1.1" },
  { name: "seed", label: "Seed", kind: "int", step: 1, hint: "A whole number.", placeholder: "42" },
  { name: "stop", label: "Stop sequences", kind: "stop", hint: `Up to ${MAX_STOP_SEQUENCES}, one per line.`, placeholder: "</s>" },
];
export const PARAM_NAMES = PARAM_SPECS.map((s) => s.name);

export const THINKING_LEVELS: Array<{ value: ThinkingLevel; label: string }> = [
  { value: "off", label: "Off" },
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
];

export const MODE_LABELS: Record<SettingMode, string> = {
  override: "Override (always)",
  default: "Default (only if the client didn't send it)",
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

/** A short summary for tooltips: "temperature, thinking off, 2 headers". Never shows a header name or value. */
export function settingsSummary(settings: TargetSettings | null | undefined): string {
  const s = normalizeSettings(settings);
  if (!s) return "No advanced settings";
  const parts: string[] = (s.params ?? []).map((p) => p.name);
  if (s.thinking) parts.push(`thinking ${s.thinking.level}`);
  if (s.extra_body) parts.push("extra body");
  if (s.headers?.length) parts.push(`${s.headers.length} header${s.headers.length === 1 ? "" : "s"}`);
  return parts.join(", ");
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
