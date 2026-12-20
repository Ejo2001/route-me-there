"""Pydantic request/response schemas for auth and admin APIs."""
from __future__ import annotations

import re
from datetime import datetime
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, computed_field, field_validator, model_serializer, model_validator

from app.db.models import CAPABILITIES, DEFAULT_WORKSPACE, BackendStatus, OfflinePolicy, ProviderType, RoutingMode, UserRole, provider_capabilities
from app.db.provider_matrix import PROVIDER_MATRIX, accepted_capabilities
from app.services import avatars, target_settings
from app.services.target_settings import MASK


# ---------------------------------------------------------------- auth
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


DatabaseEngine = Literal["sqlite", "postgresql", "mysql"]


class DatabaseConfig(BaseModel):
    """Database chosen in the first-run wizard. SQLite needs nothing; the others need fields or a full URI."""

    engine: DatabaseEngine = "sqlite"
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    uri: str | None = Field(default=None, max_length=2048)

    @property
    def is_default_sqlite(self) -> bool:
        return self.engine == "sqlite" and not (self.uri or "").strip()


class DatabaseTestResult(BaseModel):
    ok: bool
    engine: DatabaseEngine
    detail: str
    server_version: str | None = None
    latency_ms: float | None = None


class SetupRequest(BaseModel):
    username: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=8, max_length=1024)
    gateway_name: str = Field(default="RMT Gateway", min_length=1, max_length=128)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)

    @field_validator("gateway_name")
    @classmethod
    def _gateway_name(cls, value: str):
        return value.strip() or "RMT Gateway"


def _clean_acl(value):
    """Normalise an ACL list: strings/ints, de-duplicated, "*" collapses to ["*"]."""
    if value is None:
        return ["*"]
    items: list[str] = []
    for v in value:
        if v is None:
            continue
        text = str(v).strip()
        if text and text not in items:
            items.append(text)
    return ["*"] if "*" in items else items


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    role: UserRole = UserRole.ADMIN
    is_active: bool = True
    can_create_keys: bool = True
    can_manage_routes: bool = False
    can_manage_backends: bool = False
    allowed_backends: list[str] = Field(default_factory=lambda: ["*"])
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    rate_limit_rpm: int | None = None
    rate_limit_rph: int | None = None
    rate_limit_rpd: int | None = None
    token_limit_hour: int | None = None
    token_limit_day: int | None = None
    token_limit_week: int | None = None
    token_limit_month: int | None = None
    created_at: datetime
    updated_at: datetime | None = None
    last_login_at: datetime | None = None
    # The stored file name stays server side; clients get the URL it is served at.
    avatar_path: str | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def avatar_url(self) -> str | None:
        return avatars.avatar_url(self.avatar_path)

    @field_validator("allowed_backends", "allowed_models", mode="before")
    @classmethod
    def _acl(cls, value):
        return _clean_acl(value)


class UserUsage(BaseModel):
    """Consumption against the user's quotas (for the per-user usage bars)."""

    requests_last_minute: int = 0
    requests_last_hour: int = 0
    requests_last_day: int = 0
    tokens_last_hour: int = 0
    tokens_last_day: int = 0
    tokens_last_week: int = 0
    tokens_last_month: int = 0
    requests_total: int = 0
    # All-time spend, always broken down: prompt (input) + completion (output) = total.
    prompt_tokens_total: int = 0
    completion_tokens_total: int = 0
    tokens_total: int = 0
    api_keys: int = 0


class UserWithUsage(UserOut):
    usage: UserUsage = Field(default_factory=UserUsage)


_QUOTA = Field(default=None, ge=1, le=1_000_000_000)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=8, max_length=1024)
    role: UserRole = UserRole.USER
    is_active: bool = True
    can_create_keys: bool = True
    can_manage_routes: bool = False
    can_manage_backends: bool = False
    allowed_backends: list[str] = Field(default_factory=lambda: ["*"])
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    rate_limit_rpm: int | None = _QUOTA
    rate_limit_rph: int | None = _QUOTA
    rate_limit_rpd: int | None = _QUOTA
    token_limit_hour: int | None = _QUOTA
    token_limit_day: int | None = _QUOTA
    token_limit_week: int | None = _QUOTA
    token_limit_month: int | None = _QUOTA

    @field_validator("username")
    @classmethod
    def _username(cls, value: str):
        value = value.strip()
        if not re.match(r"^[A-Za-z0-9._@-]{3,128}$", value):
            raise ValueError("username may contain letters, digits, dots, dashes, underscores and @")
        return value

    @field_validator("allowed_backends", "allowed_models", mode="before")
    @classmethod
    def _acl(cls, value):
        return _clean_acl(value)


class UserUpdate(BaseModel):
    """Partial update. Quota/limit fields set to null explicitly clear the limit (use exclude_unset)."""

    role: UserRole | None = None
    is_active: bool | None = None
    can_create_keys: bool | None = None
    can_manage_routes: bool | None = None
    can_manage_backends: bool | None = None
    allowed_backends: list[str] | None = None
    allowed_models: list[str] | None = None
    rate_limit_rpm: int | None = _QUOTA
    rate_limit_rph: int | None = _QUOTA
    rate_limit_rpd: int | None = _QUOTA
    token_limit_hour: int | None = _QUOTA
    token_limit_day: int | None = _QUOTA
    token_limit_week: int | None = _QUOTA
    token_limit_month: int | None = _QUOTA

    @field_validator("allowed_backends", "allowed_models", mode="before")
    @classmethod
    def _acl(cls, value):
        return None if value is None else _clean_acl(value)


class PasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=1024)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)


