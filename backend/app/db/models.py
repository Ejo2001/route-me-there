"""SQLAlchemy 2.0 async ORM models."""
from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates

from app.db.provider_matrix import CAPABILITIES, PROVIDER_MATRIX, TEXT as DEFAULT_CAPABILITIES, scope_key


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class ProviderType(str, enum.Enum):
    LLAMACPP = "llamacpp"
    VLLM = "vllm"
    OLLAMA = "ollama"
    STRATA = "strata"
    OPENAI_COMPAT = "openai_compat"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    # Media servers (stored like every value above: a VARCHAR(32), no database change needed).
    PIPER = "piper"  # OHF-Voice/piper1-gpl HTTP server: text to speech
    VOICEBOX = "voicebox"  # jamiepine/voicebox: text to speech and speech to text
    WHISPERCPP = "whispercpp"  # whisper.cpp server: speech to text
    # Embedding / classifier servers.
    TEI = "tei"  # Hugging Face text-embeddings-inference: embeddings, sequence classification (/predict)
    INFINITY = "infinity"  # michaelfeil/infinity v3: embeddings, classification (/v1/classify)


class BackendStatus(str, enum.Enum):
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    WAKING = "WAKING"
    DEGRADED = "DEGRADED"


class RoutingMode(str, enum.Enum):
    PRIMARY_FALLBACK = "PRIMARY_FALLBACK"
    RACE_FASTEST = "RACE_FASTEST"
    # Group / intelligent load balancer: one member (stored as race targets) answers, picked by current load and
    # recent responsiveness; the next one is tried if it fails.
    LOAD_BALANCE = "LOAD_BALANCE"
    # Load Balancer block: an action block between the Incoming Model Request and the servers wired to its
    # BACKENDS port (stored as race targets); the least loaded, most responsive one answers.
    BALANCER = "BALANCER"


class OfflinePolicy(str, enum.Enum):
    """What happens when the model's primary server is offline / unavailable."""

    FAIL_IMMEDIATELY = "FAIL_IMMEDIATELY"  # return an error, do not wake, do not fall back
    WAKE_ON_DEMAND = "WAKE_ON_DEMAND"  # send WoL, hold the request until online (or timeout -> error)
    FALLBACK_MODEL = "FALLBACK_MODEL"  # answer from the fallback model/server (optionally waking primary)


# What a backend server may be sent. A server stores the ones it serves in `BackendServer.capabilities`; NULL means
# what its provider implicitly serves (`provider_matrix`: chat / completions / embeddings for every LLM provider RMT had
# before the media endpoints, so an upgraded server is sent what it always was). Which ones a provider may be given at
# all, and which a new server starts with, is the capability matrix in `app/db/provider_matrix.py`.
assert {p.value for p in ProviderType} == set(PROVIDER_MATRIX), "every provider type needs a row in the capability matrix"
# What each provider may be given (new saves are checked against it) and what NULL means for it.
PROVIDER_CAPABILITIES: dict[ProviderType, tuple[str, ...]] = {p: PROVIDER_MATRIX[p.value].allowed for p in ProviderType}
PROVIDER_DEFAULT_CAPABILITIES: dict[ProviderType, tuple[str, ...]] = {p: PROVIDER_MATRIX[p.value].implicit for p in ProviderType}


def provider_capabilities(provider: ProviderType) -> tuple[str, ...]:
    """What a `provider` server may be given (the matrix's `allowed`)."""
    return PROVIDER_CAPABILITIES[provider]


def default_capabilities(provider: ProviderType) -> tuple[str, ...]:
    """What a `provider` server with NULL capabilities is sent (the matrix's `implicit`; unchanged since 1.2.0)."""
    return PROVIDER_DEFAULT_CAPABILITIES[provider]


def new_backend_capabilities(provider: ProviderType) -> tuple[str, ...]:
    """What the backend form ticks for a new `provider` server (the matrix's `default`)."""
    return PROVIDER_MATRIX[provider.value].default


def _enum(enum_cls, name: str):
    return Enum(enum_cls, name=name, native_enum=False, length=32, values_callable=lambda e: [m.value for m in e])


class UserRole(str, enum.Enum):
    ADMIN = "admin"
    USER = "user"


ALL = ["*"]  # resource ACL wildcard: every backend / every model
MAX_RECENT_IPS = 20  # unique client addresses remembered per API key
DEFAULT_WORKSPACE = "Default"  # flow rules live in a named workspace (visual builder tab)


