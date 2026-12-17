"""What each provider type can be sent: the single capability matrix of RMT.

Every entry was checked against the provider's current official documentation or source (named in `source`, on the
`checked` date). Per provider:

* `allowed`: what an admin may tick. The server software really serves it AND RMT has a working transport for it
  (OpenAI passthrough, a translator or a `MediaAdapter`). Something a provider serves that RMT cannot talk to yet is
  not allowed (it is a follow-up, never a silent failure).
* `default`: what the backend form ticks for a NEW server of that type.
* `implicit`: what a server with no stored capabilities (NULL) is sent. This never changes for a provider type that
  existed before, so an upgraded server keeps exactly what it was sent (chat / completions / embeddings for every
  LLM provider, what the media servers serve for Piper, Voicebox and whisper.cpp).
* `reasons`: why a capability is not allowed, shown next to its disabled checkbox.

Only NEW saves are checked against `allowed`: a capability stored before stays (it is still routed as before) and
the UI marks it. The API serves this table read-only (`GET /api/admin/backends/providers`), so the UI never keeps
a copy of its own.

Keys are `ProviderType` values (this module imports nothing from `models`, which builds its lookups from it).
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Every capability, in the order the API and the UI list them.
CAPABILITIES = ("chat", "completions", "embeddings", "classify", "stt", "tts", "image", "video")
TEXT = ("chat", "completions", "embeddings")
CAPABILITY_LABELS = {
    "chat": "chat", "completions": "completions", "embeddings": "embeddings", "classify": "classification",
    "stt": "speech to text", "tts": "text to speech", "image": "image", "video": "video",
}


@dataclass(frozen=True)
class ProviderSupport:
    allowed: tuple[str, ...]
    default: tuple[str, ...]
    implicit: tuple[str, ...]
    source: str
    checked: str
    reasons: dict[str, str] = field(default_factory=dict)

    def reason(self, capability: str, label: str) -> str:
        return self.reasons.get(capability) or f"{label} servers do not serve {CAPABILITY_LABELS.get(capability, capability)} requests"


def _no(name: str, *capabilities: str, what: str = "endpoint") -> dict[str, str]:
    return {c: f"{name} has no {CAPABILITY_LABELS[c]} {what}" for c in capabilities}


PROVIDER_MATRIX: dict[str, ProviderSupport] = {
    # llama-server (tools/server/server.cpp, master, server_register_routes): POST /v1/chat/completions,
    # /v1/completions, /v1/embeddings, and for models that can generate or hear audio POST /v1/audio/speech (README
    # "POST /v1/audio/speech: OpenAI-compatible Speech API", also /tts) and POST /v1/audio/transcriptions (registered
    # next to it; the README mentions it with the transcription prompt), plus a realtime WebSocket. No image, video or
    # classification endpoint (/reranking and /v1/systemone are something else).
    "llamacpp": ProviderSupport(
        allowed=(*TEXT, "stt", "tts"), default=TEXT, implicit=TEXT,
        source="https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server.cpp (route registrations) and tools/server/README.md", checked="2026-12-15",
        reasons={
            "classify": "llama.cpp's server has no classification endpoint (/reranking and /v1/systemone are something else)",
            **_no("llama.cpp's server", "image", "video"),
        },
    ),
    # vLLM online serving docs (latest, 2026-12-04): chat, completions, embeddings, /v1/audio/transcriptions and
    # /translations (ASR models), and the pooling API's POST /classify (sequence classifiers; no /v1 prefix; RMT's
    # /v1/classify takes its request and answer shape). No /v1/audio/speech or /v1/images (the separate vLLM-Omni).
    "vllm": ProviderSupport(
        allowed=(*TEXT, "classify", "stt"), default=TEXT, implicit=TEXT,
        source="https://docs.vllm.ai/en/latest/serving/online_serving/ and /models/pooling_models/classify/", checked="2026-12-15",
        reasons={
            "tts": "vLLM has no text to speech endpoint (vLLM-Omni is a separate project)",
            "image": "vLLM has no image endpoint (vLLM-Omni is a separate project)",
            **_no("vLLM", "video"),
        },
    ),
    # Ollama OpenAI compatibility docs ("Endpoints"): /v1/chat/completions, /v1/completions, /v1/embeddings, /v1/models,
    # /v1/responses, /v1/audio/speech, /v1/audio/transcriptions and /v1/audio/translations; server/routes.go registers
    # r.POST("/v1/audio/transcriptions"), r.POST("/v1/audio/translations") and r.POST("/v1/audio/speech") (speech
    # needs a speech model, e.g. the docs' capabilities/speech page). No images or video.
    "ollama": ProviderSupport(
        allowed=(*TEXT, "stt", "tts"), default=TEXT, implicit=TEXT,
        source="https://docs.ollama.com/api/openai-compatibility and https://github.com/ollama/ollama/blob/main/server/routes.go", checked="2026-12-15",
        reasons={
            "classify": "Ollama has no classification endpoint",
            "image": "Ollama's OpenAI-compatible API documents no image endpoint",
            **_no("Ollama", "video"),
        },
    ),
    # Strata (github.com/Niko1221/Strata 0.2.31, docs/AI_REFERENCE.md and terminal/serve/server.py): POST
    # /v1/chat/completions, /v1/responses, /v1/messages, GET /v1/models, /health. Images: Handler._post dispatches
    # `elif path == "/v1/images/generations": self._images(req)`, which answers 404 images_not_set_up unless the config
    # has an "images" section (svc.images, set up by `setup --images`); serve/images.py takes OpenAI's request shape and
    # answers OpenAI's (b64_json by default). No /v1/completions or /v1/embeddings.
    "strata": ProviderSupport(
        allowed=("chat", "image"), default=("chat",), implicit=TEXT,
        source="https://github.com/Niko1221/Strata (terminal/serve/server.py Handler._post, serve/images.py, docs/AI_REFERENCE.md)", checked="2026-12-15",
        reasons={
            "completions": "Strata serves /v1/chat/completions but no /v1/completions",
            "embeddings": "Strata has no embeddings endpoint",
            **_no("Strata", "classify", "stt", "tts", "video"),
        },
    ),
    # Custom OpenAI-compatible servers: the admin knows what theirs serves, so everything may be ticked.
    "openai_compat": ProviderSupport(allowed=CAPABILITIES, default=TEXT, implicit=TEXT, source="(the admin's own server)", checked="2026-12-15"),
    # OpenAI deprecations page: the Videos API (Sora) shut down 2026-09-24; the last /v1/completions models
    # (gpt-3.5-turbo-instruct, babbage-002, davinci-002) shut down 2026-09-28. Chat, embeddings, audio and images remain.
    "openai": ProviderSupport(
        allowed=("chat", "embeddings", "stt", "tts", "image"), default=("chat", "embeddings", "stt", "tts", "image"), implicit=TEXT,
        source="https://developers.openai.com/api/docs/deprecations", checked="2026-12-15",
        reasons={
            "completions": "OpenAI shut down the last /v1/completions models on 2026-09-28",
            "classify": "OpenAI's API has no classification endpoint (moderation is a different API)",
            "video": "OpenAI shut down its Videos API (Sora) on 2026-09-24",
        },
    ),
    # Anthropic: the Messages API only. RMT's translator answers /v1/completions through it; there is no embeddings,
    # audio, image or video API.
    "anthropic": ProviderSupport(
        allowed=("chat", "completions"), default=("chat", "completions"), implicit=TEXT,
        source="https://docs.anthropic.com/en/api/messages (RMT translator: app/services/translators.py)", checked="2026-12-15",
        reasons=_no("Anthropic's API", "embeddings", "classify", "stt", "tts", "image", "video"),
    ),
    # Gemini API (ai.google.dev, now aistudio.google.com/docs): chat, completions and embeddings through RMT's translator
    # (generateContent, batchEmbedContents); text to speech through the native generateContent with AUDIO output and
    # image generation through Google's OpenAI-compatible /v1beta/openai/images/generations (GeminiMediaAdapter). There
    # is no speech-to-text endpoint (transcription is a chat prompt), image edits are not on the OpenAI-compatible
    # endpoint, and video generation is "not supported on the OpenAI-compatible /v1/videos endpoint".
    "gemini": ProviderSupport(
        allowed=(*TEXT, "tts", "image"), default=(*TEXT, "tts", "image"), implicit=TEXT,
        source="https://aistudio.google.com/docs/openai, /docs/speech-generation, /docs/image-generation, /docs/audio", checked="2026-12-15",
        reasons={
            "classify": "Gemini has no classification endpoint",
            "stt": "Gemini has no speech to text endpoint (transcription is a chat prompt there)",
            "video": "Gemini's video generation is not served on an endpoint RMT speaks",
        },
    ),
    # piper1-gpl HTTP server: POST /synthesize (WAV), GET /voices.
    "piper": ProviderSupport(
        allowed=("tts",), default=("tts",), implicit=("tts",),
        source="https://github.com/OHF-Voice/piper1-gpl (HTTP server; checked for 1.2.0)", checked="2026-12-10",
        reasons={c: "Piper only speaks text (text to speech)" for c in CAPABILITIES if c != "tts"},
    ),
    # jamiepine/voicebox: OpenAI /v1/audio/speech and /v1/audio/transcriptions, native /generate/stream and /transcribe.
    "voicebox": ProviderSupport(
        allowed=("stt", "tts"), default=("stt", "tts"), implicit=("stt", "tts"),
        source="https://github.com/jamiepine/voicebox (server routes; checked for 1.2.0)", checked="2026-12-10",
        reasons={c: "Voicebox serves speech only (speech to text, text to speech)" for c in CAPABILITIES if c not in ("stt", "tts")},
    ),
    # Hugging Face text-embeddings-inference (TEI 1.10, openapi.json + router source): one model per server: embeddings
    # (OpenAI-compatible POST /v1/embeddings) or a sequence classifier (POST /predict, answered as label / score lists;
    # mapped to RMT's /v1/classify shape), plus /rerank. GET /info names the model and its labels, GET /health.
    "tei": ProviderSupport(
        allowed=("embeddings", "classify"), default=("embeddings", "classify"), implicit=("embeddings", "classify"),
        source="https://huggingface.github.io/text-embeddings-inference/openapi.json", checked="2026-12-15",
        reasons={c: "Text Embeddings Inference serves embeddings and classifiers only" for c in CAPABILITIES if c not in ("embeddings", "classify")},
    ),
    # Infinity v3 (michaelfeil/infinity, openapi.json): POST /v1/embeddings (OpenAI-compatible) and POST /v1/classify,
    # whose request and answer are vLLM's classification shape; GET /v1/models, GET /health.
    "infinity": ProviderSupport(
        allowed=("embeddings", "classify"), default=("embeddings", "classify"), implicit=("embeddings", "classify"),
        source="https://michaelfeil.eu/infinity/main/v3/api/ (openapi.json)", checked="2026-12-15",
        reasons={c: "Infinity serves embeddings and classifiers only" for c in CAPABILITIES if c not in ("embeddings", "classify")},
    ),
    # whisper.cpp server: POST /inference (transcribe or translate), GET /health.
    "whispercpp": ProviderSupport(
        allowed=("stt",), default=("stt",), implicit=("stt",),
        source="https://github.com/ggml-org/whisper.cpp (examples/server; checked for 1.2.0)", checked="2026-12-10",
        reasons={c: "whisper.cpp's server only transcribes (speech to text)" for c in CAPABILITIES if c != "stt"},
    ),
}

# What the 1.2.0 API accepted on a backend save, per provider type: it knew these seven capabilities and refused only
# media for Anthropic / Gemini and anything a media server does not do. Within 1.x a save may still name any of them
# (no breaking API changes): what the matrix does not allow is saved with a warning (`capability_warnings`), never
# refused. RMT 2.0 refuses it (CHANGELOG, Deprecated). Provider types and capabilities added since (tei, infinity,
# classify) follow the matrix only.
CAPABILITIES_1_2_0 = ("chat", "completions", "embeddings", "stt", "tts", "image", "video")
ACCEPTED_IN_1_2_0: dict[str, tuple[str, ...]] = {
    **{name: CAPABILITIES_1_2_0 for name in ("llamacpp", "vllm", "ollama", "strata", "openai_compat", "openai")},
    "anthropic": TEXT,
    "gemini": TEXT,
    "piper": ("tts",),
    "voicebox": ("stt", "tts"),
    "whispercpp": ("stt",),
}


def accepted_capabilities(provider: str) -> tuple[str, ...]:
    """What a 1.x save of a `provider` server may name: the matrix's `allowed`, plus whatever 1.2.0 accepted."""
    support = PROVIDER_MATRIX[provider]
    legacy = ACCEPTED_IN_1_2_0.get(provider, ())
    return tuple(c for c in CAPABILITIES if c in support.allowed or c in legacy)


