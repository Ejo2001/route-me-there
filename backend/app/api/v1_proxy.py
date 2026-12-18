"""OpenAI-compatible gateway: /v1/chat/completions, /v1/completions, /v1/embeddings, /v1/classify, /v1/models.

Every request is authorised by `_authorize`, which finds the key of the Authorization header and hands it to
`check_key`: API key validity, expiry, max uses, per-key and per-user rate limits (429), per-key and per-user token
quotas (429); once the requested model is known, the model / backend ACLs of both the key and its owner (403). When
the admin turns "Require API keys" off, requests without an Authorization header are served anonymously (homelab
mode). The emulations (services/emulation) run their keys and acting identities through the same `check_key`.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Hashable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.security import hash_api_key
from app.db.models import ApiKey, RequestLog, User, acl_allows
from app.services.router_engine import CATCH_ALL, ProxyRequest, RoutedResponse, RoutingError

router = APIRouter(prefix="/v1", tags=["openai-gateway"])

# Answered (to nobody) when the client hung up before its response started: nginx's "client closed request".
CLIENT_CLOSED_REQUEST = 499


def openai_error(status_code: int, message: str, code: str, error_type: str = "invalid_request_error") -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": message, "type": error_type, "code": code, "param": None}},
    )


class ApiKeyRateLimiter:
    """Sliding-window limiter for requests per minute, keyed by an arbitrary hashable ("key:<id>", "user:<id>")."""

    def __init__(self, window_seconds: float = 60.0):
        self.window = window_seconds
        self._hits: dict[Hashable, deque[float]] = defaultdict(deque)

    def allow(self, key: Hashable, limit: int | None) -> tuple[bool, int]:
        if not limit:
            return True, 0
        now = time.monotonic()
        bucket = self._hits[key]
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = int(self.window - (now - bucket[0])) + 1
            return False, max(retry_after, 1)
        bucket.append(now)
        return True, 0

    def forget(self, key: Hashable) -> None:
        self._hits.pop(key, None)


class ApiKeyRejected(Exception):
    def __init__(self, response: JSONResponse, status: int = 0, message: str = "", retry_after: int | None = None):
        self.response = response
        self.status = status
        self.message = message
        self.retry_after = retry_after


@dataclass
class ClientIdentity:
    """Who is calling /v1: an API key (and its owner) or nobody (anonymous homelab mode)."""

    api_key: ApiKey | None = None
    user: User | None = None
    client_ip: str | None = None

    @property
    def api_key_id(self) -> int | None:
        return self.api_key.id if self.api_key else None

    @property
    def api_key_name(self) -> str | None:
        return self.api_key.name if self.api_key else None

    @property
    def user_id(self) -> int | None:
        return self.user.id if self.user else None

    @property
    def username(self) -> str | None:
        return self.user.username if self.user else None

    def model_allowed(self, model: str) -> bool:
        if self.api_key is not None and not self.api_key.model_allowed(model):
            return False
        if self.user is not None and not self.user.model_allowed(model):
            return False
        return True

    @property
    def allowed_backend_ids(self) -> set[int] | None:
        """Backend ids this caller may use, or None for every backend."""
        acls: list[list] = []
        if self.api_key is not None and not acl_allows(self.api_key.allowed_backends, "*"):
            acls.append(self.api_key.allowed_backends or [])
        if self.user is not None and not self.user.is_admin and not acl_allows(self.user.allowed_backends, "*"):
            acls.append(self.user.allowed_backends or [])
        if not acls:
            return None
        sets = []
        for acl in acls:
            ids = set()
            for value in acl:
                try:
                    ids.add(int(value))
                except (TypeError, ValueError):
                    continue
            sets.append(ids)
        return set.intersection(*sets) if sets else None


def client_ip_of(request: Request) -> str | None:
    """Caller address: the socket peer, or the X-Forwarded-For client when that peer is a trusted proxy (reverse
    proxy / ingress in FORWARDED_ALLOW_IPS; resolved by ProxyHeadersMiddleware)."""
    return request.client.host[:64] if request.client and request.client.host else None


def _rejected(status: int, message: str, code: str, error_type: str, retry_after: int | None = None) -> ApiKeyRejected:
    response = openai_error(status, message, code, error_type)
    if retry_after is not None:
        response.headers["Retry-After"] = str(retry_after)
    return ApiKeyRejected(response, status, message, retry_after)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def _count_since(session: AsyncSession, column, value: int, since: datetime) -> int:
    return int((await session.execute(select(func.count(RequestLog.id)).where(column == value, RequestLog.timestamp >= since))).scalar_one())


async def _tokens_since(session: AsyncSession, column, value: int, since: datetime) -> int:
    return int((await session.execute(select(func.coalesce(func.sum(RequestLog.total_tokens), 0)).where(column == value, RequestLog.timestamp >= since))).scalar_one())


async def _enforce_quotas(limiter: ApiKeyRateLimiter, session: AsyncSession, key: ApiKey, user: User | None, now: datetime) -> None:
    allowed, retry_after = limiter.allow(f"key:{key.id}", key.rate_limit_rpm)
    if not allowed:
        raise _rejected(429, f"Rate limit of {key.rate_limit_rpm} requests/min exceeded for this API key.", "rate_limit_exceeded", "rate_limit_error", retry_after)
    if key.rate_limit_rpd and await _count_since(session, RequestLog.api_key_id, key.id, now - timedelta(days=1)) >= key.rate_limit_rpd:
        raise _rejected(429, f"Daily limit of {key.rate_limit_rpd} requests exceeded for this API key.", "rate_limit_exceeded", "rate_limit_error", 3600)
    await _key_token_quotas(session, key, now)
    await enforce_user_quotas(limiter, session, user, now)


async def _key_token_quotas(session: AsyncSession, key: ApiKey, now: datetime) -> None:
    if key.token_limit_day and await _tokens_since(session, RequestLog.api_key_id, key.id, now - timedelta(days=1)) >= key.token_limit_day:
        raise _rejected(429, f"Daily token quota of {key.token_limit_day} tokens exhausted for this API key.", "token_quota_exceeded", "rate_limit_error", 3600)
    if key.token_limit_month and await _tokens_since(session, RequestLog.api_key_id, key.id, now - timedelta(days=30)) >= key.token_limit_month:
        raise _rejected(429, f"Monthly token quota of {key.token_limit_month} tokens exhausted for this API key.", "token_quota_exceeded", "rate_limit_error", 86400)


async def enforce_token_quotas(limiter: ApiKeyRateLimiter, session: AsyncSession, key: ApiKey | None, user: User | None) -> None:
    """Only the token quotas of a key and of its owner: no rate limit is touched and no request is counted (a
    streamed-speech session checks them again before every sentence of a reply it already counted once)."""
    now = datetime.now(timezone.utc)
    if key is not None:
        await _key_token_quotas(session, key, now)
    await enforce_user_quotas(limiter, session, user, now, tokens_only=True)


async def enforce_user_quotas(limiter: ApiKeyRateLimiter, session: AsyncSession, user: User | None, now: datetime, tokens_only: bool = False) -> None:
    """A standard account's own rate limits and token quotas (admins have none), counted over every request logged
    for it: /v1 with any of its keys and the live test (POST /api/admin/routes/test*), which checks them the same way.
    `tokens_only`: the token quotas alone (nothing is counted). Raises ApiKeyRejected (429)."""
    if user is None or user.is_admin:
        return
    if not tokens_only:
        allowed, retry_after = limiter.allow(f"user:{user.id}", user.rate_limit_rpm)
        if not allowed:
            raise _rejected(429, f"Rate limit of {user.rate_limit_rpm} requests/min exceeded for user '{user.username}'.", "rate_limit_exceeded", "rate_limit_error", retry_after)
    windows = (
        ("rate_limit_rph", timedelta(hours=1), "hourly", "requests", False, 300),
        ("rate_limit_rpd", timedelta(days=1), "daily", "requests", False, 3600),
        ("token_limit_hour", timedelta(hours=1), "hourly", "tokens", True, 300),
        ("token_limit_day", timedelta(days=1), "daily", "tokens", True, 3600),
        ("token_limit_week", timedelta(weeks=1), "weekly", "tokens", True, 86400),
        ("token_limit_month", timedelta(days=30), "monthly", "tokens", True, 86400),
    )
    for field, span, label, unit, is_tokens, retry in windows:
        limit = getattr(user, field)
        if not limit or (tokens_only and not is_tokens):
            continue
        used = await (_tokens_since if is_tokens else _count_since)(session, RequestLog.user_id, user.id, now - span)
        if used >= limit:
            code = "token_quota_exceeded" if is_tokens else "rate_limit_exceeded"
            raise _rejected(429, f"{label.capitalize()} quota of {limit} {unit} exhausted for user '{user.username}'.", code, "rate_limit_error", retry)


async def _authorize(request: Request, session: AsyncSession, count_use: bool) -> ClientIdentity:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    gateway = request.app.state.gateway
    client_ip = client_ip_of(request)
    if scheme.lower() != "bearer" or not token:
        if not header and not gateway.require_api_keys:
            return ClientIdentity(client_ip=client_ip)
        raise _rejected(401, "Missing API key. Use 'Authorization: Bearer rmt-sk-...'.", "missing_api_key", "authentication_error")
    key = await key_for_token(session, token)
    return await check_key(session, key, request.app.state.api_key_limiter, client_ip, count_use)


async def key_for_token(session: AsyncSession, token: str) -> ApiKey | None:
    """The stored key a client's secret belongs to (only its hash is stored), or None."""
    return (await session.execute(select(ApiKey).where(ApiKey.key_hash == hash_api_key(token)))).scalar_one_or_none()