def acl_allows(acl: list[str] | None, value: str | int) -> bool:
    """True when `acl` (JSON list of ids/names or ["*"]) grants `value`. An empty list grants nothing."""
    if not acl:
        return False
    if "*" in acl:
        return True
    return str(value) in {str(v) for v in acl}


def identity_ref(kind: str, row: User | ApiKey) -> str:
    """A user or key that a reused id cannot fake: its kind, id and the moment its row was created (as UTC, to the
    microsecond the database keeps). SQLite gives a deleted row's id to the next row; this reference never carries
    over. Computed from rows read back from the database, so every reader agrees (the emulation's acting identity,
    session cookies)."""
    created = row.created_at
    if created.tzinfo is not None:
        created = created.astimezone(timezone.utc).replace(tzinfo=None)
    return f"{kind}:{row.id}:{created.isoformat(timespec='microseconds')}"


class User(Base):
    """Admin or standard user. Standard users manage their own API keys and see only their own traffic;
    feature ACLs, resource ACLs and quotas are set by an admin."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    role: Mapped[UserRole] = mapped_column(_enum(UserRole, "user_role"), default=UserRole.ADMIN, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Feature ACLs
    can_create_keys: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_manage_routes: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_manage_backends: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Resource ACLs: backend ids / model names, or ["*"]
    allowed_backends: Mapped[list] = mapped_column(JSON, default=lambda: list(ALL), nullable=False)
    allowed_models: Mapped[list] = mapped_column(JSON, default=lambda: list(ALL), nullable=False)
    # Rate quotas (requests); NULL = unlimited
    rate_limit_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_limit_rph: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_limit_rpd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Token quotas (prompt + completion); NULL = unlimited
    token_limit_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_limit_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_limit_week: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_limit_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Profile picture: a server-generated file name inside {data_dir}/avatars (services/avatars.py), never a URL.
    avatar_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Session JWTs carry it (`sep`): moving it on ends every session issued before (migration 0014).
    session_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN

    def end_sessions(self) -> None:
        """Sign the account out everywhere: logout, password change or reset, deactivation. A copied cookie dies too."""
        self.session_epoch = (self.session_epoch or 0) + 1

    def backend_allowed(self, backend_id: int) -> bool:
        return self.is_admin or acl_allows(self.allowed_backends, backend_id)

    def model_allowed(self, model: str) -> bool:
        return self.is_admin or acl_allows(self.allowed_models, model)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # Owner. NULL for keys created before multi-user support (treated as admin-owned).
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Access scope: model names / backend ids, or ["*"] (full access within the owner's own ACL)
    allowed_models: Mapped[list] = mapped_column(JSON, default=lambda: list(ALL), nullable=False)
    allowed_backends: Mapped[list] = mapped_column(JSON, default=lambda: list(ALL), nullable=False)
    # Limits & lifecycle (NULL = unlimited / never)
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uses_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rate_limit_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_limit_rpd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_limit_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_limit_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Client addresses that used this key: the latest one plus a short list of
    # {"ip": ..., "last_seen": ISO timestamp} entries (most recent first, unique per ip).
    last_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recent_ips: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # What an admin set on a key owned by someone else ({field: value}, expires_at as ISO text; migration 0015). It binds
    # the owner: their edits stay within it (lower limits, earlier expiry, fewer models / servers) and an admin's
    # pause holds until an admin lifts it.
    admin_limits: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    user: Mapped[User | None] = relationship("User", lazy="selectin")

    def remember_ip(self, ip: str | None, now: datetime) -> None:
        """Move `ip` to the front of `recent_ips` (unique, capped at MAX_RECENT_IPS) and set `last_ip`."""
        if not ip:
            return
        entries = [e for e in (self.recent_ips or []) if isinstance(e, dict) and e.get("ip") != ip]
        self.recent_ips = [{"ip": ip, "last_seen": now.isoformat()}, *entries][:MAX_RECENT_IPS]
        self.last_ip = ip

    @property
    def full_access(self) -> bool:
        return "*" in (self.allowed_models or []) and "*" in (self.allowed_backends or [])

    def backend_allowed(self, backend_id: int) -> bool:
        return acl_allows(self.allowed_backends, backend_id)

    def model_allowed(self, model: str) -> bool:
        return acl_allows(self.allowed_models, model)


class BackendServer(Base):
    __tablename__ = "backend_servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    provider_type: Mapped[ProviderType] = mapped_column(_enum(ProviderType, "provider_type"), nullable=False)
    base_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    encrypted_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    health_check_path: Mapped[str] = mapped_column(String(255), default="/v1/models", nullable=False)

    status: Mapped[BackendStatus] = mapped_column(
        _enum(BackendStatus, "backend_status"), default=BackendStatus.OFFLINE, nullable=False
    )
    last_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    waking_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    wol_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mac_address: Mapped[str | None] = mapped_column(String(32), nullable=True)
    broadcast_ip: Mapped[str] = mapped_column(String(64), default="255.255.255.255", nullable=False)
    wol_port: Mapped[int] = mapped_column(Integer, default=9, nullable=False)
    wol_webhook_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    encrypted_wol_webhook_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    wol_timeout_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    # Sleep-safe health checks: WoL backends are probed with a bare TCP connect at most this often.
    wol_check_interval_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)

    # Disabled servers are skipped by smart auto-routing and never receive requests.
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Concurrency limit: with this many requests in flight on the server it counts as busy, and rules with a
    # fallback (or a group / auto-routing pool) send the next request elsewhere; with nowhere else to go the request
    # waits at the gateway until a slot frees, so the server never gets more than this at once. NULL = unlimited.
    max_concurrent_requests: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Model ids this server reported on /v1/models (or /api/tags). Synced when the server is added, tested,
    # discovered manually or comes online. This is what makes a model reachable at /v1 without any ModelRoute.
    discovered_models: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    models_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Server picture shown on the topology and in the builder: a file name inside {data_dir}/avatars, like User's.
    avatar_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # What this server may be sent (CAPABILITIES, migration 0017). NULL = its provider's default, chat / completions /
    # embeddings for every server that existed before, so the engine never sends them media requests.
    capabilities: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Model / voice names the admin lists by hand, for servers without a model list (whisper.cpp) or to add names
    # the list misses. Routed and listed on /v1/models like discovered ones. NULL = none.
    manual_models: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # The health check path was set by hand (the unlocked field of the backend form, migration 0020): it is probed for
    # every provider, Ollama and Gemini too. NULL = as before 0020: Ollama and Gemini are checked at their fixed URL,
    # every other provider at `health_check_path`. Only True is ever stored.
    health_check_path_custom: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    @property
    def model_names(self) -> list[str]:
        """Every model this server serves: the discovered ones, then the hand-listed ones it did not report."""
        discovered = list(self.discovered_models or [])
        return discovered + [m for m in self.manual_models or [] if m not in discovered]

    def hosts_model(self, model: str) -> bool:
        return model in (self.discovered_models or []) or model in (self.manual_models or [])

    @property
    def effective_capabilities(self) -> tuple[str, ...]:
        if self.capabilities is None:
            return default_capabilities(self.provider_type)
        stored = set(self.capabilities)
        return tuple(c for c in CAPABILITIES if c in stored)

    def supports(self, capability: str) -> bool:
        return capability in self.effective_capabilities


RACE_STRATEGIES = ("complete", "token", "ping")


class ModelRoute(Base):
    """A routing rule: the requests for one public model name (and, with `applies_to`, of some request types only).

    Several rules may share a name as long as their `applies_to` scopes do not overlap; at most one of them leaves it
    NULL ("every request type no other rule of the name handles"). Unique per (name, scope_key) in the database
    (migration 0021); overlaps between different scopes are refused by the API, which serialises rule writes."""

    __tablename__ = "model_routes"
    __table_args__ = (Index("uq_model_routes_name_scope", "public_model_name", "scope_key", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_model_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    routing_mode: Mapped[RoutingMode] = mapped_column(
        _enum(RoutingMode, "routing_mode"), default=RoutingMode.PRIMARY_FALLBACK, nullable=False
    )
    primary_backend_id: Mapped[int | None] = mapped_column(
        ForeignKey("backend_servers.id", ondelete="SET NULL"), nullable=True
    )
    primary_upstream_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fallback_backend_id: Mapped[int | None] = mapped_column(
        ForeignKey("backend_servers.id", ondelete="SET NULL"), nullable=True
    )
    fallback_upstream_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    offline_policy: Mapped[OfflinePolicy] = mapped_column(
        _enum(OfflinePolicy, "offline_policy"), default=OfflinePolicy.FAIL_IMMEDIATELY, nullable=False
    )
    # With FALLBACK_MODEL: also fire WoL for the primary in the background while the fallback answers.
    fallback_wake_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Fallback step "Wake via WoL & wait": if the fallback server itself is sleeping, wake it and hold the request.
    fallback_wake_if_sleeping: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # RACE_FASTEST win condition: "complete" (first full answer), "token" (first generated text) or "ping"
    # (first HTTP 2xx). See RACE_STRATEGIES.
    race_strategy: Mapped[str] = mapped_column(String(16), default="complete", nullable=False)
    # Primary step "Timeout switch": no response (first chunk) within this many seconds -> cancel and fail over.
    timeout_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Legacy (the model-list Load Balancer was dropped): always empty, kept so old databases need no rewrite.
    balanced_models: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Visual builder workspace / group tab this rule belongs to (purely organisational; routing ignores it).
    workspace: Mapped[str] = mapped_column(String(64), default=DEFAULT_WORKSPACE, nullable=False)
    # Advanced Settings of the primary / fallback target (services/target_settings.py, migration 0016): generation
    # parameters, thinking level, extra body and encrypted custom headers. NULL = the request passes as the client sent it.
    primary_params: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    fallback_params: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # "Applies to" (migration 0019): the capabilities (endpoint kinds) this rule routes, e.g. ["tts"]. A request of any
    # other kind does not match it and goes on to the "*" rule / smart auto-routing. NULL = every endpoint (as before).
    applies_to: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # `applies_to` as one canonical string ("" = NULL), kept in step by `_sync_scope_key` (migration 0021): the
    # database refuses two rules of one name with the same scope, the "All other request types" one included.
    scope_key: Mapped[str] = mapped_column(String(160), default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    primary_backend: Mapped[BackendServer | None] = relationship(
        "BackendServer", foreign_keys=[primary_backend_id], lazy="selectin"
    )
    fallback_backend: Mapped[BackendServer | None] = relationship(
        "BackendServer", foreign_keys=[fallback_backend_id], lazy="selectin"
    )
    def applies_to_capability(self, capability: str) -> bool:
        return self.applies_to is None or capability in self.applies_to

    @validates("applies_to")
    def _sync_scope_key(self, _key: str, value: list[str] | None) -> list[str] | None:
        self.scope_key = scope_key(value)
        return value

    race_targets: Mapped[list["ModelRouteRaceTarget"]] = relationship(
        "ModelRouteRaceTarget",
        back_populates="route",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="ModelRouteRaceTarget.id",
    )


class ModelRouteRaceTarget(Base):
    __tablename__ = "model_route_race_targets"
    __table_args__ = (UniqueConstraint("route_id", "backend_id", name="uq_race_target_route_backend"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    route_id: Mapped[int] = mapped_column(ForeignKey("model_routes.id", ondelete="CASCADE"), nullable=False, index=True)
    backend_id: Mapped[int] = mapped_column(
        ForeignKey("backend_servers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    upstream_model_name: Mapped[str] = mapped_column(String(255), nullable=False)
    priority_weight: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # Race step "Wake via WoL & wait": when no candidate is online, wake this one and hold the request for it.
    wake_if_sleeping: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Advanced Settings of this member (race, group or load balancer), like ModelRoute.primary_params. NULL = none.
    params: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    route: Mapped[ModelRoute] = relationship("ModelRoute", back_populates="race_targets")
    backend: Mapped[BackendServer] = relationship("BackendServer", lazy="selectin")


class GatewaySettings(Base):
    """Single-row table (id == 1): the friendly name and optional URL alias of this RMT endpoint."""

    __tablename__ = "gateway_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    name: Mapped[str] = mapped_column(String(128), default="RMT Gateway", nullable=False)
    # Optional alias: `/api/<endpoint_slug>/v1/*` is served exactly like `/v1/*`.
    endpoint_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Public base URL clients should use (e.g. http://192.168.1.10:8000). NULL = auto-detect in the browser.
    public_base_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Serve /v1 on the admin port too (otherwise /v1 is only reachable on the dedicated inference port).
    # OFF by default: only the inference port is advertised (the admin port still serves /v1 when no
    # dedicated inference listener is running).
    allow_v1_on_admin_port: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # OFF (default) = friction-free homelab mode: /v1 accepts requests without an Authorization header.
    require_api_keys: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # ON (default): responses carry the model name the client asked for, even when a rule remapped it to a
    # different upstream model (strict OpenAI clients reject a mismatch). OFF: the upstream's name passes through.
    emulate_requested_model: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Privacy: store prompts/completions in request_logs. OFF by default (metadata only).
    log_chat_content: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The default "Smart Auto-Routing" rule: models without a rule go to the fastest online server hosting them.
    # OFF = strict mode, only models with an explicit rule (or a "*" rule) are routed.
    smart_auto_routing_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Kiosk display (/kioskTopology): OFF by default; unlocked with a 10-digit passcode (only its hash is stored)
    # into a read-only session that sees the topology with the privacy filters below applied server side.
    kiosk_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    kiosk_show_users: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Ticked = shown on the kiosk; a user not listed here is hidden (replaces the old kiosk_hidden_users).
    kiosk_shown_users: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # user ids
    kiosk_show_keys: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    kiosk_hidden_keys: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # api key ids
    kiosk_show_models: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # "Show Cable Labels on Kiosk": off = bare wires on the tight lanes (cleanest under heavy traffic).
    kiosk_show_tags: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # "Show Hardware Metrics on Kiosk": the gateway host's CPU / memory on the kiosk (off: never sent to a kiosk).
    kiosk_show_hardware: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The wall display zooms itself to keep every node framed (on a node-count change and every 10 s).
    kiosk_auto_fit: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Curved lanes drawn per hop on the admin topology and the kiosk; the outermost tag says "+N more" beyond it.
    topology_max_lanes: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    kiosk_passcode_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kiosk_passcode_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class RequestLog(Base):
    __tablename__ = "request_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    # The model name the client requested; `upstream_model` is the model that actually answered on the server.
    public_model_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    upstream_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    routing_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    routed_backend_id: Mapped[int | None] = mapped_column(
        ForeignKey("backend_servers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    routed_backend_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fallback_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    race_candidates_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    wol_triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    ttft_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # True when token counts were estimated from the stream rather than reported by the upstream.
    tokens_estimated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    endpoint: Mapped[str] = mapped_column(String(64), default="chat", nullable=False)
    streamed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Only populated when the admin enables "Log chat prompts & responses" (off by default).
    request_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The emulation the request came through ("ollama", "wyoming"; migration 0022). NULL = /v1 or the live test.
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # A streamed-speech session's per-sentence upstream calls (counts, timings, sizes, formats; never text). NULL for
    # every other request.
    detail: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    api_key: Mapped[ApiKey | None] = relationship("ApiKey", lazy="selectin")
    user: Mapped[User | None] = relationship("User", lazy="selectin")


class MediaJob(Base):
    """An asynchronous media job started through RMT (a video render, migration 0018). Clients only ever see
    `public_id`, RMT's own id: every later read of the job goes to the server that started it (`backend_id`,
    `upstream_id`), with the current custom headers of the rule target that started it (`route_id`, `target_slot`),
    and only for the key that started it (or an admin). Expired rows are purged periodically."""

    __tablename__ = "media_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(String(64), default="videos", nullable=False)
    backend_id: Mapped[int] = mapped_column(ForeignKey("backend_servers.id", ondelete="CASCADE"), nullable=False, index=True)
    upstream_id: Mapped[str] = mapped_column(String(255), nullable=False)
    requested_model: Mapped[str] = mapped_column(String(255), nullable=False)
    upstream_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Who may read it: the key that started it (a deleted key's jobs are admin-only), or anonymous callers for a job
    # started without a key.
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    anonymous: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The rule target that started the job: its slot ("primary", "fallback", "b<backend id>", like header refs) on
    # `route_id`. Every read sends that target's custom headers as they are then, never a stored copy; none once the
    # rule is deleted (SET NULL) or the slot sends to another server. NULL for auto-routed jobs.
    route_id: Mapped[int | None] = mapped_column(ForeignKey("model_routes.id", ondelete="SET NULL"), nullable=True)
    target_slot: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class EmulationSettings(Base):
    """One emulated provider (migration 0022): RMT listening on a port of its own as an Ollama server or a Wyoming
    speech service, turning every request into a normal routed one. No row = the kind's defaults, which are off
    (`services/emulation/config.py` validates and reads these rows)."""

    __tablename__ = "emulation_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    bind_host: Mapped[str] = mapped_column(String(64), default="0.0.0.0", nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    # Normalised CIDRs; matched against the TCP peer before anything is read.
    allow_cidrs: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # "none" (the allow-list admits, requests run as the acting identity) or "api_key" (an RMT key is required).
    auth_mode: Mapped[str] = mapped_column(String(16), default="none", nullable=False)
    # Who unauthenticated requests run as: "user" or "key" with the matching id. A kind set while its id is NULL means
    # the identity was deleted (SET NULL), and every request is refused until the admin picks another.
    acting_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    acting_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    acting_api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True)
    # The acting identity as it was chosen (`identity_ref`: kind, id and when its row was created). SQLite gives
    # a deleted row's id to the next row, which never has this reference: the emulation fails closed instead.
    acting_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Raised by one in SQL on every save, so no two saves look alike (MySQL keeps `updated_at` to the second): what
    # every replica's poll compares.
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # The kind's own settings, versioned ({"v": 1, ...}); NULL = its defaults.
    options: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