class SetupStatus(BaseModel):
    needs_setup: bool
    # The wizard hides the database step when DATABASE_URL is forced through the environment.
    database_url_forced: bool = False
    database_engine: DatabaseEngine = "sqlite"


# "Max Connection Visuals": curved lanes drawn per hop on the topology (admin and kiosk).
TOPOLOGY_MAX_LANES_DEFAULT = 5
TOPOLOGY_MAX_LANES_LIMIT = 20


class GatewaySettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str
    endpoint_slug: str | None
    # Paths (relative to this host) at which the OpenAI-compatible API answers.
    api_paths: list[str] = Field(default_factory=lambda: ["/v1"])
    public_base_url: str | None = None
    allow_v1_on_admin_port: bool = False
    require_api_keys: bool = False
    emulate_requested_model: bool = True
    log_chat_content: bool = False
    smart_auto_routing_enabled: bool = True
    # Kiosk display (/kioskTopology). The passcode itself is never returned, only whether one is set.
    kiosk_enabled: bool = False
    kiosk_show_users: bool = True
    kiosk_shown_users: list[int] = Field(default_factory=list)
    kiosk_show_keys: bool = False
    kiosk_hidden_keys: list[int] = Field(default_factory=list)
    kiosk_show_models: bool = True
    kiosk_show_tags: bool = False
    kiosk_show_hardware: bool = False
    kiosk_auto_fit: bool = True
    topology_max_lanes: int = TOPOLOGY_MAX_LANES_DEFAULT
    kiosk_passcode_set: bool = False
    kiosk_passcode_set_at: datetime | None = None
    # Listener layout (from the environment) so the UI can build the dedicated inference URL.
    admin_port: int = 8443
    admin_tls: bool = True
    api_port: int | None = 8000
    api_tls: bool = False
    api_enabled: bool = True
    database_engine: DatabaseEngine = "sqlite"
    database_url_forced: bool = False
    updated_at: datetime | None = None


class KioskPasscodeOut(BaseModel):
    passcode: str
    set_at: datetime | None = None


class KioskLoginRequest(BaseModel):
    passcode: str = Field(min_length=1, max_length=64)


_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
RESERVED_SLUGS = {"admin", "auth", "kiosk", "ws", "v1", "docs", "openapi.json", "metrics", "healthz", "readyz", "api", "avatars"}


class GatewaySettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    # "" or null clears the alias.
    endpoint_slug: str | None = Field(default=None, max_length=64)
    # "" or null clears the override (auto-detect from the browser's location).
    public_base_url: str | None = Field(default=None, max_length=1024)
    allow_v1_on_admin_port: bool | None = None
    require_api_keys: bool | None = None
    emulate_requested_model: bool | None = None
    log_chat_content: bool | None = None
    smart_auto_routing_enabled: bool | None = None
    kiosk_enabled: bool | None = None
    kiosk_show_users: bool | None = None
    kiosk_shown_users: list[int] | None = None
    kiosk_show_keys: bool | None = None
    kiosk_hidden_keys: list[int] | None = None
    kiosk_show_models: bool | None = None
    kiosk_show_tags: bool | None = None
    kiosk_show_hardware: bool | None = None
    kiosk_auto_fit: bool | None = None
    topology_max_lanes: int | None = Field(default=None, ge=1, le=TOPOLOGY_MAX_LANES_LIMIT)

    @field_validator("public_base_url")
    @classmethod
    def _public_base_url(cls, value):
        if value is None:
            return None
        value = value.strip().rstrip("/")
        if not value:
            return ""
        if value.endswith("/v1"):
            value = value[:-3]
        if not value.startswith(("http://", "https://")):
            raise ValueError("public base URL must start with http:// or https://")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value):
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("endpoint_slug")
    @classmethod
    def _slug(cls, value):
        if value is None:
            return None
        value = value.strip().strip("/").lower()
        if not value:
            return ""
        if value.startswith("api/"):
            value = value[4:]
        if value.endswith("/v1"):
            value = value[:-3]
        if not _SLUG_RE.match(value):
            raise ValueError("alias may only contain lowercase letters, digits and dashes (e.g. homelab-ai)")
        if value in RESERVED_SLUGS:
            raise ValueError(f"'{value}' is reserved")
        return value


class MessageOut(BaseModel):
    ok: bool = True
    message: str = ""


class VersionOut(BaseModel):
    version: str  # SemVer from backend/pyproject.toml
    git_sha: str  # commit the image was built from (RMT_GIT_SHA), "dev" for a source checkout


# ---------------------------------------------------------------- backends
_MAC_CHARS = set("0123456789abcdefABCDEF")

DEFAULT_HEALTH_PATHS: dict[ProviderType, str] = {
    ProviderType.LLAMACPP: "/health",
    ProviderType.VLLM: "/health",
    ProviderType.OLLAMA: "/api/tags",
    ProviderType.STRATA: "/v1/models",
    ProviderType.OPENAI_COMPAT: "/v1/models",
    ProviderType.OPENAI: "/v1/models",
    ProviderType.ANTHROPIC: "/v1/models",
    ProviderType.GEMINI: "/v1/models",
    ProviderType.PIPER: "/health",
    ProviderType.VOICEBOX: "/health",
    ProviderType.WHISPERCPP: "/health",
    ProviderType.TEI: "/health",
    ProviderType.INFINITY: "/health",
}


MAX_MANUAL_MODELS = 200
MAX_MODEL_NAME = 255