async def check_key(
    session: AsyncSession, key: ApiKey | None, limiter: ApiKeyRateLimiter, client_ip: str | None, count_use: bool
) -> ClientIdentity:
    """Everything a use of an API key must pass, wherever the key came from (a client's Authorization header, or an
    emulation acting as the key): enabled, not expired, owner not disabled and, with `count_use`, max uses, rate
    limits and token quotas of the key and its owner, after which the use is counted. Raises ApiKeyRejected."""
    if key is None or not key.is_active:
        raise _rejected(401, "Invalid or revoked API key.", "invalid_api_key", "authentication_error")
    now = datetime.now(timezone.utc)
    expires = _aware(key.expires_at)
    if expires is not None and expires <= now:
        raise _rejected(401, "This API key has expired.", "api_key_expired", "authentication_error")
    user = key.user
    if user is not None and not user.is_active:
        raise _rejected(401, "The account owning this API key is disabled.", "account_disabled", "authentication_error")
    if count_use:
        if key.max_uses is not None and key.uses_count >= key.max_uses:
            raise _rejected(429, f"This API key has reached its maximum of {key.max_uses} uses.", "usage_limit_exceeded", "rate_limit_error")
        await _enforce_quotas(limiter, session, key, user, now)
        key.uses_count = (key.uses_count or 0) + 1
        key.last_used_at = now
        key.remember_ip(client_ip, now)
        await session.commit()
    else:
        last = _aware(key.last_used_at)
        if last is None or now - last > timedelta(seconds=30) or (client_ip and key.last_ip != client_ip):
            key.last_used_at = now
            key.remember_ip(client_ip, now)
            await session.commit()
    return ClientIdentity(api_key=key, user=user, client_ip=client_ip)


