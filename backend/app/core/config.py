"""Application settings loaded from environment variables."""
from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, PrivateAttr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.security import write_private_file

log = logging.getLogger("rmt.config")

DB_CONFIG_FILENAME = "db_config.json"
MIN_SECRET_KEY_LENGTH = 32
MIN_ADMIN_PASSWORD_LENGTH = 8  # the same minimum as every password set through the API
# The example values of RMT's own templates (.env.example, deploy/k8s): anyone can read them, so RMT refuses to start
# with one. Matched case-insensitively anywhere in the value ("change-me-to-a-strong-password").
PLACEHOLDER_MARKERS = ("replace-me", "replace-with", "change-me", "changeme")


def is_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    # hide_input_in_errors: a refused value (a short secret, a DATABASE_URL with its password) never reaches the log.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    # Storage
    rmt_data_dir: Path = Field(default=Path("/data"), alias="RMT_DATA_DIR")
    database_url: str | None = Field(default=None, alias="DATABASE_URL")
    redis_url: str | None = Field(default=None, alias="REDIS_URL")

    # TLS
    tls_enabled: bool = Field(default=True, alias="TLS_ENABLED")
    tls_cert_dir: Path | None = Field(default=None, alias="TLS_CERT_DIR")

    # Security
    rmt_secret_key: str | None = Field(default=None, alias="RMT_SECRET_KEY")
    rmt_admin_user: str | None = Field(default=None, alias="RMT_ADMIN_USER")
    rmt_admin_password: str | None = Field(default=None, alias="RMT_ADMIN_PASSWORD")
    jwt_expire_minutes: int = Field(default=720, alias="JWT_EXPIRE_MINUTES")
    cookie_secure: bool | None = Field(default=None, alias="COOKIE_SECURE")
    cookie_name: str = Field(default="rmt_session", alias="COOKIE_NAME")
    login_max_failures_per_minute: int = Field(default=5, alias="LOGIN_MAX_FAILURES_PER_MINUTE")
    status_summary_public: bool = Field(default=False, alias="STATUS_SUMMARY_PUBLIC")

    # Server: admin UI + management API listener (HTTPS by default)
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int | None = Field(default=None, alias="PORT")
    # Dedicated inference API listener (/v1 only). API_PORT=0 or API_ENABLED=false disables the second socket.
    api_port: int = Field(default=8000, alias="API_PORT")
    api_enabled: bool = Field(default=True, alias="API_ENABLED")
    api_tls_enabled: bool = Field(default=False, alias="API_TLS_ENABLED")
    # NoDecode: hand the raw env string to _split_origins instead of JSON-decoding it first.
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list, alias="CORS_ORIGINS")
    # Peers whose X-Forwarded-For / X-Forwarded-Proto are believed: comma-separated IPs or CIDRs, "*" = every peer.
    # Anyone else is identified by the socket address, so a client cannot pick its IP (login / kiosk rate limits).
    forwarded_allow_ips: str = Field(default="127.0.0.1,::1", alias="FORWARDED_ALLOW_IPS")
    log_level: str = Field(default="info", alias="LOG_LEVEL")
    frontend_dist: Path | None = Field(default=None, alias="FRONTEND_DIST")

    # Routing / health
    health_check_interval_seconds: float = Field(default=15.0, alias="HEALTH_CHECK_INTERVAL_SECONDS")
    health_degraded_latency_ms: float = Field(default=2000.0, alias="HEALTH_DEGRADED_LATENCY_MS")
    health_probe_timeout_seconds: float = Field(default=5.0, alias="HEALTH_PROBE_TIMEOUT_SECONDS")
    wol_poll_interval_seconds: float = Field(default=2.0, alias="WOL_POLL_INTERVAL_SECONDS")

    # Upstream proxy timeouts (seconds). Read timeout is long to allow slow prefill on local LLMs.
    upstream_connect_timeout: float = Field(default=10.0, alias="UPSTREAM_CONNECT_TIMEOUT")
    upstream_read_timeout: float = Field(default=300.0, alias="UPSTREAM_READ_TIMEOUT")
    upstream_write_timeout: float = Field(default=30.0, alias="UPSTREAM_WRITE_TIMEOUT")
    upstream_pool_timeout: float = Field(default=10.0, alias="UPSTREAM_POOL_TIMEOUT")

    # Media endpoints: the largest upload (audio file, image, video reference) accepted, in MB (413 above).
    max_upload_mb: int = Field(default=25, ge=1, le=4096, alias="MAX_UPLOAD_MB")
    # Media endpoints: the largest JSON body (speech, image generation, video job) accepted, in KB (413 above). It is
    # parsed in memory, so it has its own small cap.
    max_json_body_kb: int = Field(default=1024, ge=1, le=65536, alias="MAX_JSON_BODY_KB")

    # Database URL chosen in the first-run wizard and persisted (encrypted) to {data_dir}/db_config.json.
    # Only consulted when DATABASE_URL is not forced through the environment.
    _persisted_database_url: str | None = PrivateAttr(default=None)
    _persisted_database_meta: dict | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _blank_env_means_unset(cls, data):
        """`docker compose` substitutes `${VAR:-}` as an empty string; treat those as not provided."""
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if not (isinstance(v, str) and v.strip() == "")}
        return data

    @field_validator("rmt_secret_key")
    @classmethod
    def _strong_secret_key(cls, value: str | None):
        """It signs every session and derives the key that encrypts stored upstream API keys."""
        if value is not None and (len(value) < MIN_SECRET_KEY_LENGTH or is_placeholder(value)):
            raise ValueError(
                f"RMT_SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} random characters, not a template placeholder. "
                "Generate one with: openssl rand -base64 48 (or leave it unset on a single instance to have one generated)"
            )
        return value

    @field_validator("rmt_admin_password")
    @classmethod
    def _strong_admin_password(cls, value: str | None):
        if value is not None and (len(value) < MIN_ADMIN_PASSWORD_LENGTH or is_placeholder(value)):
            raise ValueError(
                f"RMT_ADMIN_PASSWORD must be at least {MIN_ADMIN_PASSWORD_LENGTH} characters, not a template placeholder "
                "(or leave RMT_ADMIN_USER and RMT_ADMIN_PASSWORD unset to create the admin in the setup wizard)"
            )
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value):
        if value is None or value == "":
            return []
        if isinstance(value, str):
            if value.lstrip().startswith("["):  # JSON array form, as shown in .env.example
                return json.loads(value)
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    # Derived values -----------------------------------------------------
    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_json_body_bytes(self) -> int:
        return self.max_json_body_kb * 1024

    @property
    def data_dir(self) -> Path:
        return self.rmt_data_dir

    @property
    def default_sqlite_url(self) -> str:
        return f"sqlite+aiosqlite:///{(self.data_dir / 'rmt.db').as_posix()}"

    @property
    def effective_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        if self._persisted_database_url:
            return self._persisted_database_url
        return self.default_sqlite_url

    @property
    def database_url_is_forced(self) -> bool:
        """True when DATABASE_URL comes from the environment: the wizard may not override it."""
        return bool(self.database_url)

    @property
    def db_config_file(self) -> Path:
        return self.data_dir / DB_CONFIG_FILENAME

    @property
    def persisted_database_meta(self) -> dict | None:
        return self._persisted_database_meta

    def apply_persisted_database(self, url: str | None, meta: dict | None = None) -> None:
        self._persisted_database_url = url
        self._persisted_database_meta = meta

    @property
    def effective_cert_dir(self) -> Path:
        return self.tls_cert_dir or (self.data_dir / "certs")

    @property
    def secret_key_file(self) -> Path:
        return self.data_dir / ".secret_key"

    @property
    def effective_cookie_secure(self) -> bool:
        return self.tls_enabled if self.cookie_secure is None else self.cookie_secure

    @property
    def effective_port(self) -> int:
        if self.port is not None:
            return self.port
        return 8443 if self.tls_enabled else 8080

    @property
    def effective_api_port(self) -> int | None:
        """Port of the dedicated inference listener, or None when it is disabled."""
        if not self.api_enabled or self.api_port <= 0:
            return None
        if self.api_port == self.effective_port:
            return None  # a single listener already serves /v1 on the admin port
        return self.api_port

    @property
    def effective_frontend_dist(self) -> Path | None:
        if self.frontend_dist is not None:
            return self.frontend_dist
        candidates = [
            Path("/app/static"),
            Path(__file__).resolve().parents[3] / "frontend" / "dist",
        ]
        for candidate in candidates:
            if (candidate / "index.html").is_file():
                return candidate
        return None

    @property
    def is_sqlite(self) -> bool:
        return self.effective_database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Used by tests after mutating environment variables."""
    get_settings.cache_clear()


def ensure_data_dir(settings: Settings) -> Path:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings.data_dir


def load_persisted_db_config(settings: Settings, decrypt) -> str | None:
    """Load {data_dir}/db_config.json written by the setup wizard (see app.api.auth.setup).

    The connection URL (which carries the password) is stored Fernet-encrypted with the application secret;
    engine/host/port/database/username are stored in clear so the UI can display them. Returns the URL that
    is now active, or None when the file is absent, unreadable or overridden by DATABASE_URL.
    """
    path = settings.db_config_file
    if settings.database_url_is_forced:
        if path.is_file():
            log.info("DATABASE_URL is set in the environment; ignoring %s", path)
        return None
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        token = raw["database_url_encrypted"]
        url = decrypt(token)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.error("could not load %s (%s); falling back to the default SQLite database", path, exc)
        return None
    meta = {k: raw.get(k) for k in ("engine", "host", "port", "database", "username")}
    settings.apply_persisted_database(url, meta)
    log.info("using %s database from %s", meta.get("engine") or "configured", path)
    return url


def save_persisted_db_config(settings: Settings, url: str, encrypt, meta: dict | None = None) -> Path:
    """Write db_config.json with mode 0600; the URL is encrypted, metadata is in clear."""
    ensure_data_dir(settings)
    path = settings.db_config_file
    payload = {"version": 1, "database_url_encrypted": encrypt(url), **(meta or {})}
    tmp = path.with_suffix(".json.tmp")
    write_private_file(tmp, json.dumps(payload, indent=2).encode("utf-8"))
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover
        pass
    settings.apply_persisted_database(url, meta)
    return path


__all__ = [
    "Settings",
    "get_settings",
    "reset_settings_cache",
    "ensure_data_dir",
    "load_persisted_db_config",
    "save_persisted_db_config",
    "DB_CONFIG_FILENAME",
    "os",
]