def clean_capabilities(value: Any) -> list[str] | None:
    """Known capability names, each once, in CAPABILITIES order; None = the provider's default."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("capabilities must be a list of names")
    unknown = sorted({v for v in value if v not in CAPABILITIES})
    if unknown:
        raise ValueError(f"unknown capabilit{'y' if len(unknown) == 1 else 'ies'} {', '.join(unknown)}; known: {', '.join(CAPABILITIES)}")
    if not value:
        raise ValueError("pick at least one capability (disable the server to stop sending it requests)")
    return [c for c in CAPABILITIES if c in set(value)]


def capabilities_problem(provider: ProviderType, capabilities: list[str] | None, kept: Iterable[str] = ()) -> str | None:
    """Why a `provider` server cannot be given `capabilities` (a 422), None when it can. Within 1.x only what neither
    the capability matrix nor 1.2.0 accepted is refused (`accepted_capabilities`): anything else the matrix does not
    offer is saved with a warning (`capability_warnings`). `kept` (what the server was already sent, for an update that
    keeps its provider) always stays, so an existing server never stops working."""
    if capabilities is None:
        return None
    unsupported = [c for c in capabilities if c not in accepted_capabilities(provider.value) and c not in set(kept)]
    if unsupported:
        support = PROVIDER_MATRIX[provider.value]
        why = "; ".join(support.reason(c, provider.value) for c in unsupported)
        return f"{provider.value} servers cannot serve {', '.join(unsupported)} ({why})"
    return None


def capability_warnings(provider: ProviderType, capabilities: list[str] | None, kept: Iterable[str] = ()) -> list[str]:
    """One message per capability a save gives a `provider` server that the capability matrix does not offer (accepted
    because 1.2.0 accepted it; deprecated, refused in 2.0). What the server is already sent (`kept`) is not repeated."""
    if capabilities is None:
        return []
    support = PROVIDER_MATRIX[provider.value]
    return [
        f"{provider.value} servers do not serve {c} per the capability matrix ({support.reason(c, provider.value)}); saved "
        "because RMT 1.x accepts it, RMT 2.0 will refuse it"
        for c in capabilities
        if c not in provider_capabilities(provider) and c not in set(kept)
    ]


def clean_manual_models(value: Any) -> list[str] | None:
    """Hand-listed model / voice names: trimmed, each once, in the order given; an empty list is stored as None."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("manual_models must be a list of names")
    names: list[str] = []
    for raw in value:
        name = raw.strip()
        if not name:
            continue
        if len(name) > MAX_MODEL_NAME:
            raise ValueError(f"model names may be at most {MAX_MODEL_NAME} characters")
        if name not in names:
            names.append(name)
    if len(names) > MAX_MANUAL_MODELS:
        raise ValueError(f"at most {MAX_MANUAL_MODELS} manual models")
    return names or None


def normalize_mac(value: str) -> str:
    cleaned = value.strip().replace("-", ":").replace(".", ":")
    if ":" not in cleaned and len(cleaned) == 12:
        cleaned = ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))
    parts = cleaned.split(":")
    if len(parts) != 6 or any(len(p) != 2 or set(p) - _MAC_CHARS for p in parts):
        raise ValueError("mac_address must be 6 hex octets, e.g. AA:BB:CC:DD:EE:FF")
    return ":".join(p.upper() for p in parts)