async def authenticate_api_key(request: Request, session: AsyncSession = Depends(get_db)) -> ClientIdentity:
    """Inference endpoints: full authorisation including quotas; counts as one use of the key."""
    return await _authorize(request, session, count_use=True)


async def identify_client(request: Request, session: AsyncSession = Depends(get_db)) -> ClientIdentity:
    """Read-only endpoints (/v1/models): authenticate without consuming quota."""
    return await _authorize(request, session, count_use=False)


async def _read_json(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except ValueError:
        raise RoutingError(400, "Request body must be valid JSON.", "invalid_json", "invalid_request_error")
    if not isinstance(payload, dict):
        raise RoutingError(400, "Request body must be a JSON object.", "invalid_json", "invalid_request_error")
    return payload


# The most texts one /v1/classify request may carry.
MAX_CLASSIFY_INPUTS = 2048


def check_classify(payload: dict[str, Any]) -> None:
    """RMT's /v1/classify takes vLLM's shape: `input` is one text or a list of texts (no token ids, no chat messages)."""
    value = payload.get("input")
    texts = [value] if isinstance(value, str) else value
    if (
        not isinstance(texts, list) or not texts or len(texts) > MAX_CLASSIFY_INPUTS
        or not all(isinstance(text, str) and text.strip() for text in texts)
    ):
        raise RoutingError(
            400, f"The 'input' field must be a text or a list of 1 to {MAX_CLASSIFY_INPUTS} texts to classify.", "invalid_request", "invalid_request_error",
        )


async def _proxy(request: Request, identity: ClientIdentity, endpoint: str, check: Callable[[dict[str, Any]], None] | None = None):
    payload = await _read_json(request)
    model = payload.get("model")
    if isinstance(model, str) and model.strip() and not identity.model_allowed(model.strip()):
        return openai_error(403, f"The model '{model.strip()}' is not permitted for this API key. Contact admin to request access.", "model_not_permitted", "permission_error")
    if check is not None:
        check(payload)
    stream = bool(payload.get("stream")) and endpoint not in ("embeddings", "classify")
    proxy_request = ProxyRequest(
        endpoint=endpoint,
        payload=payload,
        stream=stream,
        api_key_id=identity.api_key_id,
        request_id=uuid.uuid4().hex,
        api_key_name=identity.api_key_name,
        user_id=identity.user_id,
        username=identity.username,
        allowed_backend_ids=identity.allowed_backend_ids,
        client_ip=identity.client_ip,
    )
    routed = await _route_while_connected(request, proxy_request)
    if routed is None:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    headers = dict(routed.headers)
    headers["X-RMT-Request-Id"] = proxy_request.request_id
    if routed.body_iter is not None:
        headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})
        return TrackedStreamingResponse(routed.body_iter, status_code=routed.status_code, media_type=routed.media_type, headers=headers)
    return JSONResponse(content=routed.json_body, status_code=routed.status_code, headers=headers)


