import type { ProviderType } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * `defaultBaseUrl` is only pre-filled for cloud providers (their public API base is a fact, not a guess).
 * Local servers start with an EMPTY Base URL and only show `placeholderUrl` as a muted hint. `hint` is shown under the
 * provider picker of the backend form (what used to come with the media presets).
 */
export const PROVIDER_META: Record<ProviderType, { label: string; short: string; color: string; defaultBaseUrl: string; placeholderUrl: string; healthPath: string; cloud: boolean; hint?: string }> = {
  llamacpp: { label: "llama.cpp", short: "λ", color: "text-orange-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:8080", healthPath: "/health", cloud: false },
  vllm: { label: "vLLM", short: "V", color: "text-sky-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:8000", healthPath: "/health", cloud: false },
  ollama: { label: "Ollama", short: "O", color: "text-zinc-200", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:11434", healthPath: "/api/tags", cloud: false },
  strata: { label: "Strata", short: "S", color: "text-fuchsia-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:8000", healthPath: "/v1/models", cloud: false },
  openai_compat: {
    label: "Custom (OpenAI-compatible)", short: "⌁", color: "text-teal-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:8000", healthPath: "/v1/models", cloud: false,
    hint: "Any OpenAI-compatible server (Speaches, faster-whisper-server, openedai-speech, Kokoro-FastAPI, LocalAI, ...): tick what it serves below.",
  },
  openai: { label: "OpenAI", short: "AI", color: "text-emerald-400", defaultBaseUrl: "https://api.openai.com", placeholderUrl: "https://api.openai.com", healthPath: "/v1/models", cloud: true },
  anthropic: { label: "Anthropic Claude", short: "A", color: "text-amber-300", defaultBaseUrl: "https://api.anthropic.com", placeholderUrl: "https://api.anthropic.com", healthPath: "/v1/models", cloud: true },
  gemini: {
    label: "Google Gemini", short: "G", color: "text-blue-400", defaultBaseUrl: "https://generativelanguage.googleapis.com", placeholderUrl: "https://generativelanguage.googleapis.com", healthPath: "/v1/models", cloud: true,
    hint: "Text to speech uses Gemini's TTS models (e.g. gemini-2.5-flash-preview-tts; WAV or PCM, voices such as Kore or Puck) and images its image models (e.g. gemini-2.5-flash-image; generation, no edits). Add those names under Custom models (Capabilities & models tab) if they are not discovered.",
  },
  piper: {
    label: "Piper (text to speech)", short: "P", color: "text-lime-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:5000", healthPath: "/health", cloud: false,
    hint: "piper1-gpl HTTP server (python3 -m piper_tts.http_server). Voices are discovered from /voices and routed as models: the model picks the voice (a request's voice is ignored); it returns WAV only.",
  },
  voicebox: {
    label: "Voicebox", short: "VB", color: "text-pink-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:17493", healthPath: "/health", cloud: false,
    hint: "Uses Voicebox's OpenAI-compatible routes (voice = a voice profile name or id), and its native API on older builds.",
  },
  tei: {
    label: "Text Embeddings Inference (TEI)", short: "TE", color: "text-yellow-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:8080", healthPath: "/health", cloud: false,
    hint: "Hugging Face text-embeddings-inference: one model per server, an embedding model or a sequence classifier (its /predict answers /v1/classify). The model is discovered from /info.",
  },
  infinity: {
    label: "Infinity", short: "∞", color: "text-indigo-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:7997", healthPath: "/health", cloud: false,
    hint: "michaelfeil/infinity v3: embeddings and classifiers at /v1/embeddings and /v1/classify; models are discovered from /v1/models.",
  },
  whispercpp: {
    label: "whisper.cpp (speech to text)", short: "W", color: "text-cyan-400", defaultBaseUrl: "", placeholderUrl: "e.g. http://localhost:8080", healthPath: "/health", cloud: false,
    hint: "whisper.cpp has no model list: put the names clients ask for (e.g. whisper-1) under Custom models (Capabilities & models tab).",
  },
};

/** The provider picker of the backend form, grouped by what the servers do (labels are section headings). */
export const PROVIDER_GROUPS: Array<{ label: string; providers: ProviderType[] }> = [
  { label: "Language models (self-hosted)", providers: ["llamacpp", "vllm", "ollama", "strata"] },
  { label: "Cloud APIs", providers: ["openai", "anthropic", "gemini"] },
  { label: "Speech", providers: ["piper", "whispercpp", "voicebox"] },
  { label: "Embeddings & classification", providers: ["tei", "infinity"] },
  { label: "Generic", providers: ["openai_compat"] },
];

export function providerLabel(provider: ProviderType): string {
  return PROVIDER_META[provider]?.label ?? provider;
}

export function ProviderIcon({ provider, className }: { provider: ProviderType; className?: string }) {
  const meta = PROVIDER_META[provider] ?? PROVIDER_META.openai_compat;
  return (
    <span
      className={cn(
        "inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-border bg-background/60 font-mono text-xs font-bold",
        meta.color,
        className,
      )}
      title={meta.label}
      aria-label={meta.label}
    >
      {provider === "openai" ? (
        <svg viewBox="0 0 24 24" className="h-4 w-4" fill="currentColor" aria-hidden>
          <path d="M22.28 9.82a5.98 5.98 0 0 0-.52-4.91 6.05 6.05 0 0 0-6.51-2.9A6.07 6.07 0 0 0 4.98 4.18a5.98 5.98 0 0 0-4 2.9 6.05 6.05 0 0 0 .74 7.1 5.98 5.98 0 0 0 .51 4.91 6.05 6.05 0 0 0 6.52 2.9 5.98 5.98 0 0 0 4.5 2.01 6.06 6.06 0 0 0 5.77-4.21 5.98 5.98 0 0 0 4-2.9 6.06 6.06 0 0 0-.75-7.07Zm-9.02 12.61a4.48 4.48 0 0 1-2.88-1.04l.14-.08 4.78-2.76a.8.8 0 0 0 .39-.68v-6.74l2.02 1.17a.07.07 0 0 1 .04.05v5.58a4.5 4.5 0 0 1-4.49 4.5Zm-9.66-4.12a4.47 4.47 0 0 1-.54-3.01l.14.09 4.78 2.76a.77.77 0 0 0 .78 0l5.84-3.37v2.33a.08.08 0 0 1-.03.06L9.74 19.95a4.5 4.5 0 0 1-6.14-1.64ZM2.34 7.9a4.49 4.49 0 0 1 2.37-1.97v5.68a.77.77 0 0 0 .39.68l5.81 3.35-2.02 1.17a.08.08 0 0 1-.07 0L4 14.03a4.5 4.5 0 0 1-1.66-6.13Zm16.6 3.86-5.84-3.4 2.02-1.16a.08.08 0 0 1 .07 0l4.83 2.79a4.49 4.49 0 0 1-.68 8.1v-5.68a.79.79 0 0 0-.4-.65Zm2.01-3.02-.14-.09-4.77-2.78a.78.78 0 0 0-.79 0L9.41 9.23V6.9a.07.07 0 0 1 .03-.06l4.83-2.79a4.5 4.5 0 0 1 6.68 4.66ZM8.31 12.86l-2.02-1.16a.08.08 0 0 1-.04-.06V6.07a4.5 4.5 0 0 1 7.38-3.45l-.14.08-4.78 2.76a.8.8 0 0 0-.39.68v6.72Zm1.1-2.37L12 8.99l2.6 1.5v3l-2.6 1.5-2.6-1.5Z" />
        </svg>
      ) : (
        meta.short
      )}
    </span>
  );
}

/** Only the Custom provider has an editable health path; every other provider is locked to its own default. */
export const CUSTOM_PROVIDER: ProviderType = "openai_compat";