def scope_key(capabilities: list[str] | tuple[str, ...] | None) -> str:
    """A rule's "Applies to" as one canonical string (capabilities in CAPABILITIES order, comma-joined); "" = NULL,
    every request type no other rule of the same name handles. Rules of one name are unique per scope key."""
    if not capabilities:
        return ""
    wanted = set(capabilities)
    return ",".join(c for c in CAPABILITIES if c in wanted)


for _name, _support in PROVIDER_MATRIX.items():
    assert set(_support.allowed) <= set(CAPABILITIES), _name
    assert set(_support.default) <= set(_support.allowed), _name
    assert not set(_support.reasons) & set(_support.allowed), _name


def matrix_payload(labels: dict[str, str] | None = None) -> dict:
    """The matrix as the API serves it (and the frontend's test fixture holds it)."""
    labels = labels or {}
    providers = {}
    for name, support in PROVIDER_MATRIX.items():
        label = labels.get(name, name)
        providers[name] = {
            "allowed": list(support.allowed),
            "default": list(support.default),
            "implicit": list(support.implicit),
            "reasons": {c: support.reason(c, label) for c in CAPABILITIES if c not in support.allowed},
            "source": support.source,
            "checked": support.checked,
        }
    return {"capabilities": list(CAPABILITIES), "providers": providers}