async def _until_disconnected(request: Request) -> None:
    """Returns once the client has hung up. The body was already read, so only `http.disconnect` can arrive."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def _route_while_connected(request: Request, proxy_request: ProxyRequest, engine=None) -> RoutedResponse | None:
    """Route the request, but give up the moment the client hangs up: a request waiting at the gateway for a free
    slot (or for a wake-up, or a slow first token) must never reach the server once nobody is left to read the
    answer. None = the client is gone (the engine closed the request as 499). `engine`: the router engine when the
    request is not RMT's own app's (an emulation's listener)."""
    routing = asyncio.ensure_future((engine or request.app.state.router_engine).handle(proxy_request))
    watcher = asyncio.ensure_future(_until_disconnected(request))
    try:
        await asyncio.wait({routing, watcher}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Always stopped before the response starts, so Starlette's own disconnect listener is never raced.
        watcher.cancel()
        if not routing.done():
            routing.cancel()  # the client left (or this handler itself was cancelled)
        await asyncio.gather(routing, watcher, return_exceptions=True)
    if routing.cancelled():
        return None
    return routing.result()


class TrackedStreamingResponse(StreamingResponse):
    """Closes the routed body once the response is over, also when the client left before it was read (see
    `router_engine.TrackedBody`), so the request is always completed and its upstream connection released."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            close = getattr(self.body_iterator, "close", None)
            if close is not None:
                await close()


@router.post("/chat/completions")
async def chat_completions(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await _proxy(request, identity, "chat")


@router.post("/completions")
async def completions(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await _proxy(request, identity, "completions")


@router.post("/embeddings")
async def embeddings(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    return await _proxy(request, identity, "embeddings")


@router.post("/classify")
async def classify(request: Request, identity: ClientIdentity = Depends(authenticate_api_key)):
    """Sequence classification (vLLM's shape): `model` and `input` (a text or a list of texts) -> `data[]` with each
    input's `index`, `label`, `probs` and `num_classes`, plus `usage` when the server reports it."""
    return await _proxy(request, identity, "classify", check_classify)


async def _visible_models(request: Request, identity: ClientIdentity) -> list[dict[str, Any]]:
    models = await request.app.state.router_engine.list_public_models(identity.allowed_backend_ids)
    return [m for m in models if m["id"] != CATCH_ALL and identity.model_allowed(m["id"])]


@router.get("/models")
async def list_models(request: Request, identity: ClientIdentity = Depends(identify_client)):
    return {"object": "list", "data": await _visible_models(request, identity)}


@router.get("/models/{model_id:path}")
async def get_model(model_id: str, request: Request, identity: ClientIdentity = Depends(identify_client)):
    for model in await _visible_models(request, identity):
        if model["id"] == model_id:
            return model
    return openai_error(404, f"The model '{model_id}' does not exist.", "model_not_found")
