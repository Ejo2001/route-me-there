"""Model routing engine.

Resolution order for a requested model name (see SPEC "ranked core routing engine"):

1. An explicit, enabled Flow Rule (`ModelRoute`) for that name wins: PRIMARY_FALLBACK (direct + cross-model
   fallback, offline policies, optional timeout switch), RACE_FASTEST (concurrent race; the win condition is the
   rule's `race_strategy`: first complete answer, first token or first ping; losers are cancelled), LOAD_BALANCE
   (group: the least loaded, most responsive member answers, the others are failover) or BALANCER (Load Balancer
   block: the same ranking over the servers wired to its BACKENDS port, stored as race targets).
   A user rule named "*" (catch-all) only applies when the exact name has no enabled rule.
2. Otherwise, and always last, *smart auto-routing* (the default rule, `GatewaySettings.smart_auto_routing_enabled`): every enabled
   `BackendServer` whose `discovered_models` contains the name is a candidate. Online candidates are tried
   lowest-latency first with automatic failover; if none is online but a Wake-on-LAN candidate is sleeping, RMT
   wakes it, holds the request until it is up and then answers. With the default rule deleted, step 2 is skipped.
3. Nothing hosts the model -> 404 model_not_found (strict mode: 404 model_not_routed).

"Wake via WoL & wait" is available on every step: the primary (offline_policy WAKE_ON_DEMAND), the fallback
(`fallback_wake_if_sleeping`) and each race / group target (`wake_if_sleeping`).

Busy servers: `BackendLoad` counts the requests in flight per server. A server at its `max_concurrent_requests` is
busy: a rule with a fallback sends the request to the fallback instead of queuing it on the primary, races leave
it out while another candidate is free, and groups / auto-routing try it last. When the busy server is the only
choice left, the request waits at the gateway (`BackendLoad.acquire_slot`, first come first served, REQUEST_QUEUED)
and is sent to the server only once one of its slots is free: the limit is never exceeded upstream.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, NamedTuple

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.security import SecretBox
from app.db.models import (
    RACE_STRATEGIES,
    BackendServer,
    BackendStatus,
    ModelRoute,
    ModelRouteRaceTarget,
    RequestLog,
    OfflinePolicy,
    RoutingMode,
)
from app.db.provider_matrix import CAPABILITIES
from app.services.backend_load import BackendLoad
from app.services.endpoints import TOKEN_ENDPOINTS, capability_of, is_media, path_of, uses_adapter
from app.services.event_bus import InMemoryEventBus, make_event
from app.services.in_flight import InFlightRequests
from app.services.gateway_state import GatewayRuntime
from app.services.health_worker import HealthWorker
from app.services.media_transport import start_media_upstream
from app.services.metrics import Metrics
from app.services.multipart import UploadError
from app.services.proxy_stream import SSE_DONE, UpstreamError, UpstreamOverrides, UpstreamStart, read_until, start_upstream
from app.services.target_settings import FALLBACK_SLOT, PRIMARY_SLOT, UNSUPPORTED_PARAMS, member_slot, resolve as resolve_settings
from app.services.translators import delta_chars, estimate_prompt_tokens, estimate_tokens, extract_delta_text, extract_response_text, request_content_summary, stream_usage
from app.services.wol_service import WolService

log = logging.getLogger("rmt.router")

AVAILABLE = (BackendStatus.ONLINE, BackendStatus.DEGRADED)
# A rule whose public model name is "*" catches every request that has no rule of its own.
CATCH_ALL = "*"
# A stored "down" status older than this is re-probed (sleep-safe) before a request gives up on that server.
RECHECK_AFTER_SECONDS = 5.0
# Upper bound for stored prompt / completion text when chat logging is enabled.
MAX_CONTENT_CHARS = 200_000
# The endpoints whose text "Log chat prompts & responses" may store (classification: its input and the labels).
CONTENT_ENDPOINTS = ("chat", "completions", "classify")
# A client that left before its answer was read ("client closed request").
CLIENT_GONE = 499
# A requested model name must fit the request log: on PostgreSQL / MySQL a longer one makes the log row fail, and a
# request without a log row counts against no rpd or token quota.
MAX_MODEL_NAME_LENGTH = RequestLog.__table__.c.public_model_name.type.length


class RoutingError(Exception):
    """Terminal routing failure, rendered as an OpenAI-style error payload."""

    def __init__(self, status_code: int, message: str, code: str = "routing_error", error_type: str = "server_error"):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        self.error_type = error_type

    def to_payload(self) -> dict[str, Any]:
        return {"error": {"message": self.message, "type": self.error_type, "code": self.code, "param": None}}


@dataclass(frozen=True)
class Affinity:
    """The rule target that served an earlier call of the same session (rule id, slot `primary` / `fallback` /
    `b<backend id>`, server): tried first for the next call, so a reply keeps one voice. Auto-routed: no rule, no slot."""

    route_id: int | None
    slot: str | None
    backend_id: int


@dataclass
class RequestSession:
    """Several routed calls logged as one request (a streamed-speech session of the Wyoming emulation, which quotas
    count once): each call's request log row is collected here instead of written, everything else about the call
    (events, metrics, slots) stays as it is, and the session's owner writes one row with `RouterEngine.write_log`."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def add(self, row: dict[str, Any], affinity: str | None) -> None:
        self.calls.append({**row, "affinity": affinity})


@dataclass
class ProxyRequest:
    endpoint: str  # an `endpoints.ENDPOINTS` name: chat | completions | embeddings | audio.speech | ...
    # The JSON body, or for a multipart upload its text fields (`model`, `language`, ...).
    payload: dict[str, Any]
    stream: bool
    api_key_id: int | None = None
    request_id: str = ""
    api_key_name: str | None = None
    user_id: int | None = None
    username: str | None = None
    # Backend ids this caller may use (key ACL ∩ owner ACL); None = every backend.
    allowed_backend_ids: set[int] | None = None
    client_ip: str | None = None
    # Visual builder test of an unsaved draft: follow this (detached) rule instead of looking one up.
    route_override: ModelRoute | None = None
    # A media upload (multipart/form-data), spooled by the handler and re-sent from the spool on every attempt.
    upload: Any = None
    # False: never store this request's content, whatever "Log chat prompts & responses" says (the live test's
    # media and classification modes).
    store_content: bool = True
    # The emulation the request came through ("ollama", "wyoming"): on its events and its log row. None = /v1.
    source: str | None = None
    # The client's own thinking choice (off / low / medium / high) where it is not a body field (Ollama's `think`):
    # mapped per provider like a target's Advanced Settings thinking, which wins only in override mode.
    thinking: str | None = None
    # Body fields an emulation set that are left out for providers that reject them (`UNSUPPORTED_PARAMS`).
    soft_params: frozenset[str] = frozenset()
    # Try this target first (a streamed-speech session's later sentences); the normal order follows if it fails.
    affinity: Affinity | None = None
    # Log this call into a session instead of writing its own row.
    session: RequestSession | None = None

    @property
    def tags(self) -> dict[str, Any]:
        """Identity fields attached to every event so the topology can attribute live traffic."""
        return {
            "request_id": self.request_id,
            "api_key_id": self.api_key_id,
            "api_key": self.api_key_name,
            "user_id": self.user_id,
            "username": self.username,
            # Its own bucket: traffic without a key or an owner is never attributed to (or taken from) a named user.
            "anonymous": self.api_key_id is None and self.user_id is None,
            **({"source": self.source} if self.source else {}),
        }


@dataclass
class RequestContext:
    request: ProxyRequest
    model: str
    route: ModelRoute | None = None  # None -> smart auto-routing over discovered models
    started_at: float = field(default_factory=time.perf_counter)
    routing_label: str = "primary"
    fallback_used: bool = False
    wol_triggered: bool = False
    race_candidates: int = 0
    errors: list[str] = field(default_factory=list)
    # Servers this request currently occupies (one entry per started upstream response), see BackendLoad.
    held: list[int] = field(default_factory=list)
    # With `ProxyRequest.affinity`: "hit" when the preferred target answered, "miss" when another one did (or none).
    affinity: str | None = None
    # The preferred fallback was tried first and failed: `_fallback` does not ask it again.
    fallback_tried: bool = False

    @property
    def routing_mode_label(self) -> str:
        if self.route is None:
            return "AUTO"
        return self.route.routing_mode.value

    @property
    def metric_model(self) -> str:
        """The `model` label of the Prometheus series: the matched rule's name ("*" for the catch-all rule, whatever the
        client asked for) or a model a server reported. Never a free-form client string, so the series stay bounded."""
        return self.route.public_model_name if self.route is not None else self.model


def latency_sort_key(backend: BackendServer) -> tuple[int, float, int]:
    """Lowest measured latency first; servers never measured go last; DEGRADED after ONLINE."""
    degraded = 1 if backend.status == BackendStatus.DEGRADED else 0
    if backend.last_latency_ms is None:
        return (degraded, float("inf"), backend.id)
    return (degraded, float(backend.last_latency_ms), backend.id)


class MediaStreamAborted(Exception):
    """A media answer cut off upstream after its headers went out. Raised in place of the transport error (already
    logged as one warning) so the response ends without its last chunk and the client sees the file is incomplete;
    `bootstrap.quiet_aborted_media_streams` keeps the ASGI server from logging it again as a traceback."""


