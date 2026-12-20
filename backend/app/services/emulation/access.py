"""Who an emulated request runs as, checked exactly like /v1 does it.

* `api_key` mode: the client sends an RMT key (`Authorization: Bearer rmt-sk-...`), which goes through
  `v1_proxy.check_key`: enabled, expiry, owner, max uses, rate limits, token quotas, the use counted.
* `none` mode (the allow-list admitted the peer): a key the client still sends is checked the same way, as on /v1;
  otherwise the request runs as the emulation's acting identity, reloaded every time, so pausing, expiring or
  deleting it takes effect at once (fail closed). An acting key goes through `check_key` (found by id, not by its
  secret); an acting user through the account checks of the live test (`enforce_user_quotas`). The row found must
  carry the reference stored when the identity was chosen (`identity_ref`): SQLite gives a deleted row's id to the
  next one, and that newcomer must never inherit the role.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.api.v1_proxy import ApiKeyRejected, ClientIdentity, check_key, enforce_token_quotas, enforce_user_quotas, key_for_token
from app.db.models import ApiKey, User
from app.services.emulation.config import AUTH_API_KEY, EmulationConfig
from app.services.router_engine import CATCH_ALL

log = logging.getLogger("rmt.emulation")

# What a client without a key is told when the emulation's acting identity is refused: why, never whose account (/v1's
# texts name the user, "... exceeded for user 'x'", which only the key's holder sees there). The admin's card keeps the
# original; the log gets the identity's reference and the code (`log_ref`).
ANONYMOUS_REFUSALS = {
    "rate_limit_exceeded": "Rate limit exceeded; try again later.",
    "token_quota_exceeded": "Token quota exhausted; try again later.",
    "usage_limit_exceeded": "This service has reached its usage limit.",
    "invalid_api_key": "The API key this service acts as is paused or revoked.",
    "api_key_expired": "The API key this service acts as has expired.",
    "account_disabled": "The account this service acts as is disabled.",
}


class EmulationRefused(Exception):
    """A request an emulation turns away: a status, a message safe to show the client, a code and Retry-After.
    `detail` is the reason for admins (the emulation card): the message, or the original text when the client's is
    anonymised. Neither ever holds a key, but either may name the account, so neither is logged: a log line names the
    refused identity by `ref` (`log_ref`, when it is known) and the code."""

    def __init__(self, status: int, message: str, code: str, retry_after: int | None = None, detail: str | None = None, ref: str | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.retry_after = retry_after
        self.detail = detail or message
        self.ref = ref


def refused(exc: ApiKeyRejected, ref: str | None, acting: bool = False) -> EmulationRefused:
    """/v1's rejection (an OpenAI-style error response) as an emulation's refusal of `ref` (`log_ref`, None for a key
    nobody holds). `acting`: the refused identity is the emulation's own, so the client gets a text without the
    account's name and the log gets the identity's reference and the code (never /v1's text, which names the user)."""
    code = "rejected"
    try:
        code = json.loads(bytes(exc.response.body))["error"]["code"] or code
    except (ValueError, KeyError, TypeError):
        pass
    message = exc.message
    if acting:
        log.info("emulation request refused for %s, the identity it acts as: %s", ref, code)
        message = ANONYMOUS_REFUSALS.get(code, "This service cannot serve the request right now (see the RMT log).")
    return EmulationRefused(exc.status or 401, message, code, exc.retry_after, detail=exc.message, ref=ref)


def log_ref(identity: ClientIdentity) -> str:
    """Whom an emulated request runs as, for a log line: "key #3" or "user #7". Only the id, never a key, a name or
    another field of the row: the id survives a rename and tells the reader of a log nothing about the account."""
    if identity.api_key is not None:
        return f"key #{identity.api_key.id}"
    return f"user #{identity.user.id}" if identity.user is not None else "no account"


def identity_ref(kind: str, row: ApiKey | User) -> str:
    """An acting identity that a reused id cannot fake: its kind, id and the moment its row was created (as UTC, to the
    microsecond the database keeps). Computed from rows read back from the database, so every reader agrees."""
    created = row.created_at
    if created.tzinfo is not None:
        created = created.astimezone(timezone.utc).replace(tzinfo=None)
    return f"{kind}:{row.id}:{created.isoformat(timespec='microseconds')}"


def bearer_token(header: str | None) -> str | None:
    scheme, _, token = (header or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


async def identity_for(state, config: EmulationConfig, token: str | None, client_ip: str | None, count_use: bool = True) -> ClientIdentity:
    """The caller of one emulated request. `count_use` False: a listing (/api/tags, describe), like /v1/models."""
    limiter = state.api_key_limiter
    ref = None  # the identity being checked, as a log line names it
    try:
        async with state.db.session_factory() as session:
            if token is not None:
                key = await key_for_token(session, token)
                ref = log_ref(ClientIdentity(api_key=key)) if key is not None else None
                return await check_key(session, key, limiter, client_ip, count_use)
            if config.auth_mode == AUTH_API_KEY:
                raise EmulationRefused(401, "Missing API key. Use 'Authorization: Bearer rmt-sk-...'.", "missing_api_key")
            if config.acting_kind == "key" and config.acting_api_key_id is not None:
                key = await session.get(ApiKey, config.acting_api_key_id)
                if key is None or identity_ref("key", key) != config.acting_ref:
                    raise _identity_gone(config)
                ref = log_ref(ClientIdentity(api_key=key))
                return await check_key(session, key, limiter, client_ip, count_use)
            if config.acting_kind == "user" and config.acting_user_id is not None:
                user = await session.get(User, config.acting_user_id)
                if user is None or identity_ref("user", user) != config.acting_ref:
                    raise _identity_gone(config)
                ref = log_ref(ClientIdentity(user=user))
                if not user.is_active:
                    raise EmulationRefused(403, "The account this emulation acts as is disabled.", "account_disabled", ref=ref)
                if count_use:
                    await enforce_user_quotas(limiter, session, user, datetime.now(timezone.utc))
                return ClientIdentity(user=user, client_ip=client_ip)
            raise _identity_gone(config)
    except ApiKeyRejected as exc:
        raise refused(exc, ref, acting=token is None) from None


async def visible_models(state, identity: ClientIdentity, capabilities: set[str]) -> dict[str, dict[str, Any]]:
    """The models `identity` may use for one of `capabilities`, by name: what an emulation lists to its client (Ollama's
    /api/tags, Wyoming's describe) and what the Settings card previews."""
    models = await state.router_engine.list_public_models(identity.allowed_backend_ids, capabilities)
    return {m["id"]: m for m in models if m["id"] != CATCH_ALL and identity.model_allowed(m["id"])}


async def recheck(state, identity: ClientIdentity) -> None:
    """Before each sentence of a streamed-speech session (counted once, at its start): still enabled, not expired,
    and no token quota exhausted meanwhile. Nothing is counted and no rate limit is touched."""
    limiter = state.api_key_limiter
    try:
        async with state.db.session_factory() as session:
            key = user = None
            if identity.api_key is not None:
                key = await session.get(ApiKey, identity.api_key.id)
                if key is not None and identity_ref("key", key) != identity_ref("key", identity.api_key):
                    key = None  # deleted, and its id given to another key since: not the key this session runs as
                checked = await check_key(session, key, limiter, identity.client_ip, count_use=False)
                user = checked.user
            elif identity.user is not None:
                user = await session.get(User, identity.user.id)
                if user is None or identity_ref("user", user) != identity_ref("user", identity.user):
                    raise EmulationRefused(403, "The account this emulation acts as was deleted.", "no_acting_identity")
                if not user.is_active:
                    raise EmulationRefused(403, "The account this emulation acts as is disabled.", "account_disabled")
            await enforce_token_quotas(limiter, session, key, user)
    except ApiKeyRejected as exc:
        raise refused(exc, log_ref(identity), acting=True) from None  # only Wyoming sessions are rechecked, and they run as the acting identity


def _identity_gone(config: EmulationConfig) -> EmulationRefused:
    what = {"user": "user", "key": "API key"}.get(config.acting_kind or "", "user or API key")
    return EmulationRefused(403, f"This emulation has no {what} to act as (it was deleted): an admin must choose one in Settings.", "no_acting_identity")
