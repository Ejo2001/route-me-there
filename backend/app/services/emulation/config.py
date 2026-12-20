"""The emulated providers: what each kind is, its settings (every emulation is OFF until an admin turns it on) and
their validation. Stored one row per kind in `emulation_settings` (migration 0022); no row = the kind's defaults."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

OPTIONS_VERSION = 1
AUTH_NONE = "none"
AUTH_API_KEY = "api_key"
ACTING_KINDS = ("user", "key")
MAX_CIDRS = 100
WILDCARDS = ("0.0.0.0", "::")
_PRINTABLE = re.compile(r"^[\x20-\x7e]+$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8})*$")

# The languages Whisper transcribes (openai/whisper v20250625, whisper/tokenizer.py LANGUAGES, checked 2026-12-18):
# what the Wyoming emulation advertises for its speech to text models unless the admin narrows it.
WHISPER_LANGUAGES = (
    "en", "zh", "de", "es", "ru", "ko", "fr", "ja", "pt", "tr", "pl", "ca", "nl", "ar", "sv", "it", "id", "hi", "fi", "vi",
    "he", "uk", "el", "ms", "cs", "ro", "da", "hu", "ta", "no", "th", "ur", "hr", "bg", "lt", "la", "mi", "ml", "cy", "sk",
    "te", "fa", "lv", "bn", "sr", "az", "sl", "kn", "et", "mk", "br", "eu", "is", "hy", "ne", "mn", "bs", "kk", "sq", "sw",
    "gl", "mr", "pa", "si", "km", "sn", "yo", "so", "af", "oc", "ka", "be", "tg", "sd", "gu", "am", "yi", "lo", "uz", "fo",
    "ht", "ps", "tk", "nn", "mt", "sa", "lb", "my", "bo", "tl", "mg", "as", "tt", "haw", "ln", "ha", "ba", "jw", "su", "yue",
)


def _languages(values: list[str]) -> list[str]:
    if len(values) > 200:
        raise ValueError("at most 200 languages")
    out: list[str] = []
    for value in values:
        value = str(value).strip()
        if not _LANGUAGE.match(value):
            raise ValueError(f"'{value}' is not a language code (e.g. en, en-US, sv_SE)")
        if value not in out:
            out.append(value)
    return out


def _printable(value: str, what: str, limit: int = 128) -> str:
    value = str(value).strip()
    if not value or len(value) > limit or not _PRINTABLE.match(value):
        raise ValueError(f"{what} must be 1 to {limit} printable characters")
    return value


class OllamaOptions(BaseModel):
    """Ollama API emulation."""

    model_config = ConfigDict(extra="forbid")
    v: int = OPTIONS_VERSION
    # Connections open at once, idle ones included; more are refused with 503 at accept, before anything is read.
    max_connections: int = Field(default=32, ge=1, le=256)
    # The same from one address (never more than max_connections - 1), so sockets that never send a request from one
    # address cannot take every slot.
    max_connections_per_address: int = Field(default=8, ge=1, le=256)
    # Largest request body (images travel base64 inside the JSON), refused with 413 while it is read.
    max_body_mb: int = Field(default=20, ge=1, le=200)


class WyomingOptions(BaseModel):
    """Wyoming speech service emulation (one service: speech to text and text to speech)."""

    model_config = ConfigDict(extra="forbid")
    v: int = OPTIONS_VERSION
    # Home Assistant never names a model in `transcribe`: this one answers ("" = the first visible one).
    stt_model: str = Field(default="", max_length=255)
    stt_languages: list[str] = Field(default_factory=lambda: list(WHISPER_LANGUAGES))
    # For voices whose language cannot be read from their name (Piper's en_US-lessac-medium can).
    tts_languages: list[str] = Field(default_factory=lambda: ["en"])
    # Sent as OpenAI's `voice` when the client names no speaker, or one a voice's speakers list leaves out.
    default_speaker: str = Field(default="alloy", max_length=128)
    # Voice (an RMT text to speech model) -> the speakers it is advertised with.
    voice_speakers: dict[str, list[str]] = Field(default_factory=dict)
    synthesize_streaming: bool = True
    max_audio_seconds: int = Field(default=60, ge=5, le=600)
    max_text_chars: int = Field(default=5000, ge=100, le=100_000)
    max_sentence_chars: int = Field(default=1000, ge=50, le=10_000)
    max_session_sentences: int = Field(default=40, ge=1, le=500)
    idle_timeout_s: float = Field(default=30, ge=5, le=600)
    # Between events of a streaming speech session: a slow local LLM may pause mid-answer (a tool call).
    session_idle_timeout_s: float = Field(default=120, ge=10, le=600)
    max_connection_s: float = Field(default=300, ge=30, le=3600)
    max_connections: int = Field(default=8, ge=1, le=64)

    @field_validator("stt_languages", "tts_languages")
    @classmethod
    def _check_languages(cls, value: list[str]) -> list[str]:
        return _languages(value)

    @field_validator("default_speaker")
    @classmethod
    def _check_speaker(cls, value: str) -> str:
        return _printable(value, "the default speaker") if value.strip() else ""

    @field_validator("voice_speakers")
    @classmethod
    def _check_voice_speakers(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        if len(value) > 50:
            raise ValueError("speakers for at most 50 voices")
        out: dict[str, list[str]] = {}
        for voice, speakers in value.items():
            voice = _printable(voice, "a voice name", 255)
            if len(speakers) > 64:
                raise ValueError(f"at most 64 speakers for '{voice}'")
            names: list[str] = []
            for speaker in speakers:
                speaker = _printable(speaker, f"a speaker of '{voice}'")
                if speaker not in names:
                    names.append(speaker)
            if names:
                out[voice] = names
        return out


@dataclass(frozen=True)
class EmulationKind:
    kind: str
    label: str
    default_port: int
    auth_modes: tuple[str, ...]
    # What the card starts with the first time an admin turns it on.
    default_auth: str
    options: type[BaseModel]


EMULATIONS: dict[str, EmulationKind] = {
    # Ollama's own default port (OLLAMA_HOST 127.0.0.1:11434). Home Assistant's Ollama integration has an API key field.
    "ollama": EmulationKind("ollama", "Ollama API", 11434, (AUTH_API_KEY, AUTH_NONE), AUTH_API_KEY, OllamaOptions),
    # Wyoming's customary port (wyoming-faster-whisper 10300). The protocol has no authentication at all.
    "wyoming": EmulationKind("wyoming", "Wyoming speech", 10300, (AUTH_NONE,), AUTH_NONE, WyomingOptions),
}


@dataclass(frozen=True)
class EmulationConfig:
    """One kind's settings as the manager and the listeners read them (a snapshot: a save replaces it)."""

    kind: str
    enabled: bool = False
    bind_host: str = "0.0.0.0"
    port: int = 0
    allow_cidrs: tuple[str, ...] = ()
    auth_mode: str = AUTH_NONE
    acting_kind: str | None = None
    acting_user_id: int | None = None
    acting_api_key_id: int | None = None
    # `models.identity_ref` of the acting identity when it was chosen; a row with another reference is someone else.
    acting_ref: str | None = None
    options: Any = None
    updated_at: datetime | None = None
    revision: int = 0
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = field(default=(), compare=False)

    @property
    def address(self) -> tuple[str, int]:
        return self.bind_host, self.port

    @property
    def identity_missing(self) -> bool:
        """An acting identity was chosen and has since been deleted (its id went NULL), or it has no reference to tell
        it from a later row under the same id: fail closed."""
        if self.acting_kind == "user":
            return self.acting_user_id is None or not self.acting_ref
        if self.acting_kind == "key":
            return self.acting_api_key_id is None or not self.acting_ref
        return False

    def allows(self, host: str | None) -> bool:
        """Whether a TCP peer may talk to this emulation: an empty list admits everyone (only with an API key)."""
        if not self.networks:
            return self.auth_mode == AUTH_API_KEY
        ip = peer_address(host)
        return ip is not None and any(ip in net for net in self.networks if ip.version == net.version)