class BackendBase(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    provider_type: ProviderType
    base_url: str = Field(min_length=1, max_length=1024)
    health_check_path: str = Field(default="/v1/models", max_length=255)
    wol_enabled: bool = False
    mac_address: str | None = None
    broadcast_ip: str = "255.255.255.255"
    wol_port: int = Field(default=9, ge=1, le=65535)
    wol_webhook_url: str | None = None
    wol_timeout_seconds: int = Field(default=60, ge=1, le=3600)
    wol_check_interval_seconds: int = Field(default=60, ge=5, le=86400)
    is_enabled: bool = True
    # Concurrency limit: at most this many requests reach the server at once; the next ones overflow to a fallback
    # or wait in the gateway queue. None (or 0, stored as None) = unlimited.
    max_concurrent_requests: int | None = Field(default=None, ge=0, le=10000)
    # What the server may be sent (chat, completions, embeddings, stt, tts, image, video). None = its provider's
    # default (chat / completions / embeddings for LLM servers).
    capabilities: list[str] | None = None
    # Model / voice names for servers without a model list (whisper.cpp) or names the list misses.
    manual_models: list[str] | None = None
    # True: `health_check_path` was set by hand and is probed for every provider (Ollama and Gemini too). Omitted, null
    # or false: the provider's own health check, as before (stored as NULL).
    health_check_path_custom: bool | None = None

    @field_validator("max_concurrent_requests")
    @classmethod
    def _unlimited(cls, value):
        return value or None

    @field_validator("health_check_path_custom")
    @classmethod
    def _custom_path(cls, value):
        return True if value else None

    @field_validator("capabilities", mode="before")
    @classmethod
    def _capabilities(cls, value):
        return clean_capabilities(value)

    @field_validator("manual_models", mode="before")
    @classmethod
    def _manual_models(cls, value):
        return clean_manual_models(value)

    @model_validator(mode="after")
    def _provider_serves_capabilities(self):
        problem = capabilities_problem(self.provider_type, self.capabilities)
        if problem:
            raise ValueError(problem)
        return self

    @field_validator("mac_address")
    @classmethod
    def _mac(cls, value):
        if value is None or value.strip() == "":
            return None
        return normalize_mac(value)

    @field_validator("base_url")
    @classmethod
    def _url(cls, value: str):
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value

    @field_validator("health_check_path")
    @classmethod
    def _path(cls, value: str):
        value = value.strip() or "/v1/models"
        if not value.startswith("/"):
            value = "/" + value
        return value


class BackendCreate(BackendBase):
    api_key: str | None = None
    wol_webhook_token: str | None = None

    @model_validator(mode="after")
    def _wol_requirements(self):
        # wol_enabled without a MAC or webhook is resolved by the endpoint (MAC auto-detection from the ARP table).
        if "health_check_path" not in self.model_fields_set:
            self.health_check_path = DEFAULT_HEALTH_PATHS[self.provider_type]
        return self


class BackendUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider_type: ProviderType | None = None
    base_url: str | None = None
    health_check_path: str | None = None
    wol_enabled: bool | None = None
    mac_address: str | None = None
    broadcast_ip: str | None = None
    wol_port: int | None = Field(default=None, ge=1, le=65535)
    wol_webhook_url: str | None = None
    wol_timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    wol_check_interval_seconds: int | None = Field(default=None, ge=5, le=86400)
    is_enabled: bool | None = None
    # Explicit null or 0 clears the limit (unlimited).
    max_concurrent_requests: int | None = Field(default=None, ge=0, le=10000)
    # Omitted -> keep; null -> the provider's default (capabilities) / none (manual_models).
    capabilities: list[str] | None = None
    manual_models: list[str] | None = None
    # Omitted -> keep; true -> the health check path was set by hand; null / false -> the provider's own check.
    health_check_path_custom: bool | None = None
    # Secrets: omitted -> keep; "" -> clear; value -> replace
    api_key: str | None = None
    wol_webhook_token: str | None = None

    @field_validator("max_concurrent_requests")
    @classmethod
    def _unlimited(cls, value):
        return value or None

    @field_validator("capabilities", mode="before")
    @classmethod
    def _capabilities(cls, value):
        return clean_capabilities(value)

    @field_validator("manual_models", mode="before")
    @classmethod
    def _manual_models(cls, value):
        return clean_manual_models(value)

    @field_validator("mac_address")
    @classmethod
    def _mac(cls, value):
        if value is None or value.strip() == "":
            return value
        return normalize_mac(value)

    @field_validator("base_url")
    @classmethod
    def _url(cls, value):
        if value is None:
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value


class BackendOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    provider_type: ProviderType
    base_url: str
    health_check_path: str
    status: BackendStatus
    last_latency_ms: float | None
    last_checked_at: datetime | None
    wol_enabled: bool
    mac_address: str | None
    broadcast_ip: str
    wol_port: int
    wol_webhook_url: str | None
    wol_timeout_seconds: int
    wol_check_interval_seconds: int
    is_enabled: bool = True
    max_concurrent_requests: int | None = None
    discovered_models: list[str] = Field(default_factory=list)
    models_synced_at: datetime | None = None
    # What the server is sent: its stored capabilities, or its provider's default when none are stored.
    capabilities: list[str] = Field(default_factory=list, validation_alias="effective_capabilities")
    manual_models: list[str] | None = None
    # Only present (true) when the health check path was set by hand; left out otherwise, as before it existed.
    health_check_path_custom: bool | None = None
    # Only present on a create / update that gave the server capabilities the capability matrix does not offer for its
    # provider (accepted within 1.x: `capability_warnings`); left out otherwise.
    capability_warnings: list[str] | None = None
    has_api_key: bool = False
    has_webhook_token: bool = False
    created_at: datetime
    updated_at: datetime
    avatar_path: str | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def avatar_url(self) -> str | None:
        return avatars.avatar_url(self.avatar_path)

    @model_serializer(mode="wrap")
    def _without_default_health_check(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            for optional in ("health_check_path_custom", "capability_warnings"):
                if not data.get(optional):
                    data.pop(optional, None)
        return data

    @classmethod
    def from_model(cls, backend) -> "BackendOut":
        out = cls.model_validate(backend)
        out.has_api_key = bool(backend.encrypted_api_key)
        out.has_webhook_token = bool(backend.encrypted_wol_webhook_token)
        out.discovered_models = list(backend.discovered_models or [])
        return out


class ConnectionTestResult(BaseModel):
    backend_id: int
    status: BackendStatus
    latency_ms: float | None
    detail: str | None = None
    discovered_models: list[str] = Field(default_factory=list)


class BackendTestConfig(BaseModel):
    """Test reachability of a server before it is saved (inline "Test Connection" in the backend modal)."""

    provider: ProviderType = Field(validation_alias=AliasChoices("provider", "provider_type"))
    base_url: str = Field(min_length=1, max_length=1024)
    health_check_path: str | None = None
    # The path was set by hand: probe it for every provider (as a saved server with health_check_path_custom).
    health_check_path_custom: bool | None = None
    api_key: str | None = None
    # When editing an existing server with a stored key, leave api_key blank and pass its id to reuse the key.
    backend_id: int | None = None

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("base_url")
    @classmethod
    def _url(cls, value: str):
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value


class BackendTestConfigResult(BaseModel):
    ok: bool
    status: BackendStatus
    latency_ms: float | None = None
    detail: str
    discovered_models: list[str] = Field(default_factory=list)
    # The server answered its health check but listing its models failed (why); null when the list came back, or when
    # the server was not reachable at all (`ok` is false then).
    discovery_error: str | None = None


class WakeResult(BaseModel):
    backend_id: int
    methods: list[str]
    ok: bool
    detail: str | None = None


class DiscoveredModel(BaseModel):
    id: str
    owned_by: str | None = None
    raw: dict[str, Any] | None = None


class DiscoverResult(BaseModel):
    backend_id: int
    models: list[DiscoveredModel]
    # Model names this server had not reported before (nothing is created: they are reachable at /v1 right away).
    new_models: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- per-target advanced settings
# What a rule adds to the requests sent to one target (services/target_settings.py). "override" always replaces what
# the client sent, "default" only fills in what it left out.
SettingMode = Literal["default", "override"]
ThinkingLevel = Literal["off", "low", "medium", "high"]
ParamName = Literal[
    "temperature", "top_p", "top_k", "min_p", "max_tokens", "presence_penalty", "frequency_penalty",
    "repetition_penalty", "seed", "stop",
]


class ParamSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ParamName
    value: Any
    mode: SettingMode = "override"

    @model_validator(mode="after")
    def _typed(self):
        self.value = target_settings.param_value(self.name, self.value)
        return self


class ThinkingSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: ThinkingLevel
    mode: SettingMode = "override"


class CustomHeaderIn(BaseModel):
    """A custom header. `value` is the new value, or MASK to keep the value stored for this header name: on the target
    named by `ref` (where the API said it is stored, e.g. after "Copy to all members"), else on this same target."""

    model_config = ConfigDict(extra="forbid")
    name: str
    value: str
    ref: str | None = Field(default=None, pattern=target_settings.REF_PATTERN)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str):
        value = value.strip()
        problem = target_settings.header_name_problem(value)
        if problem:
            raise ValueError(f"header name {problem}")
        return value

    @field_validator("value")
    @classmethod
    def _value(cls, value: str):
        if value == MASK:
            return value
        problem = target_settings.header_value_problem(value)
        if problem:
            raise ValueError(f"header value {problem}")  # never quotes the value
        return value


class TargetSettingsIn(BaseModel):
    """Advanced Settings of one target, versioned (`v`). Header values are encrypted at rest and never returned."""

    model_config = ConfigDict(extra="forbid")
    v: Literal[1] = 1
    params: list[ParamSetting] = Field(default_factory=list, max_length=len(target_settings.PARAM_NAMES))
    thinking: ThinkingSetting | None = None
    # Merged into the final upstream body after translation (RFC 7386: null removes a key). Stored in plain text.
    extra_body: dict[str, Any] | None = None
    headers: list[CustomHeaderIn] = Field(default_factory=list, max_length=target_settings.MAX_HEADERS)

    @model_validator(mode="after")
    def _consistent(self):
        names = [p.name for p in self.params]
        if len(set(names)) != len(names):
            raise ValueError("each parameter may be listed once")
        seen: set[str] = set()
        for header in self.headers:
            if header.name.lower() in seen:
                raise ValueError(f"custom header '{header.name}' is listed twice")
            seen.add(header.name.lower())
        if self.extra_body is not None:
            problem = target_settings.extra_body_problem(self.extra_body)
            if problem:
                raise ValueError(problem)
        return self


class ParamSettingOut(BaseModel):
    name: str
    value: Any = None
    mode: str = "override"


class ThinkingSettingOut(BaseModel):
    level: str
    mode: str = "override"


class CustomHeaderOut(BaseModel):
    name: str
    value: str = MASK  # never the stored value
    ref: str | None = None  # where it is stored: send it back with the mask to keep that value


class TargetSettingsOut(BaseModel):
    v: int = 1
    params: list[ParamSettingOut] = Field(default_factory=list)
    thinking: ThinkingSettingOut | None = None
    extra_body: dict[str, Any] | None = None
    headers: list[CustomHeaderOut] = Field(default_factory=list)


def _settings_out(value: Any) -> Any:
    """Stored settings (encrypted header values) as returned by the API: masked, whatever path reads them."""
    if value is None or isinstance(value, TargetSettingsOut):
        return value
    return target_settings.masked(value)


def _set_header_refs(settings: TargetSettingsOut | None, ref: str) -> None:
    for header in settings.headers if settings is not None else []:
        header.ref = ref


# ---------------------------------------------------------------- routes
RaceStrategy = Literal["complete", "token", "ping"]


class RaceTargetIn(BaseModel):
    backend_id: int
    upstream_model_name: str = Field(min_length=1, max_length=255)
    priority_weight: int = Field(default=1, ge=1, le=1000)
    wake_if_sleeping: bool = False
    # This member's Advanced Settings. Left out on an update: the member keeps what it has; null clears them.
    params: TargetSettingsIn | None = None


class RaceTargetOut(RaceTargetIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    backend_name: str | None = None
    params: TargetSettingsOut | None = None

    @field_validator("params", mode="before")
    @classmethod
    def _masked(cls, value):
        return _settings_out(value)


APPLIES_TO_DOC = (
    "The request types (capabilities) this rule handles, e.g. [\"tts\"]. Several rules may share a public_model_name, "
    "one per request type: their applies_to must not overlap, and at most one of them may leave it out. Left out (null): "
    "every request type no other rule of the name handles (a single rule: every request, as before). A request follows "
    "the rule of its name that names its type, else the one without applies_to, else the \"*\" rule / Smart Auto-Routing."
)


class RouteBase(BaseModel):
    public_model_name: str = Field(min_length=1, max_length=255)
    routing_mode: RoutingMode = RoutingMode.PRIMARY_FALLBACK
    primary_backend_id: int | None = None
    primary_upstream_model: str | None = Field(default=None, max_length=255)
    fallback_backend_id: int | None = None
    fallback_upstream_model: str | None = Field(default=None, max_length=255)
    offline_policy: OfflinePolicy = OfflinePolicy.FAIL_IMMEDIATELY
    fallback_wake_primary: bool = False
    fallback_wake_if_sleeping: bool = False
    is_enabled: bool = True
    workspace: str = Field(default=DEFAULT_WORKSPACE, max_length=64)
    race_targets: list[RaceTargetIn] = Field(default_factory=list)
    # RACE_FASTEST win condition: complete answer (default), first token or first ping (HTTP 2xx).
    race_strategy: RaceStrategy = "complete"
    # Timeout switch: the primary must respond (first chunk) within this many seconds, else the fallback answers.
    timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    # Legacy (model-list Load Balancer, dropped): accepted for old clients, always stored empty.
    balanced_models: list[str] = Field(default_factory=list, max_length=256)
    # Advanced Settings of the primary and the fallback target. Left out on an update: what is stored stays (older
    # clients never wipe them); null clears them.
    primary_params: TargetSettingsIn | None = None
    fallback_params: TargetSettingsIn | None = None
    # "Handles": the capabilities (request types) this rule routes, e.g. ["tts"]. Several rules may share a name when
    # these do not overlap; null = every request type no other rule of the name handles. Left out on an update: what is
    # stored stays.
    applies_to: list[str] | None = Field(default=None, description=APPLIES_TO_DOC)

    @field_validator("applies_to", mode="before")
    @classmethod
    def _applies_to(cls, value):
        if value is None:
            return None
        if value == []:
            raise ValueError("applies_to needs at least one capability (or null for every endpoint)")
        names = clean_capabilities(value)
        # every capability ticked is the same as "every endpoint": stored as null, the way rules always were
        return None if names is None or set(names) == set(CAPABILITIES) else names

    @field_validator("workspace", mode="before")
    @classmethod
    def _workspace(cls, value):
        return (str(value).strip() if value is not None else "") or DEFAULT_WORKSPACE

    @field_validator("public_model_name")
    @classmethod
    def _strip(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("public_model_name is required")
        return value

    @model_validator(mode="after")
    def _mode_requirements(self):
        self.balanced_models = []
        if self.routing_mode == RoutingMode.BALANCER and not self.race_targets:
            # Load Balancer block: the servers wired to its BACKENDS port (stored as race targets) share the load
            raise ValueError("a load balancer needs at least one backend")
        if self.routing_mode == RoutingMode.PRIMARY_FALLBACK:
            # Passthrough default: the upstream model is the public name unless specified.
            if self.primary_backend_id is not None and not (self.primary_upstream_model or "").strip():
                self.primary_upstream_model = self.public_model_name
            if self.primary_backend_id is None and (self.primary_upstream_model or "").strip():
                raise ValueError("primary_upstream_model requires a primary_backend_id")
            if self.race_targets:
                raise ValueError("race_targets are only valid for RACE_FASTEST, LOAD_BALANCE and BALANCER routes")
        else:
            ids = [t.backend_id for t in self.race_targets]
            if len(set(ids)) != len(ids):
                raise ValueError("race_targets must reference distinct backends")
            if self.routing_mode in (RoutingMode.LOAD_BALANCE, RoutingMode.BALANCER) and self.offline_policy == OfflinePolicy.WAKE_ON_DEMAND:
                # members wake individually (wake_if_sleeping); the rule-level policy is about the primary
                self.offline_policy = OfflinePolicy.FAIL_IMMEDIATELY
            self.primary_backend_id = None
            self.primary_upstream_model = None
            self.primary_params = None  # no primary step, no primary settings
        if self.fallback_backend_id is not None and not (self.fallback_upstream_model or "").strip():
            self.fallback_upstream_model = self.public_model_name
        if self.fallback_backend_id is None and (self.fallback_upstream_model or "").strip():
            raise ValueError("fallback_upstream_model requires a fallback_backend_id")
        if self.offline_policy == OfflinePolicy.FALLBACK_MODEL and self.fallback_backend_id is None:
            raise ValueError("FALLBACK_MODEL requires a fallback backend and model")
        if self.offline_policy != OfflinePolicy.FALLBACK_MODEL:
            self.fallback_wake_primary = False
        if self.fallback_backend_id is None:
            self.fallback_wake_if_sleeping = False
            self.fallback_params = None
        return self


class RouteCreate(RouteBase):
    pass


class RouteUpdate(RouteBase):
    pass


class RouteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    public_model_name: str
    routing_mode: RoutingMode
    primary_backend_id: int | None
    primary_upstream_model: str | None
    fallback_backend_id: int | None
    fallback_upstream_model: str | None
    offline_policy: OfflinePolicy
    fallback_wake_primary: bool
    fallback_wake_if_sleeping: bool
    is_enabled: bool
    workspace: str = DEFAULT_WORKSPACE
    race_targets: list[RaceTargetOut]
    race_strategy: RaceStrategy = "complete"
    timeout_seconds: float | None = None
    balanced_models: list[str] = Field(default_factory=list)
    primary_backend_name: str | None = None
    fallback_backend_name: str | None = None
    # Advanced Settings, header values masked (`ref` says where each is stored).
    primary_params: TargetSettingsOut | None = None
    fallback_params: TargetSettingsOut | None = None
    # "Handles" (capabilities). Only present when the rule has one: a rule for every request type is returned exactly as
    # before the field existed.
    applies_to: list[str] | None = Field(default=None, description=APPLIES_TO_DOC)
    created_at: datetime
    updated_at: datetime

    @field_validator("primary_params", "fallback_params", mode="before")
    @classmethod
    def _masked(cls, value):
        return _settings_out(value)

    @model_serializer(mode="wrap")
    def _without_unset_scope(self, handler):
        data = handler(self)
        if isinstance(data, dict) and data.get("applies_to") is None:
            data.pop("applies_to", None)
        return data

    @classmethod
    def from_model(cls, route) -> "RouteOut":
        out = cls.model_validate(route)
        out.primary_backend_name = route.primary_backend.name if route.primary_backend else None
        out.fallback_backend_name = route.fallback_backend.name if route.fallback_backend else None
        _set_header_refs(out.primary_params, f"{route.id}:primary")
        _set_header_refs(out.fallback_params, f"{route.id}:fallback")
        for target_out, target in zip(out.race_targets, route.race_targets):
            target_out.backend_name = target.backend.name if target.backend else None
            _set_header_refs(target_out.params, f"{route.id}:b{target.backend_id}")
        return out


class RouteGroupRule(RouteBase):
    """One rule (one card of the visual builder) of a group save: `id` of the rule it updates, none for a new rule."""

    id: int | None = None


class RouteGroupSave(BaseModel):
    """Every rule of one model name, saved in one transaction (PUT /api/admin/routes/group): `rules` are created (no
    id) or updated (id), `delete` are removed. The name's rules are checked as they end up (request types do not
    overlap, at most one without applies_to) before anything is committed: all of it is saved, or nothing."""

    public_model_name: str = Field(min_length=1, max_length=255)
    rules: list[RouteGroupRule] = Field(default_factory=list, max_length=32)
    delete: list[int] = Field(default_factory=list, max_length=64)

    @field_validator("public_model_name")
    @classmethod
    def _strip(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("public_model_name is required")
        return value

    @model_validator(mode="after")
    def _one_name(self):
        if not self.rules and not self.delete:
            raise ValueError("nothing to save: give rules to create or update, or ids to delete")
        if any(rule.public_model_name != self.public_model_name for rule in self.rules):
            raise ValueError("every rule of a group save has the group's public_model_name")
        ids = [rule.id for rule in self.rules if rule.id is not None]
        if len(set(ids)) != len(ids) or len(set(self.delete)) != len(self.delete) or set(ids) & set(self.delete):
            raise ValueError("each rule id may appear once, either in rules or in delete")
        return self


class RouteGroupOut(BaseModel):
    public_model_name: str
    # The saved rules, in the order of the request's `rules` (new ones with their new ids).
    rules: list[RouteOut]
    deleted: list[int]


TestMode = Literal["chat", "classify", "tts", "image"]


class RouteTestRequest(BaseModel):
    """Visual builder "Test Request" block: one real request through the routing engine. `mode` picks the endpoint
    (chat, classification, text to speech or image generation; speech to text uploads a file to its own route) and
    `prompt` is its text: the message, the text to classify or speak, or what to draw."""

    model: str = Field(min_length=1, max_length=255)
    mode: TestMode = "chat"
    prompt: str = Field(default="Reply with a short greeting.", min_length=1, max_length=4000)
    # tts: the voice to ask for (servers that pick the voice by model ignore it).
    voice: str | None = Field(default=None, max_length=128)
    # image: ask for base64 (response_format b64_json); off for servers that refuse the field (they answer base64 anyway).
    b64: bool = True
    # No cap by default: reasoning models spend their first tokens thinking, so a small limit ends the test
    # before any answer text is written.
    max_tokens: int | None = Field(default=None, ge=1, le=32768)
    # An unsaved draft from the canvas: the request follows this rule instead of the saved ones (nothing is stored).
    route: RouteCreate | None = None

    @field_validator("model", "prompt")
    @classmethod
    def _strip(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


# ---------------------------------------------------------------- api keys
class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    is_active: bool = True
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    allowed_backends: list[str] = Field(default_factory=lambda: ["*"])
    max_uses: int | None = _QUOTA
    rate_limit_rpm: int | None = _QUOTA
    rate_limit_rpd: int | None = _QUOTA
    token_limit_day: int | None = _QUOTA
    token_limit_month: int | None = _QUOTA
    expires_at: datetime | None = None
    # Admins may create keys on behalf of a user; defaults to the caller.
    user_id: int | None = None

    @field_validator("allowed_backends", "allowed_models", mode="before")
    @classmethod
    def _acl(cls, value):
        return _clean_acl(value)


class ApiKeyUpdate(BaseModel):
    """Partial update: fields left out are untouched; limits set to null are cleared."""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    is_active: bool | None = None
    allowed_models: list[str] | None = None
    allowed_backends: list[str] | None = None
    max_uses: int | None = _QUOTA
    rate_limit_rpm: int | None = _QUOTA
    rate_limit_rpd: int | None = _QUOTA
    token_limit_day: int | None = _QUOTA
    token_limit_month: int | None = _QUOTA
    expires_at: datetime | None = None
    reset_uses: bool = False
    # Backwards compatible alias for clearing the per-minute limit.
    clear_rate_limit: bool = False

    @field_validator("allowed_backends", "allowed_models", mode="before")
    @classmethod
    def _acl(cls, value):
        return None if value is None else _clean_acl(value)


class ClientIp(BaseModel):
    ip: str
    last_seen: datetime | None = None


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    key_prefix: str
    display_key: str = ""
    user_id: int | None = None
    username: str | None = None
    is_active: bool
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    allowed_backends: list[str] = Field(default_factory=lambda: ["*"])
    full_access: bool = True
    max_uses: int | None = None
    uses_count: int = 0
    rate_limit_rpm: int | None = None
    rate_limit_rpd: int | None = None
    token_limit_day: int | None = None
    token_limit_month: int | None = None
    expires_at: datetime | None = None
    expired: bool = False
    tokens_last_day: int = 0
    tokens_last_month: int = 0
    # All-time spend through this key: prompt (input) + completion (output) = total.
    prompt_tokens_total: int = 0
    completion_tokens_total: int = 0
    tokens_total: int = 0
    requests_total: int = 0
    last_ip: str | None = None
    recent_ips: list[ClientIp] = Field(default_factory=list)
    # Limits an admin set on this key for its owner (see ApiKey.admin_limits): the owner may tighten, never loosen them.
    admin_limits: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    last_used_at: datetime | None

    @field_validator("recent_ips", mode="before")
    @classmethod
    def _ips(cls, value):
        return [v for v in (value or []) if isinstance(v, dict) and v.get("ip")]

    @field_validator("allowed_backends", "allowed_models", mode="before")
    @classmethod
    def _acl(cls, value):
        return _clean_acl(value)


class ApiKeyCreated(ApiKeyOut):
    raw_key: str


# ---------------------------------------------------------------- logs / stats
class RequestLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    timestamp: datetime
    public_model_name: str
    # Same as public_model_name (what the client asked for) next to the model that actually answered.
    requested_model: str = ""
    upstream_model: str | None = None
    routing_mode: str
    routed_backend_id: int | None
    routed_backend_name: str | None
    fallback_used: bool
    race_candidates_count: int
    wol_triggered: bool
    status_code: int
    ttft_ms: float | None
    total_duration_ms: float | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int = 0
    tokens_estimated: bool = False
    api_key_id: int | None = None
    api_key_name: str | None = None
    user_id: int | None = None
    username: str | None = None
    request_id: str | None = None
    client_ip: str | None = None
    endpoint: str
    streamed: bool
    # The emulation the request came through ("ollama", "wyoming"); None = /v1 or the live test.
    source: str | None = None
    # A streamed-speech session's per-sentence calls (counts, timings, sizes, formats; never text); None otherwise.
    detail: dict[str, Any] | None = None
    # Present only when chat logging was enabled at the time of the request.
    has_content: bool = False
    request_content: str | None = None
    response_content: str | None = None

    @classmethod
    def from_model(cls, log, include_content: bool = True) -> "RequestLogOut":
        out = cls.model_validate(log)
        out.requested_model = log.public_model_name
        out.api_key_name = log.api_key.name if getattr(log, "api_key", None) else None
        out.username = log.user.username if getattr(log, "user", None) else None
        out.has_content = bool(log.request_content or log.response_content)
        if not include_content:
            out.request_content = None
            out.response_content = None
        return out


class RequestLogPage(BaseModel):
    items: list[RequestLogOut]
    total: int
    limit: int
    offset: int


class StatsOut(BaseModel):
    active_connections: int
    requests_last_minute: int
    requests_last_5m: int
    avg_ttft_ms: float | None
    backends_online: int
    backends_total: int
    race_wins: int
    fallbacks: int
    wol_triggers: int
    error_count_last_5m: int
    # All-time counters (scoped to the caller for standard users)
    requests_total: int = 0
    tokens_total: int = 0
    prompt_tokens_total: int = 0
    completion_tokens_total: int = 0
    requests_by_backend: dict[int, int] = Field(default_factory=dict)
    requests_by_api_key: dict[int, int] = Field(default_factory=dict)
    requests_by_user: dict[int, int] = Field(default_factory=dict)
    # Requests without an API key and without an owning user: a bucket of its own, never merged into a named user.
    requests_anonymous: int = 0
    # Per-key / per-user spend: {id: {"prompt": n, "completion": n, "total": n}}
    tokens_by_api_key: dict[int, dict[str, int]] = Field(default_factory=dict)
    tokens_by_user: dict[int, dict[str, int]] = Field(default_factory=dict)


# ---------------------------------------------------------------- emulated providers
class EmulationUpdate(BaseModel):
    """A save of one emulation's card. Fields left out are kept; `options` is merged over the stored options."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    bind_host: str | None = Field(default=None, max_length=64)
    port: int | None = None
    allow_cidrs: list[str] | None = Field(default=None, max_length=200)
    auth_mode: str | None = Field(default=None, max_length=16)
    # "user" / "key" with the matching id; null clears the acting identity.
    acting_kind: Literal["user", "key"] | None = None
    acting_user_id: int | None = None
    acting_api_key_id: int | None = None
    options: dict[str, Any] | None = None


class EmulationStatusOut(BaseModel):
    kind: str
    replica: str
    state: str
    address: str | None = None
    port: int | None = None
    error: str | None = None
    since: float | None = None
    active_connections: int = 0
    last_rejected: dict[str, Any] | None = None


class EmulationOut(BaseModel):
    kind: str
    label: str
    enabled: bool
    bind_host: str
    port: int
    default_port: int
    allow_cidrs: list[str]
    auth_mode: str
    auth_modes: list[str]
    acting_kind: str | None = None
    acting_user_id: int | None = None
    acting_api_key_id: int | None = None
    # Who that is, for the card ("homeassistant", "HA key"), and whether no ACL or quota applies (an admin account).
    acting_name: str | None = None
    acting_unrestricted: bool = False
    # An acting identity was chosen and later deleted: every request is refused until an admin picks another.
    identity_missing: bool = False
    options: dict[str, Any]
    # This replica's listener first, then every other replica heard from recently.
    status: list[EmulationStatusOut]
    updated_at: datetime | None = None


class EmulationVisibleOut(BaseModel):
    """What a client of an emulation gets when it runs as one user or API key (the card's preview)."""

    identity: str
    # Why every request of that identity would be refused (a paused key, a disabled account), or null.
    refused: str | None = None
    # Capability -> names as the client is told them: Ollama {"chat"}, Wyoming {"stt", "tts"}.
    models: dict[str, list[str]]


class EmulationList(BaseModel):
    emulations: list[EmulationOut]
    replica: str