class TrackedBody:
    """A response body that knows whether it was ever iterated. `close()` (called by the HTTP layer once the
    response is over, however it ended) runs `on_abandon` for a body nobody read: an async generator that never
    started never runs its own clean-up."""

    def __init__(self, body: AsyncIterator[bytes], on_abandon: Callable[[], Any]):
        self._body = body
        self._on_abandon = on_abandon
        self.started = False
        self._closed = False

    def __aiter__(self) -> AsyncIterator[bytes]:
        self.started = True
        return self._body.__aiter__()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if not self.started:
            await self._on_abandon()


@dataclass
class RoutedResponse:
    status_code: int
    headers: dict[str, str]
    media_type: str
    body_iter: AsyncIterator[bytes] | None = None
    json_body: dict[str, Any] | None = None
    # A media job (video): the server that answered, the model it ran and the rule target that sent it there (rule
    # id + slot), so the handler can send every later read of the job there with that target's current headers.
    backend_id: int | None = None
    upstream_model: str | None = None
    route_id: int | None = None
    target_slot: str | None = None
    # With `ProxyRequest.affinity`: whether the preferred target answered ("hit") or another one ("miss").
    affinity: str | None = None


class RouterEngine:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        http_client: httpx.AsyncClient,
        secret_box: SecretBox,
        event_bus: InMemoryEventBus,
        metrics: Metrics,
        wol_service: WolService,
        health_worker: HealthWorker,
        gateway: GatewayRuntime | None = None,
        load: BackendLoad | None = None,
    ):
        self._settings = settings
        self._sessions = session_factory
        self._http = http_client
        self._box = secret_box
        self._bus = event_bus
        self._metrics = metrics
        self._wol = wol_service
        self._health = health_worker
        self._gateway = gateway or GatewayRuntime()
        self.load = load or BackendLoad()
        self.in_flight = InFlightRequests()

    def _event(self, ctx: "RequestContext", event_type: str, **payload: Any) -> dict[str, Any]:
        # Every request event names its endpoint (chat, audio.speech, ...) next to who sent it.
        return make_event(event_type, **{"endpoint": ctx.request.endpoint, **payload}, **ctx.request.tags)

    async def _publish(self, event: dict[str, Any]) -> None:
        """Every engine event goes through here: `in_flight` follows each request for late-joining topologies."""
        self.in_flight.observe(event)
        await self._bus.publish(event)

    # ------------------------------------------------------------------ public
    async def handle(self, request: ProxyRequest) -> RoutedResponse:
        model = request.payload.get("model")
        if not isinstance(model, str) or not model.strip():
            raise RoutingError(400, "The 'model' field is required.", "invalid_request", "invalid_request_error")
        model = model.strip()
        if len(model) > MAX_MODEL_NAME_LENGTH:
            raise RoutingError(400, f"The 'model' field may be at most {MAX_MODEL_NAME_LENGTH} characters.", "invalid_request", "invalid_request_error")
        # Servers are only sent what they serve (`BackendServer.capabilities`). Servers without stored capabilities serve
        # chat / completions / embeddings, so for those endpoints every filter below keeps every server.
        capability = capability_of(request.endpoint)
        # A rule whose "Applies to" leaves this endpoint out does not match it (NULL = every endpoint, as always).
        if request.route_override is not None:
            route = request.route_override
            if not route.applies_to_capability(capability):
                raise RoutingError(
                    400, f"Rule '{route.public_model_name}' applies only to {_scope(route)} requests, not {path_of(request.endpoint)}.",
                    "capability_not_supported", "invalid_request_error",
                )
            if request.allowed_backend_ids is not None:
                _restrict_route(route, request.allowed_backend_ids)
        else:
            route = await self._load_route(model, request.allowed_backend_ids, capability)
            if (
                route is not None and route.public_model_name == CATCH_ALL and model != CATCH_ALL
                and self._gateway.smart_auto_routing_enabled and _incapable_targets(route, capability)
            ):
                route = None  # a "*" rule none of whose servers serves this endpoint: smart auto-routing may still
        if route is not None:
            incapable = _incapable_targets(route, capability)
            if incapable:
                lack = ", ".join(sorted({b.name for b in incapable}))
                raise RoutingError(
                    400,
                    f"No server of rule '{route.public_model_name}' can serve {path_of(request.endpoint)}: it needs the "
                    f"'{capability}' capability ({lack} {'lacks' if len(incapable) == 1 else 'lack'} it).",
                    "capability_not_supported", "invalid_request_error",
                )
            _restrict_capability(route, capability)
        candidates: list[BackendServer] = []
        if route is None and not self._gateway.smart_auto_routing_enabled:
            await self._refuse_left_out(model, request.endpoint, capability)
            raise RoutingError(
                404, f"Model '{model}' is not routed (Smart Auto-Routing is disabled).", "model_not_routed", "invalid_request_error",
            )
        if route is None:
            hosting = await self._load_auto_candidates(model, request.allowed_backend_ids)
            candidates = [b for b in hosting if b.supports(capability)]
            if not candidates:
                await self._refuse_left_out(model, request.endpoint, capability)
            if hosting and not candidates:
                raise RoutingError(
                    400,
                    f"The servers hosting '{model}' cannot serve {path_of(request.endpoint)}: none has the '{capability}' capability.",
                    "capability_not_supported", "invalid_request_error",
                )
            if not candidates:
                if request.allowed_backend_ids is not None and await self._load_auto_candidates(model, None):
                    raise RoutingError(403, f"The servers hosting '{model}' are not permitted for this API key. Contact admin to request access.", "backend_not_permitted", "permission_error")
                raise RoutingError(
                    404, f"The model '{model}' does not exist on any enabled server and has no routing rule.",
                    "model_not_found", "invalid_request_error",
                )
        ctx = RequestContext(request=request, model=model, route=route)
        await self._publish(
            self._event(ctx, "REQUEST_STARTED", model=ctx.model, routing_mode=ctx.routing_mode_label, endpoint=request.endpoint, stream=request.stream)
        )
        try:
            if route is None:
                start = await self._route_auto_pool(ctx, candidates)
            elif route.routing_mode == RoutingMode.RACE_FASTEST and uses_adapter(request.endpoint):
                # A race would upload the file to every server and render it several times: for media (and
                # classification, a single JSON answer with nothing to stream) a race rule balances its members
                # instead (ranked, one attempt at a time, nothing buffered).
                start = await self._route_group(ctx, balancer=True, race=True)
            elif route.routing_mode == RoutingMode.RACE_FASTEST:
                start = await self._route_race(ctx)
            elif route.routing_mode in (RoutingMode.LOAD_BALANCE, RoutingMode.BALANCER):
                start = await self._route_group(ctx, balancer=route.routing_mode == RoutingMode.BALANCER)
            else:
                start = await self._route_primary_fallback(ctx)
        except RoutingError as exc:
            await self._record(ctx, None, exc.status_code, None, None)
            await self._publish(self._event(ctx, "REQUEST_FAILED", model=ctx.model, status_code=exc.status_code, message=exc.message))
            raise
        except UploadError as exc:
            # The upload cannot be sent as this attempt needs it (no boundary of RMT's own that its parts leave free,
            # ...): the client's error, finished like a routing error instead of escaping as a 500.
            error = RoutingError(exc.status_code, exc.message, exc.code, "invalid_request_error" if exc.status_code < 500 else "server_error")
            await self._record(ctx, None, error.status_code, None, None)
            await self._publish(self._event(ctx, "REQUEST_FAILED", model=ctx.model, status_code=error.status_code, message=error.message))
            raise error from None
        except asyncio.CancelledError:
            # The client hung up while the request was still being routed (waiting for a slot, a wake-up or the first
            # token): free what it held and close it like an abandoned body, so no topology keeps a ghost.
            self._release_all(ctx)
            try:
                await asyncio.shield(self._record(ctx, None, 499, None, None))
            except BaseException:  # pragma: no cover - cancelled again (shutdown): the in-flight entry still goes
                pass
            self.in_flight.discard(request.request_id)
            raise
        except BaseException:
            self._release_all(ctx)  # cancelled (client gone) or crashed while routing: free the servers it held
            self.in_flight.discard(request.request_id)
            raise
        return self._build_response(ctx, start)

    async def list_public_models(self, allowed_backend_ids: set[int] | None = None, capabilities: set[str] | None = None) -> list[dict[str, Any]]:
        """Deduplicated union of every enabled server's discovered (and hand-listed) models plus the names of enabled
        flow rules (the "*" catch-all rule is never listed). With `allowed_backend_ids`, only those servers contribute.
        With `capabilities` (the emulations), only names something serves one of them for, each entry carrying
        `capabilities`: what of those its rule (for the request types the rule takes) or hosting servers serve."""
        if capabilities is not None:
            return await self._models_by_capability(allowed_backend_ids, capabilities)
        async with self._sessions() as session:
            route_rows = (
                await session.execute(
                    select(ModelRoute.public_model_name, ModelRoute.created_at).where(
                        ModelRoute.is_enabled.is_(True), ModelRoute.public_model_name != CATCH_ALL
                    )
                )
            ).all()
            stmt = select(BackendServer.discovered_models, BackendServer.manual_models, BackendServer.created_at).where(BackendServer.is_enabled.is_(True))
            if allowed_backend_ids is not None:
                stmt = stmt.where(BackendServer.id.in_(allowed_backend_ids or [-1]))
            backend_rows = (await session.execute(stmt)).all()
            catch_all = (
                await session.execute(select(ModelRoute.id).where(ModelRoute.is_enabled.is_(True), ModelRoute.public_model_name == CATCH_ALL))
            ).first()
        if not self._gateway.smart_auto_routing_enabled and catch_all is None:
            backend_rows = []  # strict mode: only models with a rule of their own are routed, so only those are listed
        created_by_name: dict[str, int] = {}
        for name, created in route_rows:
            created_by_name.setdefault(name, int(created.timestamp()) if created else int(time.time()))
        for models, manual, created in backend_rows:
            stamp = int(created.timestamp()) if created else int(time.time())
            for name in [*(models or []), *(manual or [])]:
                created_by_name.setdefault(name, stamp)
        return [
            {"id": name, "object": "model", "created": created_by_name[name], "owned_by": "rmt"}
            for name in sorted(created_by_name)
        ]

    async def _models_by_capability(self, allowed: set[int] | None, capabilities: set[str]) -> list[dict[str, Any]]:
        async with self._sessions() as session:
            rules = list(
                (await session.execute(select(ModelRoute).where(ModelRoute.is_enabled.is_(True)).order_by(ModelRoute.id))).scalars().unique().all()
            )
            for rule in rules:
                _ = rule.primary_backend, rule.fallback_backend, [t.backend for t in rule.race_targets]
            stmt = select(BackendServer).where(BackendServer.is_enabled.is_(True)).order_by(BackendServer.id)
            if allowed is not None:
                stmt = stmt.where(BackendServer.id.in_(allowed or [-1]))
            backends = list((await session.execute(stmt)).scalars().all())
            session.expunge_all()
        by_name: dict[str, list[ModelRoute]] = {}
        for rule in rules:
            by_name.setdefault(rule.public_model_name, []).append(rule)
        served: dict[str, set[str]] = {}
        created: dict[str, int] = {}
        for name, named in by_name.items():
            if name == CATCH_ALL:
                continue
            for capability in capabilities:
                rule = pick_rule(named, capability)
                if rule is None or not rule.applies_to_capability(capability):
                    continue
                targets = [b for b in _rule_targets(rule) if b.is_enabled and (allowed is None or b.id in allowed)]
                if any(b.supports(capability) for b in targets):
                    served.setdefault(name, set()).add(capability)
                    created.setdefault(name, int(rule.created_at.timestamp()) if rule.created_at else int(time.time()))
        if self._gateway.smart_auto_routing_enabled or CATCH_ALL in by_name:
            for backend in backends:
                stamp = int(backend.created_at.timestamp()) if backend.created_at else int(time.time())
                for name in backend.model_names:
                    for capability in capabilities:
                        # a rule of the name taking this request type decides it, not the servers reporting the name
                        if name in by_name and pick_rule(by_name[name], capability) is not None:
                            continue
                        if backend.supports(capability):
                            served.setdefault(name, set()).add(capability)
                            created.setdefault(name, stamp)
        return [
            {"id": name, "object": "model", "created": created[name], "owned_by": "rmt", "capabilities": sorted(served[name])}
            for name in sorted(served)
        ]

    def rebind_sessions(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Point the engine at a different database (used when the setup wizard hot-swaps the engine)."""
        self._sessions = session_factory

    # ------------------------------------------------------------------ loading
    async def _load_auto_candidates(self, public_model: str, allowed: set[int] | None = None) -> list[BackendServer]:
        """Enabled servers that reported `public_model` in their model list (smart auto-routing pool)."""
        async with self._sessions() as session:
            backends = (
                await session.execute(select(BackendServer).where(BackendServer.is_enabled.is_(True)).order_by(BackendServer.id))
            ).scalars().all()
            session.expunge_all()
        return [b for b in backends if b.hosts_model(public_model) and (allowed is None or b.id in allowed)]

    async def _enabled_rules(self, session: AsyncSession, public_model: str) -> list[ModelRoute]:
        """Every enabled rule of a name: one per request-type scope (at most one of them without a scope)."""
        return list(
            (
                await session.execute(
                    select(ModelRoute).where(ModelRoute.public_model_name == public_model, ModelRoute.is_enabled.is_(True)).order_by(ModelRoute.id)
                )
            ).scalars().unique().all()
        )

    async def _select_route(self, session: AsyncSession, public_model: str, capability: str | None = None) -> ModelRoute | None:
        return pick_rule(await self._enabled_rules(session, public_model), capability)

    async def _load_route(self, public_model: str, allowed: set[int] | None = None, capability: str | None = None) -> ModelRoute | None:
        """The rule for `public_model` and this request type, else the "*" catch-all rule's, restricted to the
        caller's allowed servers (`pick_rule`: the rule that names the type, else the one without a scope)."""
        async with self._sessions() as session:
            route = await self._select_route(session, public_model, capability)
            if route is not None and capability is not None and not route.applies_to_capability(capability):
                route = None
            if route is None and public_model != CATCH_ALL:
                route = await self._select_route(session, CATCH_ALL, capability)
                if route is not None and capability is not None and not route.applies_to_capability(capability):
                    route = None
            if route is None:
                return None
            # Touch relationships so they are loaded before the session closes.
            _ = route.primary_backend, route.fallback_backend, [t.backend for t in route.race_targets]
            session.expunge_all()
        if allowed is not None:
            _restrict_route(route, allowed)
        return route

    async def _refuse_left_out(self, model: str, endpoint: str, capability: str) -> None:
        """Nothing routes this request: when that is because the model's own rules handle other request types only,
        say so (400) instead of "not found"."""
        async with self._sessions() as session:
            rules = await self._enabled_rules(session, model)
        if rules and pick_rule(rules, capability) is None:
            what = " / ".join(SCOPE_LABELS.get(c, c) for c in CAPABILITIES if any(c in (r.applies_to or ()) for r in rules))
            verb = "applies" if len(rules) == 1 else "apply"
            raise RoutingError(
                400,
                f"{'Rule' if len(rules) == 1 else 'Rules'} '{model}' {verb} only to {what} requests, and nothing else routes {path_of(endpoint)} for '{model}'.",
                "capability_not_supported", "invalid_request_error",
            )

    # ------------------------------------------------------------------ helpers
    async def _attempt(
        self, ctx: RequestContext, backend: BackendServer, upstream_model: str, on_connect: Callable[[], None] | None = None,
        settings: dict[str, Any] | None = None, slot: str | None = None,
    ) -> UpstreamStart:
        """One upstream attempt. `settings`: the Advanced Settings of the target being tried (the rule's primary /
        fallback params or the member's), applied to this attempt's own copy of the payload only. `slot`: which target
        of the rule that is (None for smart auto-routing)."""
        if upstream_model in ("", CATCH_ALL):
            upstream_model = ctx.model  # catch-all rules and "same as requested" steps pass the client's name through
        # Translated providers build their OpenAI payloads themselves: hand them the name the client should see.
        response_model = ctx.model if self._gateway.emulate_requested_model else upstream_model
        provider = backend.provider_type.value
        tuned = (
            resolve_settings(
                ctx.request.endpoint, ctx.request.payload, settings, provider, self._box, multipart=ctx.request.upload is not None,
                client_thinking=ctx.request.thinking,
            )
            if settings else None
        )
        payload = tuned.payload if tuned else ctx.request.payload
        overrides = tuned.overrides if tuned else None
        if ctx.request.thinking is not None and ctx.request.endpoint == "chat" and (overrides is None or overrides.thinking is None):
            # The client's own choice (an emulation's `think`), mapped per provider like a target's thinking setting,
            # except that an "off" the model cannot take is left out. A target's own thinking setting wins over it.
            overrides = UpstreamOverrides(
                thinking=ctx.request.thinking, extra_body=overrides.extra_body if overrides else None,
                headers=overrides.headers if overrides else {}, client_thinking=True,
            )
        drop = ctx.request.soft_params & UNSUPPORTED_PARAMS.get(provider, frozenset())
        if drop:
            payload = {k: v for k, v in payload.items() if k not in drop}
        preferred = self._is_preferred(ctx, backend, slot)
        # Concurrency limit: with every slot of the server taken the request waits here, at the gateway, until one
        # frees. The server counts as loaded from then until the request ends (or this attempt is dropped).
        await self.load.acquire_slot(backend, on_queued=lambda position: self._queued_event(ctx, backend, upstream_model, position))
        try:
            # The request leg: tells the topology / flow simulator which server and which actual model is being
            # asked. Only now: a request still waiting for a slot stays drawn at the gateway.
            # With Advanced Settings it also names what was applied (parameter names, a count of custom headers).
            await self._publish(
                self._event(
                    ctx, "ROUTE_DECISION", backend_id=backend.id, backend=backend.name, routing_mode=ctx.routing_label,
                    fallback_used=ctx.fallback_used, **_models(ctx.model, upstream_model), **(tuned.event_fields if tuned else {}),
                    **({"affinity": True} if preferred else {}),
                )
            )
            if uses_adapter(ctx.request.endpoint):
                start = await start_media_upstream(
                    self._http, self._box, backend, ctx.request.endpoint, payload, ctx.request.upload, upstream_model, on_connect, overrides,
                )
            else:
                start = await start_upstream(
                    self._http, self._box, backend, ctx.request.endpoint, payload, upstream_model, ctx.request.stream, response_model,
                    on_connect, overrides,
                )
        except BaseException:
            self.load.release(backend.id)
            raise
        ctx.held.append(backend.id)
        start.target_slot = slot
        if ctx.request.affinity is not None:
            ctx.affinity = "hit" if preferred else "miss"
        return start

    def _is_preferred(self, ctx: RequestContext, backend: BackendServer, slot: str | None) -> bool:
        """This target is the one `ProxyRequest.affinity` asks for: same rule, same slot, same server."""
        affinity = ctx.request.affinity
        if affinity is None or affinity.backend_id != backend.id:
            return False
        route_id = ctx.route.id if ctx.route is not None else None
        return affinity.route_id == route_id and affinity.slot == slot

    def _prefers(self, ctx: RequestContext, slot: str) -> bool:
        """`ProxyRequest.affinity` names this slot of the rule being followed."""
        affinity = ctx.request.affinity
        return affinity is not None and ctx.route is not None and affinity.route_id == ctx.route.id and affinity.slot == slot

    def _release_one(self, ctx: RequestContext, backend_id: int) -> None:
        """An attempt that was started but is not used (race loser, discarded answer) no longer loads its server."""
        if backend_id in ctx.held:
            ctx.held.remove(backend_id)
            self.load.release(backend_id)

    def _release_all(self, ctx: RequestContext) -> None:
        while ctx.held:
            self.load.release(ctx.held.pop())

    async def _queued_event(self, ctx: RequestContext, backend: BackendServer, upstream_model: str, position: int) -> None:
        """The request waits at the gateway for a free slot on `backend` (`position` in its line, 1 = next)."""
        log.info("%s: %s waits for a slot on %s (#%d in line)", ctx.request.request_id or "-", ctx.model, backend.name, position)
        await self._publish(
            self._event(
                ctx, "REQUEST_QUEUED", backend_id=backend.id, backend=backend.name, routing_mode=ctx.routing_label,
                position=position, active=self.load.active(backend.id), limit=backend.max_concurrent_requests,
                **_models(ctx.model, upstream_model),
            )
        )

    async def _busy_event(self, ctx: RequestContext, backend: BackendServer, overflow_to: BackendServer | None) -> None:
        reason = f"{backend.name}: busy ({self.load.active(backend.id)}/{backend.max_concurrent_requests} requests in flight)"
        ctx.errors.append(reason)
        await self._publish(
            self._event(
                ctx, "BACKEND_BUSY", model=ctx.model, backend_id=backend.id, backend=backend.name, active=self.load.active(backend.id),
                limit=backend.max_concurrent_requests, overflow_backend_id=overflow_to.id if overflow_to else None,
                overflow_backend=overflow_to.name if overflow_to else None,
            )
        )

    async def _confirm_available(self, backend: BackendServer) -> bool:
        """True when `backend` can take the request now. A stored OFFLINE/WAKING status that is older than
        RECHECK_AFTER_SECONDS is re-probed first, so a server that came back since the last health round is used
        instead of falling back prematurely. The probe follows the health rules (WoL servers: bare TCP connect only,
        which never wakes them)."""
        if backend.status in AVAILABLE:
            return True
        checked = backend.last_checked_at
        if checked is not None:
            if checked.tzinfo is None:
                checked = checked.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - checked).total_seconds() < RECHECK_AFTER_SECONDS:
                return False
        try:
            await asyncio.wait_for(
                self._health.check_backend(backend, publish=True),
                timeout=float(self._settings.health_probe_timeout_seconds) + 1.0,
            )
        except (asyncio.TimeoutError, httpx.HTTPError, OSError) as exc:
            log.debug("re-check of %s failed: %s", backend.name, exc)
            return False
        return backend.status in AVAILABLE

    async def _wake(self, ctx: RequestContext, backend: BackendServer, hold: bool) -> None:
        ctx.wol_triggered = True
        if hold:
            await self._wol.trigger(backend, reason="wake_and_hold")
        else:
            self._wol.trigger_in_background(backend, reason="wake_and_fallback")
        if backend.status != BackendStatus.WAKING:
            await self._health.mark_waking(backend)
        await self._publish(
            self._event(ctx, "WAKING", model=ctx.model, backend_id=backend.id, backend=backend.name, hold=hold)
        )

    async def _hold_until_online(self, backend: BackendServer) -> bool:
        deadline = time.monotonic() + float(backend.wol_timeout_seconds or 60)
        interval = max(0.01, float(self._settings.wol_poll_interval_seconds))
        while time.monotonic() < deadline:
            await asyncio.sleep(min(interval, max(0.0, deadline - time.monotonic())))
            result = await self._health.check_backend(backend, publish=True, force_http=True)
            if result.status in AVAILABLE:
                return True
        return False

    async def _fallback(self, ctx: RequestContext, reason: str) -> UpstreamStart:
        route = ctx.route
        assert route is not None
        fb = route.fallback_backend
        if fb is None:
            detail = "; ".join(ctx.errors) if ctx.errors else reason
            raise RoutingError(503, f"No backend available for '{ctx.model}': {detail}", "backend_unavailable")
        if ctx.fallback_tried:  # asked first (affinity) and failed: not again
            raise RoutingError(502, f"All backends failed for '{ctx.model}': {'; '.join(ctx.errors)}", "upstream_failed")
        await self._confirm_available(fb)
        if fb.status not in AVAILABLE and route.fallback_wake_if_sleeping and fb.wol_enabled:
            # Fallback step configured as "Wake via WoL & wait": wake the backup and hold the request for it.
            ctx.errors.append(f"{fb.name} (fallback): {fb.status.value}, waking")
            await self._wake(ctx, fb, hold=True)
            if not await self._hold_until_online(fb):
                self._wol.record_timeout(fb)
                ctx.errors.append(f"{fb.name}: did not come online within {fb.wol_timeout_seconds}s")
                raise RoutingError(504, f"Fallback for '{ctx.model}' did not wake up: {'; '.join(ctx.errors)}", "backend_unavailable")
        if fb.status not in AVAILABLE:
            ctx.errors.append(f"{fb.name} (fallback): {fb.status.value}")
            raise RoutingError(
                503, f"Fallback for '{ctx.model}' is unavailable: {'; '.join(ctx.errors)}", "backend_unavailable"
            )
        ctx.fallback_used = True
        ctx.routing_label = "fallback"
        upstream = _upstream_name(ctx.model, route.fallback_upstream_model)
        await self._publish(
            self._event(ctx, "FALLBACK", backend_id=fb.id, backend=fb.name, reason=reason, **_models(ctx.model, upstream))
        )
        try:
            return await self._attempt(ctx, fb, upstream, settings=route.fallback_params, slot=FALLBACK_SLOT)
        except UpstreamError as exc:
            ctx.errors.append(str(exc))
            status = exc.status_code if not exc.retriable and 400 <= exc.status_code < 500 else 502
            raise RoutingError(status, f"All backends failed for '{ctx.model}': {'; '.join(ctx.errors)}", "upstream_failed")

    def _fail(self, ctx: RequestContext, reason: str, status: int = 503) -> RoutingError:
        detail = "; ".join(ctx.errors) if ctx.errors else reason
        return RoutingError(status, f"'{ctx.model}' is unavailable: {detail}", "backend_unavailable")

    # ------------------------------------------------------------------ mode A
    async def _route_primary_fallback(self, ctx: RequestContext) -> UpstreamStart:
        """Direct routing governed by the route's offline_policy, with optional cross-model fallback."""
        route = ctx.route
        assert route is not None
        policy = route.offline_policy
        primary = route.primary_backend
        capability = capability_of(ctx.request.endpoint)
        if primary is not None and not primary.supports(capability):
            # Not a candidate for this endpoint at all (whatever its health): the fallback is the rule's server for it.
            ctx.errors.append(f"{primary.name}: no '{capability}' capability")
            return await self._fallback(ctx, f"primary lacks the '{capability}' capability")
        if primary is None:
            ctx.errors.append("no primary server assigned")
            if policy == OfflinePolicy.FALLBACK_MODEL:
                return await self._fallback(ctx, "no primary server assigned")
            raise self._fail(ctx, "no primary server assigned")

        fb = route.fallback_backend
        if self._prefers(ctx, FALLBACK_SLOT) and fb is not None and await self._confirm_available(fb):
            # An earlier call of this session was answered by the fallback: ask it first, then go on as usual.
            ctx.fallback_used = True
            ctx.routing_label = "fallback"
            try:
                return await self._attempt(ctx, fb, _upstream_name(ctx.model, route.fallback_upstream_model), settings=route.fallback_params, slot=FALLBACK_SLOT)
            except UpstreamError as exc:
                ctx.errors.append(str(exc))
                if not exc.retriable and exc.status_code != 404:
                    raise RoutingError(exc.status_code, str(exc), "upstream_error", "invalid_request_error")
                ctx.fallback_tried = True
                ctx.fallback_used = False
                ctx.routing_label = "primary"

        # Health first: a stale "offline" is re-probed so an online primary is never skipped for the fallback.
        if await self._confirm_available(primary):
            if (
                self.load.is_busy(primary) and fb is not None and not ctx.fallback_tried and not self._prefers(ctx, PRIMARY_SLOT)
                and not self.load.is_busy(fb) and await self._confirm_available(fb)
            ):
                # Online but saturated: the optional fallback answers instead of the request queuing on the primary.
                await self._busy_event(ctx, primary, fb)
                return await self._fallback(ctx, "primary busy")
            return await self._try_primary(ctx, primary)

        ctx.errors.append(f"{primary.name}: {primary.status.value}")
        if policy == OfflinePolicy.WAKE_ON_DEMAND and primary.wol_enabled:
            await self._wake(ctx, primary, hold=True)
            if await self._hold_until_online(primary):
                return await self._try_primary(ctx, primary)
            self._wol.record_timeout(primary)
            ctx.errors.append(f"{primary.name}: did not come online within {primary.wol_timeout_seconds}s")
            raise self._fail(ctx, "wake timeout", 504)
        if policy == OfflinePolicy.FALLBACK_MODEL:
            if route.fallback_wake_primary and primary.wol_enabled:
                await self._wake(ctx, primary, hold=False)
            return await self._fallback(ctx, f"primary {primary.status.value.lower()}")
        raise self._fail(ctx, f"primary {primary.status.value.lower()}")

    async def _try_primary(self, ctx: RequestContext, primary: BackendServer) -> UpstreamStart:
        route = ctx.route
        assert route is not None
        upstream = _upstream_name(ctx.model, route.primary_upstream_model)
        try:
            ctx.routing_label = "primary"
            if not route.timeout_seconds:
                return await self._attempt(ctx, primary, upstream, settings=route.primary_params, slot=PRIMARY_SLOT)
            # Timeout switch: wait_for cancels the attempt, which closes the upstream connection.
            return await asyncio.wait_for(
                self._attempt(ctx, primary, upstream, settings=route.primary_params, slot=PRIMARY_SLOT), timeout=float(route.timeout_seconds)
            )
        except asyncio.TimeoutError:
            reason = f"{primary.name}: no response within {route.timeout_seconds:g}s"
            ctx.errors.append(reason)
            await self._publish(
                self._event(ctx, "TIMEOUT", backend_id=primary.id, backend=primary.name, timeout_seconds=route.timeout_seconds, **_models(ctx.model, upstream))
            )
            if route.fallback_backend is not None:
                log.warning("primary %s timed out after %ss for %s; failing over", primary.name, route.timeout_seconds, ctx.model)
                return await self._fallback(ctx, f"primary timed out after {route.timeout_seconds:g}s")
            raise RoutingError(504, f"'{ctx.model}' timed out: {reason}", "upstream_timeout")
        except UpstreamError as exc:
            ctx.errors.append(str(exc))
            can_fall_back = route.offline_policy == OfflinePolicy.FALLBACK_MODEL and route.fallback_backend is not None
            if exc.status_code == 404 and can_fall_back:
                # Reachable, but the model is not (or no longer) on the primary: that is what the fallback is for.
                log.warning("primary %s does not serve %s; failing over", primary.name, ctx.model)
                return await self._fallback(ctx, f"model not available on primary: {exc}")
            if not exc.retriable:
                raise RoutingError(exc.status_code, str(exc), "upstream_error", "invalid_request_error")
            if can_fall_back:
                log.warning("primary %s failed (%s); failing over", primary.name, exc)
                return await self._fallback(ctx, f"primary failed: {exc}")
            raise RoutingError(502, f"'{ctx.model}' failed on {primary.name}: {exc}", "upstream_failed")

    # ------------------------------------------------------------------ smart auto-routing
    async def _route_auto_pool(self, ctx: RequestContext, candidates: list[BackendServer]) -> UpstreamStart:
        """No explicit rule: try every online server hosting the model (fastest first), else wake a sleeping one."""
        ctx.routing_label = "auto"
        if not any(b.status in AVAILABLE for b in candidates):
            for backend in candidates:  # stale statuses: re-probe before waking anything or giving up
                if await self._confirm_available(backend):
                    break
        # Free servers first (fastest first); busy ones (at their concurrency limit) only when every free one failed.
        available = [b for b in candidates if b.status in AVAILABLE]
        online = sorted(available, key=lambda b: (self.load.is_busy(b), *latency_sort_key(b)))
        affinity = ctx.request.affinity
        if affinity is not None and affinity.route_id is None:
            # An earlier call of this session went to this server: ask it first.
            online.sort(key=lambda b: b.id != affinity.backend_id)
        sleeping = [b for b in candidates if b.status not in AVAILABLE and b.wol_enabled]
        sleeping.sort(key=lambda b: (0 if b.status == BackendStatus.WAKING else 1, latency_sort_key(b)))
        for backend in candidates:
            if backend.status not in AVAILABLE and not backend.wol_enabled:
                ctx.errors.append(f"{backend.name}: {backend.status.value}")

        for index, backend in enumerate(online):
            try:
                start = await self._attempt(ctx, backend, ctx.model)
            except UpstreamError as exc:
                ctx.errors.append(str(exc))
                if not exc.retriable:
                    raise RoutingError(exc.status_code, str(exc), "upstream_error", "invalid_request_error")
                remaining = online[index + 1 :]
                if remaining:
                    log.warning("auto-route: %s failed for %s (%s); trying %s", backend.name, ctx.model, exc, remaining[0].name)
                    await self._publish(
                        self._event(ctx, "FALLBACK", model=ctx.model, backend_id=remaining[0].id, backend=remaining[0].name, reason=f"{backend.name} failed: {exc}")
                    )
                continue
            if index > 0:
                ctx.fallback_used = True
            return start

        if online and not sleeping:
            raise RoutingError(502, f"All servers hosting '{ctx.model}' failed: {'; '.join(ctx.errors)}", "upstream_failed")

        if sleeping:
            target = sleeping[0]
            ctx.errors.append(f"{target.name}: {target.status.value}, waking")
            await self._wake(ctx, target, hold=True)
            if await self._hold_until_online(target):
                try:
                    return await self._attempt(ctx, target, ctx.model)
                except UpstreamError as exc:
                    ctx.errors.append(str(exc))
                    status = exc.status_code if not exc.retriable and 400 <= exc.status_code < 500 else 502
                    raise RoutingError(status, f"'{ctx.model}' failed on {target.name} after wake-up: {exc}", "upstream_failed")
            self._wol.record_timeout(target)
            ctx.errors.append(f"{target.name}: did not come online within {target.wol_timeout_seconds}s")
            raise self._fail(ctx, "wake timeout", 504)

        raise self._fail(ctx, "no server hosting this model is online")

    # ------------------------------------------------------------------ group / load balancer
    def _group_order(self, ctx: RequestContext, members: list[ModelRouteRaceTarget]) -> list[ModelRouteRaceTarget]:
        """Members able to serve the request, best first: hosting the model, not busy, least loaded, fastest
        recent first token, lowest probe latency. Members whose model list is unknown are kept (never synced)."""

        def hosts(target: ModelRouteRaceTarget) -> bool:
            backend = target.backend
            if not backend.model_names:
                return True
            return backend.hosts_model(_upstream_name(ctx.model, target.upstream_model_name))

        hosting = [t for t in members if hosts(t)] or members
        return sorted(hosting, key=lambda t: self.load.rank_key(t.backend))

    async def _route_group(self, ctx: RequestContext, balancer: bool = False, race: bool = False) -> UpstreamStart:
        """Group / Load Balancer block: send the request to the member with the lowest current load and the best
        recent responsiveness; if it fails, the next best member answers; then the rule's fallback, then a wake-up.
        `balancer` (BALANCER rule): the members are the servers wired to the block's BACKENDS port. `race`: a race
        rule serving a media request, balanced over its candidates."""
        route = ctx.route
        assert route is not None
        members = [t for t in route.race_targets if t.backend is not None]
        if not any(t.backend.status in AVAILABLE for t in members):
            for target in members:  # stale statuses: re-probe before waking anything or giving up
                if await self._confirm_available(target.backend):
                    break
        ordered = self._group_order(ctx, [t for t in members if t.backend.status in AVAILABLE])
        if ctx.request.affinity is not None:
            # An earlier call of this session went to this member: ask it first, the ranking follows.
            ordered.sort(key=lambda t: not self._is_preferred(ctx, t.backend, member_slot(t.backend.id)))
        ctx.routing_label = "balancer" if balancer else "group"
        ctx.race_candidates = len(ordered)
        if ordered:
            await self._publish(
                self._event(
                    ctx, "GROUP_SELECTED", model=ctx.model, backend_id=ordered[0].backend.id, backend=ordered[0].backend.name,
                    **({"balancer": True} if balancer else {}), **({"race_as_balance": True} if race else {}),
                    candidates=[
                        {"backend_id": t.backend.id, "backend": t.backend.name, "active": self.load.active(t.backend.id), "busy": self.load.is_busy(t.backend), "ttft_ms": self.load.ttft_ms(t.backend.id)}
                        for t in ordered
                    ],
                )
            )
        for index, target in enumerate(ordered):
            if index > 0:
                ctx.fallback_used = True
            try:
                return await self._attempt(ctx, target.backend, target.upstream_model_name, settings=target.params, slot=member_slot(target.backend.id))
            except UpstreamError as exc:
                ctx.errors.append(str(exc))
                if not exc.retriable and exc.status_code != 404:
                    raise RoutingError(exc.status_code, str(exc), "upstream_error", "invalid_request_error")
                if index + 1 < len(ordered):
                    nxt = ordered[index + 1].backend
                    log.warning("group: %s failed for %s (%s); trying %s", target.backend.name, ctx.model, exc, nxt.name)
                    await self._publish(
                        self._event(ctx, "FALLBACK", model=ctx.model, backend_id=nxt.id, backend=nxt.name, reason=f"{target.backend.name} failed: {exc}")
                    )

        for target in members:
            if target.backend.status not in AVAILABLE:
                ctx.errors.append(f"{target.backend.name}: {target.backend.status.value}")
        fb = route.fallback_backend
        if fb is not None:
            return await self._fallback(ctx, "no group member could answer")
        sleeping = [t for t in members if t.backend.status not in AVAILABLE and t.backend.wol_enabled and t.wake_if_sleeping]
        if not ordered and sleeping:
            target = sleeping[0]
            await self._wake(ctx, target.backend, hold=True)
            if await self._hold_until_online(target.backend):
                try:
                    return await self._attempt(ctx, target.backend, target.upstream_model_name, settings=target.params, slot=member_slot(target.backend.id))
                except UpstreamError as exc:
                    ctx.errors.append(str(exc))
                    raise RoutingError(502, f"'{ctx.model}' failed on {target.backend.name} after wake-up: {exc}", "upstream_failed")
            self._wol.record_timeout(target.backend)
            ctx.errors.append(f"{target.backend.name}: did not come online within {target.backend.wol_timeout_seconds}s")
            raise self._fail(ctx, "wake timeout", 504)
        if ordered:
            raise RoutingError(502, f"All group members failed for '{ctx.model}': {'; '.join(ctx.errors)}", "upstream_failed")
        raise self._fail(ctx, "no group member is online")

    # ------------------------------------------------------------------ mode B
    async def _route_race(self, ctx: RequestContext) -> UpstreamStart:
        route = ctx.route
        assert route is not None
        targets = list(route.race_targets)
        online = [t for t in targets if t.backend is not None and t.backend.status in AVAILABLE]
        sleeping = [t for t in targets if t.backend is not None and t.backend.status not in AVAILABLE and t.backend.wol_enabled]
        for target in sleeping:
            if target.backend.status != BackendStatus.WAKING:
                ctx.wol_triggered = True
                self._wol.trigger_in_background(target.backend, reason="race_prewake")
                await self._health.mark_waking(target.backend)

        if not online:
            ctx.errors.append("no race candidates online")
            if route.fallback_backend is not None and route.fallback_backend.status in AVAILABLE:
                return await self._fallback(ctx, "no race candidates online")
            hold_targets = [t for t in sleeping if t.wake_if_sleeping or route.offline_policy == OfflinePolicy.WAKE_ON_DEMAND]
            if hold_targets:
                target = hold_targets[0]
                await self._publish(
                    self._event(ctx, "WAKING", model=ctx.model, backend_id=target.backend.id, backend=target.backend.name, hold=True)
                )
                if await self._hold_until_online(target.backend):
                    ctx.routing_label = "primary"
                    try:
                        return await self._attempt(ctx, target.backend, target.upstream_model_name, settings=target.params, slot=member_slot(target.backend.id))
                    except UpstreamError as exc:
                        ctx.errors.append(str(exc))
                        raise RoutingError(502, f"All backends failed for '{ctx.model}': {exc}", "upstream_failed")
                self._wol.record_timeout(target.backend)
            raise RoutingError(503, f"No race candidates online for '{ctx.model}'", "backend_unavailable")

        online.sort(key=lambda t: -t.priority_weight)
        free = [t for t in online if not self.load.is_busy(t.backend)]
        if free and len(free) < len(online):
            for t in online:
                if t not in free:
                    await self._busy_event(ctx, t.backend, None)
            online = free  # a busy server would only queue the request: race the free ones
        ctx.routing_label = "race"
        ctx.race_candidates = len(online)
        if len(online) == 1:
            target = online[0]
            try:
                return await self._attempt(ctx, target.backend, target.upstream_model_name, settings=target.params, slot=member_slot(target.backend.id))
            except UpstreamError as exc:
                ctx.errors.append(str(exc))
                if not exc.retriable:
                    raise RoutingError(exc.status_code, str(exc), "upstream_error", "invalid_request_error")
                return await self._fallback(ctx, f"sole race candidate failed: {exc}")

        await self._publish(
            self._event(
                ctx,
                "RACE_STARTED",
                model=ctx.model,
                candidates=[{"backend_id": t.backend.id, "backend": t.backend.name} for t in online],
            )
        )
        strategy = route.race_strategy if route.race_strategy in RACE_STRATEGIES else "complete"
        connected: asyncio.Future[ModelRouteRaceTarget] = asyncio.get_running_loop().create_future()

        def connect_hook(target: ModelRouteRaceTarget) -> Callable[[], None] | None:
            if strategy != "ping":
                return None

            def hook() -> None:
                if not connected.done():
                    connected.set_result(target)

            return hook

        tasks: dict[asyncio.Task, ModelRouteRaceTarget] = {
            asyncio.create_task(self._race_attempt(ctx, t, strategy, connect_hook(t)), name=f"rmt-race-{t.backend.name}"): t
            for t in online
        }
        winner: UpstreamStart | None = None
        winner_target: ModelRouteRaceTarget | None = None
        pending = set(tasks)
        failed: list[str] = []
        ping_cancelled: list[str] = []
        leader: asyncio.Task | None = None
        try:
            while pending and winner is None:
                waiting: set[asyncio.Future] = set(pending)
                if strategy == "ping" and not connected.done():
                    waiting.add(connected)
                done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                if connected in done:
                    # First ping: the first server to answer 2xx wins; everyone else is cancelled right away.
                    leader = next(task for task, target in tasks.items() if target is connected.result())
                    pending.discard(leader)
                    ping_cancelled = await self._cancel_losers(ctx, pending, tasks)
                    pending = set()
                    try:
                        winner, winner_target = await leader, tasks[leader]
                    except UpstreamError as exc:
                        failed.append(tasks[leader].backend.name)
                        ctx.errors.append(str(exc))
                    break
                pending -= done
                for task in done:
                    target = tasks[task]
                    try:
                        start = task.result()
                    except UpstreamError as exc:
                        failed.append(target.backend.name)
                        ctx.errors.append(str(exc))
                        continue
                    except asyncio.CancelledError:
                        continue
                    except Exception as exc:  # pragma: no cover - defensive
                        failed.append(target.backend.name)
                        ctx.errors.append(f"{target.backend.name}: {exc}")
                        continue
                    if winner is None:
                        winner, winner_target = start, target
                    else:
                        await start.close()
                        self._release_one(ctx, target.backend.id)
                        self._metrics.race_cancelled_total.labels(model=ctx.metric_model, backend=target.backend.name).inc()
        finally:
            if leader is not None and not leader.done():
                leader.cancel()  # the request itself was cancelled while the ping winner was still starting
            cancelled = ping_cancelled + await self._cancel_losers(ctx, pending, tasks)

        if winner is None or winner_target is None:
            await self._publish(self._event(ctx, "RACE_FAILED", model=ctx.model, failed=failed))
            return await self._fallback(ctx, "all race candidates failed")

        self._metrics.race_wins_total.labels(model=ctx.metric_model, backend=winner_target.backend.name).inc()
        await self._publish(
            self._event(
                ctx,
                "RACE_WINNER",
                model=ctx.model,
                backend_id=winner_target.backend.id,
                backend=winner_target.backend.name,
                ttft_ms=round(winner.ttft_ms, 2),
                strategy=strategy,
                cancelled=cancelled,
                failed=failed,
            )
        )
        if cancelled:
            await self._publish(
                self._event(
                    ctx,
                    "RACE_CANCELLED",
                    model=ctx.model,
                    backends=cancelled,
                    backend_ids=[t.backend.id for t in online if t.backend.name in cancelled],
                    winner=winner_target.backend.name,
                )
            )
        return winner

    async def _race_attempt(
        self, ctx: RequestContext, target: ModelRouteRaceTarget, strategy: str, on_connect: Callable[[], None] | None,
    ) -> UpstreamStart:
        """One race candidate, finished at the point its win condition is met: "complete" reads the whole answer
        (replayed to the client once it has won), "token" reads up to the first generated text, "ping" returns at
        the first chunk (the winner was already decided by `on_connect`)."""
        start = await self._attempt(ctx, target.backend, target.upstream_model_name, on_connect, target.params, member_slot(target.backend.id))
        if not start.is_stream or strategy == "ping":
            return start
        try:
            if strategy == "token":
                return await read_until(start, lambda line: _inspect_sse_line(line).chars > 0)
            return await read_until(start)
        except BaseException:
            self._release_one(ctx, target.backend.id)
            raise

    async def _cancel_losers(
        self, ctx: RequestContext, pending: set[asyncio.Task], tasks: dict[asyncio.Task, ModelRouteRaceTarget]
    ) -> list[str]:
        """Cancel still-running race tasks and close any streams they already opened."""
        cancelled: list[str] = []
        for task in pending:
            task.cancel()
        if pending:
            results = await asyncio.gather(*pending, return_exceptions=True)
            for task, result in zip(pending, results):
                name = tasks[task].backend.name
                if isinstance(result, UpstreamStart):
                    await result.close()
                    self._release_one(ctx, tasks[task].backend.id)
                cancelled.append(name)
                self._metrics.race_cancelled_total.labels(model=ctx.metric_model, backend=name).inc()
        return cancelled

    # ------------------------------------------------------------------ response
    def _build_response(self, ctx: RequestContext, start: UpstreamStart) -> RoutedResponse:
        backend = start.backend
        headers = {
            "X-RMT-Routing-Mode": ctx.routing_label,
            "X-RMT-Routed-Backend": backend.name,
            "X-RMT-Fallback-Used": "true" if ctx.fallback_used else "false",
            "X-RMT-TTFT-Ms": f"{start.ttft_ms:.1f}",
            # Always the model that really answered, whatever name the body carries (see emulate_requested_model).
            "X-RMT-Upstream-Model": _header_safe(start.upstream_model),
            "X-RMT-Requested-Model": _header_safe(ctx.model),
        }
        if ctx.routing_label == "race":
            headers["X-RMT-Race-TTFT-Ms"] = f"{start.ttft_ms:.1f}"
        if is_media(ctx.request.endpoint):
            # Time to the first byte of an image or a sound is not a first token: it stays out of the ranking and out
            # of the time-to-first-token histogram.
            return self._media_response(ctx, start, headers)
        self._metrics.time_to_first_token_seconds.labels(model=ctx.metric_model, backend=backend.name).observe(start.ttft_ms / 1000.0)
        self.load.record_ttft(backend.id, start.ttft_ms)
        if start.is_stream:

            async def abandoned() -> None:
                # The client went away before the body was ever read: close upstream and finish the request so
                # no "in flight" entry is left behind on any topology.
                await start.close()
                await self._record(ctx, start, 499, None, start.ttft_ms)

            return RoutedResponse(
                status_code=200, headers=headers, media_type="text/event-stream",
                body_iter=TrackedBody(self._tracked_stream(ctx, start), abandoned),
            )
        body = dict(start.json_body or {})
        if "model" in body and self._gateway.emulate_requested_model:
            body["model"] = ctx.model
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else None
        text = extract_response_text(ctx.request.endpoint, body) if self._gateway.log_chat_content else None
        asyncio.get_running_loop().create_task(self._record(ctx, start, 200, usage, start.ttft_ms, response_text=text))
        return RoutedResponse(status_code=200, headers=headers, media_type="application/json", json_body=body)

    def _media_response(self, ctx: RequestContext, start: UpstreamStart, headers: dict[str, str]) -> RoutedResponse:
        """A media answer: the upstream status, Content-Type and bytes, as they arrive. No model rewriting, no tokens,
        nothing of the content logged."""
        if start.json_body is not None:  # a job object (video): the handler gives it RMT's own id
            asyncio.get_running_loop().create_task(self._record(ctx, start, start.status_code, None, start.ttft_ms))
            return RoutedResponse(
                status_code=start.status_code, headers=headers, media_type="application/json", json_body=dict(start.json_body),
                backend_id=start.backend.id, upstream_model=start.upstream_model, target_slot=start.target_slot,
                route_id=ctx.route.id if ctx.route is not None and start.target_slot else None,
            )
        upstream = {k.lower(): v for k, v in start.headers.items()}
        if "content-disposition" in upstream:
            headers["Content-Disposition"] = upstream["content-disposition"]

        async def abandoned() -> None:
            await start.close()
            await self._record(ctx, start, CLIENT_GONE, None, start.ttft_ms)

        return RoutedResponse(
            status_code=start.status_code, headers=headers, media_type=upstream.get("content-type") or "application/octet-stream",
            body_iter=TrackedBody(self._media_stream(ctx, start), abandoned),
            backend_id=start.backend.id, upstream_model=start.upstream_model, target_slot=start.target_slot,
            route_id=ctx.route.id if ctx.route is not None and start.target_slot else None, affinity=ctx.affinity,
        )

    async def _media_stream(self, ctx: RequestContext, start: UpstreamStart) -> AsyncIterator[bytes]:
        backend = start.backend
        self._metrics.connection_opened(ctx.metric_model, backend.name)
        status_code = start.status_code
        models = _models(ctx.model, start.upstream_model)
        await self._publish(
            self._event(ctx, "STREAM_STARTED", backend_id=backend.id, backend=backend.name, routing_mode=ctx.routing_label, fallback_used=ctx.fallback_used, **models)
        )
        try:
            async for chunk in start.iter_bytes():
                yield chunk
        except (httpx.HTTPError, UpstreamError) as exc:
            # Headers and part of the body are out: ending the response without its last chunk is the only honest
            # signal left (a truncated file must not look complete). Logged here, once.
            status_code = 502
            log.warning("media response from %s aborted: %s", backend.name, exc)
            raise MediaStreamAborted(f"{backend.name}: {exc}") from None
        except asyncio.CancelledError:
            status_code = CLIENT_GONE
            raise
        finally:
            await self._publish(
                self._event(ctx, "STREAM_FINISHED", backend_id=backend.id, backend=backend.name, status_code=status_code, **models)
            )
            await start.close()
            self._metrics.connection_closed(ctx.metric_model, backend.name)
            await self._record(ctx, start, status_code, None, start.ttft_ms)

    async def _tracked_stream(self, ctx: RequestContext, start: UpstreamStart) -> AsyncIterator[bytes]:
        backend = start.backend
        self._metrics.connection_opened(ctx.metric_model, backend.name)
        usage: dict[str, Any] | None = None
        delta_count = 0
        generated_chars = 0
        status_code = 200
        buffer = b""
        capture = self._gateway.log_chat_content
        # Emulation rewrites the "model" field of each SSE chunk and a usage chunk RMT asked for itself is
        # withheld, so those streams are forwarded line by line; otherwise it is a byte-for-byte passthrough.
        emulate = self._gateway.emulate_requested_model
        strip_usage = start.usage_injected
        by_line = emulate or strip_usage
        skip_blank = False
        models = _models(ctx.model, start.upstream_model)
        text_parts: list[str] = []
        finished = False

        async def stream_finished() -> None:
            # Published once, the moment the last chunk goes out: the UI stops its animation right then instead
            # of waiting for the upstream socket to close and the request log to be written.
            nonlocal finished
            if not finished:
                finished = True
                await self._publish(
                    self._event(ctx, "STREAM_FINISHED", backend_id=backend.id, backend=backend.name, status_code=status_code, **models)
                )

        await self._publish(
            self._event(ctx, "STREAM_STARTED", backend_id=backend.id, backend=backend.name, routing_mode=ctx.routing_label, fallback_used=ctx.fallback_used, **models)
        )
        try:
            async for chunk in start.iter_bytes():
                if not by_line:
                    yield chunk
                buffer += chunk
                done = False
                if b"\n" in buffer:
                    lines = buffer.split(b"\n")
                    buffer = lines.pop()
                    out: list[bytes] = []
                    for line in lines:
                        seen = _inspect_sse_line(line)
                        done = done or seen.done
                        if seen.usage is not None:
                            usage = seen.usage
                        if seen.is_delta:
                            delta_count += 1
                        generated_chars += seen.chars
                        if capture and seen.text:
                            text_parts.append(seen.text)
                        if not by_line:
                            continue
                        if strip_usage and seen.usage_only:
                            skip_blank = True
                            continue
                        if skip_blank and not line.strip():
                            skip_blank = False
                            continue
                        skip_blank = False
                        out.append(_emulate_model_line(line, ctx.model) if emulate else line)
                    if out:
                        yield b"\n".join(out) + b"\n"
                if done:
                    # `data: [DONE]` has been handed to the client: the stream is over, whatever the upstream
                    # still does with its connection.
                    await stream_finished()
            if buffer:
                # The last event had no line terminator: close it, or SSE clients never dispatch it (often [DONE]).
                seen = _inspect_sse_line(buffer)
                if seen.usage is not None:
                    usage = seen.usage
                if seen.is_delta:
                    delta_count += 1
                generated_chars += seen.chars
                if capture and seen.text:
                    text_parts.append(seen.text)
                if not by_line:
                    if buffer.strip():
                        yield b"\n\n"
                elif not (strip_usage and seen.usage_only) and buffer.strip():
                    yield (_emulate_model_line(buffer, ctx.model) if emulate else buffer) + b"\n\n"
        except (httpx.HTTPError, UpstreamError) as exc:
            status_code = 502
            log.warning("stream from %s aborted: %s", backend.name, exc)
            yield b'data: {"error": {"message": "upstream stream aborted", "type": "upstream_error"}}\n\n'
            yield SSE_DONE
        except asyncio.CancelledError:
            status_code = 499
            raise
        finally:
            # Streams that end without [DONE] (NDJSON, aborted, client gone) are announced here, still before the
            # slower clean-up below.
            await stream_finished()
            await start.close()
            self._metrics.connection_closed(ctx.metric_model, backend.name)
            if usage is None and (generated_chars or delta_count):
                # No usage from the upstream: ~4 characters per token (chunk count for deltas without text).
                completion = max(1, generated_chars // 4) if generated_chars else delta_count
                usage = {"prompt_tokens": 0, "completion_tokens": completion, "approximate": True}
            await self._record(ctx, start, status_code, usage, start.ttft_ms, response_text="".join(text_parts) if capture else None)

    async def _record(
        self,
        ctx: RequestContext,
        start: UpstreamStart | None,
        status_code: int,
        usage: dict[str, Any] | None,
        ttft_ms: float | None,
        response_text: str | None = None,
    ) -> None:
        self._release_all(ctx)  # the request is over: its servers are free for the next one
        duration = (time.perf_counter() - ctx.started_at)
        backend = start.backend if start else None
        backend_name = backend.name if backend else "none"
        prompt_tokens = _token_count((usage or {}).get("prompt_tokens"))
        completion_tokens = _token_count((usage or {}).get("completion_tokens"))
        estimated = bool((usage or {}).get("approximate"))
        if start is not None and status_code < 400 and ctx.request.endpoint in TOKEN_ENDPOINTS:
            # Upstreams that report no usage (or only part of it): estimate so quotas still apply.
            if not prompt_tokens:
                prompt_tokens = estimate_prompt_tokens(ctx.request.endpoint, ctx.request.payload)
                estimated = True
            if not completion_tokens and response_text and ctx.request.endpoint != "classify":
                completion_tokens = estimate_tokens(response_text)
                estimated = True
        total_tokens = prompt_tokens + completion_tokens
        request_content = response_content = None
        # Prompts and answers of chat and completions only: never embeddings, audio, transcripts, images or video.
        if self._gateway.log_chat_content and ctx.request.endpoint in CONTENT_ENDPOINTS and ctx.request.store_content:
            request_content = request_content_summary(ctx.request.endpoint, ctx.request.payload)[:MAX_CONTENT_CHARS]
            response_content = (response_text or "")[:MAX_CONTENT_CHARS] if response_text is not None else None
        self._metrics.requests_total.labels(
            model=ctx.metric_model, backend=backend_name, routing_mode=ctx.routing_label,
            status_code=str(status_code), fallback_used=str(ctx.fallback_used).lower(),
        ).inc()
        self._metrics.request_duration_seconds.labels(model=ctx.metric_model, backend=backend_name).observe(duration)
        if prompt_tokens:
            self._metrics.tokens_processed_total.labels(model=ctx.metric_model, backend=backend_name, direction="prompt").inc(prompt_tokens)
        if completion_tokens:
            self._metrics.tokens_processed_total.labels(model=ctx.metric_model, backend=backend_name, direction="completion").inc(completion_tokens)
        row = {
            "public_model_name": ctx.model,
            "upstream_model": start.upstream_model if start else None,
            "routing_mode": ctx.routing_label,
            "routed_backend_id": backend.id if backend else None,
            "routed_backend_name": backend.name if backend else None,
            "fallback_used": ctx.fallback_used,
            "race_candidates_count": ctx.race_candidates,
            "wol_triggered": ctx.wol_triggered,
            "status_code": status_code,
            "ttft_ms": ttft_ms,
            "total_duration_ms": duration * 1000.0,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "tokens_estimated": estimated,
            "api_key_id": ctx.request.api_key_id,
            "user_id": ctx.request.user_id,
            "request_id": ctx.request.request_id or None,
            "client_ip": ctx.request.client_ip,
            "endpoint": ctx.request.endpoint,
            "streamed": ctx.request.stream,
            "request_content": request_content,
            "response_content": response_content,
        }
        if ctx.request.source:
            row["source"] = ctx.request.source
        if ctx.request.session is not None:
            ctx.request.session.add(row, ctx.affinity)  # its owner writes one row for the whole session
        else:
            await self.write_log(row)
        await self._publish(
            self._event(
                ctx,
                "REQUEST_COMPLETED",
                **_models(ctx.model, start.upstream_model if start else None),
                backend_id=backend.id if backend else None,
                backend=backend_name,
                routing_mode=ctx.routing_label,
                fallback_used=ctx.fallback_used,
                status_code=status_code,
                ttft_ms=ttft_ms,
                duration_ms=round(duration * 1000.0, 2),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                streamed=ctx.request.stream,
            )
        )

    async def write_log(self, row: dict[str, Any]) -> None:
        """Store one request log row (the `RequestLog` columns by name). Never raises: logging must not break a
        response."""
        try:
            async with self._sessions() as session:
                session.add(RequestLog(**row))
                await session.commit()
        except Exception as exc:  # pragma: no cover - logging must never break responses
            log.warning("failed to persist request log: %s", exc)


def _models(requested: str, upstream: str | None) -> dict[str, Any]:
    """Model fields carried by events: `model` / `requested_model` = what the client asked for,
    `upstream_model` = what the server is actually running (differs when a rule remaps the name)."""
    return {"model": requested, "requested_model": requested, "upstream_model": upstream or requested}


def _upstream_name(requested: str, upstream: str | None) -> str:
    """The model name sent upstream: empty or "*" steps mean "same as requested"."""
    name = (upstream or "").strip()
    return requested if name in ("", CATCH_ALL) else name


def _header_safe(value: str) -> str:
    return value.encode("latin-1", "replace").decode("latin-1")


def _emulate_model_line(line: bytes, model: str) -> bytes:
    """Rewrite the "model" field of one SSE `data:` line to the requested name; anything else passes untouched."""
    if not line.startswith(b"data:") or b'"model"' not in line:
        return line
    try:
        obj = json.loads(line[5:])
    except ValueError:
        return line
    if not isinstance(obj, dict) or not isinstance(obj.get("model"), str) or obj["model"] == model:
        return line
    obj["model"] = model
    tail = b"\r" if line.endswith(b"\r") else b""
    return b"data: " + json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + tail


def _restrict_route(route: ModelRoute, allowed: set[int]) -> None:
    """Drop the parts of a (detached) rule that point at servers the caller may not use."""
    if route.primary_backend is not None and route.primary_backend.id not in allowed:
        route.primary_backend = None
        route.primary_backend_id = None
    if route.fallback_backend is not None and route.fallback_backend.id not in allowed:
        route.fallback_backend = None
        route.fallback_backend_id = None
    route.race_targets = [t for t in route.race_targets if t.backend is not None and t.backend.id in allowed]


SCOPE_LABELS = {
    "chat": "chat", "completions": "completions", "embeddings": "embeddings", "classify": "classification",
    "stt": "speech to text", "tts": "text to speech", "image": "image", "video": "video",
}


def pick_rule(rules: list[ModelRoute], capability: str | None) -> ModelRoute | None:
    """The rule of one name a request follows: the one whose `applies_to` names the request type (scopes of one name
    never overlap), else the one without a scope ("every other request type"). Without a request type (nothing to
    tell them apart by), the one without a scope, else the oldest. One rule with no scope: that rule, as before."""
    if capability is not None:
        for rule in rules:
            if rule.applies_to and capability in rule.applies_to:
                return rule
    for rule in rules:
        if rule.applies_to is None:
            return rule
    return rules[0] if capability is None and rules else None


def _scope(route: ModelRoute) -> str:
    """What a rule's "Applies to" covers, for errors: "text to speech", "chat / completions"."""
    return " / ".join(SCOPE_LABELS.get(c, c) for c in route.applies_to or [])


def _rule_targets(route: ModelRoute) -> list[BackendServer]:
    """The servers a rule can send a request to in its routing mode (its fallback included)."""
    if route.routing_mode == RoutingMode.PRIMARY_FALLBACK:
        targets = [route.primary_backend]
    else:
        targets = [t.backend for t in route.race_targets]
    return [b for b in [*targets, route.fallback_backend] if b is not None]


def _incapable_targets(route: ModelRoute, capability: str) -> list[BackendServer]:
    """The rule's servers when none of them serves `capability` (empty when one does, or when it has none at all)."""
    targets = _rule_targets(route)
    if any(b.supports(capability) for b in targets):
        return []
    return targets


def _restrict_capability(route: ModelRoute, capability: str) -> None:
    """Drop the fallback and members of a (detached) rule that cannot serve `capability`. An incapable primary stays
    on the rule and is skipped by `_route_primary_fallback`, so the fallback answers."""
    if route.fallback_backend is not None and not route.fallback_backend.supports(capability):
        route.fallback_backend = None
        route.fallback_backend_id = None
    kept = [t for t in route.race_targets if t.backend is None or t.backend.supports(capability)]
    if len(kept) != len(route.race_targets):
        route.race_targets = kept


def _token_count(value: Any) -> int:
    """Token counts are stored as clean non-negative integers whatever the upstream sent."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


class SseLine(NamedTuple):
    usage: dict[str, int] | None = None  # exact counts reported by the upstream
    is_delta: bool = False
    text: str = ""  # visible reply text (chat logging)
    chars: int = 0  # everything generated: content, reasoning, tool-call arguments
    usage_only: bool = False  # the trailing `choices: []` chunk that exists only to carry usage
    done: bool = False  # the closing `data: [DONE]` line


def _inspect_sse_line(line: bytes) -> SseLine:
    line = line.strip()
    if not line.startswith(b"data:"):
        return SseLine()
    data = line[5:].strip()
    if data == b"[DONE]":
        return SseLine(done=True)
    if not data:
        return SseLine()
    is_delta = b'"delta"' in data or b'"text"' in data
    try:
        obj = json.loads(data)
    except ValueError:
        return SseLine(is_delta=is_delta)
    if not isinstance(obj, dict):
        return SseLine(is_delta=is_delta)
    usage = stream_usage(obj)
    return SseLine(usage, is_delta, extract_delta_text(obj), delta_chars(obj), usage is not None and not obj.get("choices"))