def peer_address(host: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The peer's address, an IPv4-mapped IPv6 address (a dual-stack socket) as the IPv4 address it is."""
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def normalise_cidr(value: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    net = ipaddress.ip_network(str(value).strip(), strict=False)
    if isinstance(net, ipaddress.IPv6Network) and net.network_address.ipv4_mapped is not None and net.prefixlen >= 96:
        return ipaddress.ip_network(f"{net.network_address.ipv4_mapped}/{net.prefixlen - 96}", strict=False)
    return net


def options_for(kind: str, stored: Any) -> BaseModel:
    """A kind's options from a stored row (NULL, an older version or a hand-edited value: the defaults)."""
    model = EMULATIONS[kind].options
    if isinstance(stored, dict):
        try:
            return model.model_validate(stored)
        except ValidationError:
            pass
    return model()


def config_from_row(kind: str, row: Any | None) -> EmulationConfig:
    spec = EMULATIONS[kind]
    if row is None:
        return EmulationConfig(kind=kind, port=spec.default_port, auth_mode=spec.default_auth, options=spec.options())
    cidrs = tuple(str(c) for c in (row.allow_cidrs or []))
    networks = []
    for cidr in cidrs:
        try:
            networks.append(normalise_cidr(cidr))
        except ValueError:
            continue  # hand-edited row: the API never stores such a value, and an unparsable entry admits nobody
    return EmulationConfig(
        kind=kind, enabled=bool(row.enabled), bind_host=row.bind_host or "0.0.0.0", port=int(row.port or spec.default_port),
        allow_cidrs=cidrs, auth_mode=row.auth_mode if row.auth_mode in spec.auth_modes else spec.auth_modes[0],
        acting_kind=row.acting_kind if row.acting_kind in ACTING_KINDS else None, acting_user_id=row.acting_user_id,
        acting_api_key_id=row.acting_api_key_id, acting_ref=row.acting_ref, options=options_for(kind, row.options),
        updated_at=row.updated_at, revision=int(row.revision or 0), networks=tuple(networks),
    )


class SettingsProblem(ValueError):
    """A setting that cannot be saved: the field it concerns and why (rendered as FastAPI's 422 detail)."""

    def __init__(self, field_name: str, message: str):
        super().__init__(message)
        self.field = field_name
        self.message = message

    def detail(self) -> list[dict[str, Any]]:
        return [{"loc": ["body", *self.field.split(".")], "msg": self.message, "type": "value_error"}]


def check_bind_host(value: str) -> str:
    value = str(value).strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        raise SettingsProblem("bind_host", "The bind address must be an IP address of this host (0.0.0.0 = every IPv4 interface, :: = every interface).") from None


def covers_everyone(networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] | tuple) -> int | None:
    """The IP version (4 or 6) whose every address the allow-list admits as a whole, or None: 0.0.0.0/1 plus
    128.0.0.0/1 is 0.0.0.0/0. The frontend's coversEveryone follows the same cases (tests/data/allow_list_everyone.json)."""
    for version in (4, 6):
        family = [net for net in networks if net.version == version]
        if any(net.prefixlen == 0 for net in ipaddress.collapse_addresses(family)):
            return version
    return None


def everyone_problem(cidrs: list[str] | tuple[str, ...], version: int) -> str:
    entries = ", ".join(c for c in cidrs if (":" in c) == (version == 6))
    return f"{entries} admit every IPv{version} address: without authentication the allow-list must restrict who can connect."


def check_cidrs(values: list[str], auth_mode: str) -> list[str]:
    if len(values) > MAX_CIDRS:
        raise SettingsProblem("allow_cidrs", f"At most {MAX_CIDRS} addresses or networks.")
    out: list[str] = []
    for value in values:
        if not str(value).strip():
            continue
        try:
            net = normalise_cidr(value)
        except ValueError:
            raise SettingsProblem("allow_cidrs", f"'{value}' is not an IP address or network (e.g. 192.168.1.0/24, 10.0.0.5).") from None
        if str(net) not in out:
            out.append(str(net))
    # The list as a whole, never one entry at a time: two halves admit as much as one /0.
    version = covers_everyone([ipaddress.ip_network(c) for c in out]) if auth_mode == AUTH_NONE else None
    if version is not None:
        raise SettingsProblem("allow_cidrs", everyone_problem(out, version))
    return out


def addresses_overlap(a: str, b: str) -> bool:
    return a == b or a in WILDCARDS or b in WILDCARDS


def check_config(config: EmulationConfig, others: list[EmulationConfig], reserved_ports: set[int]) -> None:
    """What an enabled emulation needs before it may listen. Raises SettingsProblem."""
    if not 1 <= config.port <= 65535:
        raise SettingsProblem("port", "The port must be between 1 and 65535.")
    if config.port in reserved_ports:
        raise SettingsProblem("port", f"Port {config.port} is one of RMT's own listeners.")
    for other in others:
        if other.kind != config.kind and other.enabled and other.port == config.port and addresses_overlap(other.bind_host, config.bind_host):
            raise SettingsProblem("port", f"Port {config.port} is already used by the {EMULATIONS[other.kind].label} emulation.")
    if config.acting_kind is not None and config.acting_kind not in ACTING_KINDS:
        raise SettingsProblem("acting_kind", "Acts as must be a user or an API key.")
    if not config.enabled:
        return
    if config.auth_mode == AUTH_NONE:
        if not config.allow_cidrs:
            raise SettingsProblem("allow_cidrs", "Without authentication an allow-list is required: add the addresses that may connect (e.g. your Home Assistant's).")
        if config.acting_kind is None or config.identity_missing:
            raise SettingsProblem("acting_kind", "Without authentication requests run as a user or an API key: choose who (their model access, quotas and logging apply).")
