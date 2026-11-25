"""Flow rule administration: explicit model rules (direct + fallback with offline policies) and race rules."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_permission, require_user
from app.api.schemas import RouteCreate, RouteOut, RouteTestRequest, RouteUpdate
from app.db.models import BackendServer, ModelRoute, ModelRouteRaceTarget, OfflinePolicy, RoutingMode, User, acl_allows
from app.services.router_engine import ProxyRequest, RoutingError
from app.services.translators import extract_delta_text

log = logging.getLogger("rmt.routes")

# Where reasoning models put their thinking: llama.cpp / vLLM / DeepSeek `reasoning_content`, Ollama / OpenRouter
# `reasoning`, some servers `thinking`.
REASONING_FIELDS = ("reasoning_content", "reasoning", "thinking")


def extract_reasoning_text(obj: dict) -> str:
    """Reasoning ("thought") text of one streamed chunk or one complete response, "" when there is none."""
    choices = obj.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    part = choices[0].get("delta")
    if not isinstance(part, dict):
        part = choices[0].get("message")
    if not isinstance(part, dict):
        return ""
    return "".join(part[key] for key in REASONING_FIELDS if isinstance(part.get(key), str))

# Every logged-in account may read the rules; changing them needs the `can_manage_routes` ACL (admins always have it).
router = APIRouter(prefix="/api/admin/routes", tags=["admin:routes"], dependencies=[Depends(require_user)])
manage = Depends(require_permission("can_manage_routes"))


async def _get_or_404(session: AsyncSession, route_id: int) -> ModelRoute:
    route = await session.get(ModelRoute, route_id)
    if route is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Route not found")
    return route


async def _validate(session: AsyncSession, body: RouteCreate | RouteUpdate) -> None:
    ids = {t.backend_id for t in body.race_targets}
    if body.primary_backend_id is not None:
        ids.add(body.primary_backend_id)
    if body.fallback_backend_id is not None:
        ids.add(body.fallback_backend_id)
    backends: dict[int, BackendServer] = {}
    if ids:
        rows = (await session.execute(select(BackendServer).where(BackendServer.id.in_(ids)))).scalars().all()
        backends = {b.id: b for b in rows}
        missing = sorted(ids - set(backends))
        if missing:
            raise HTTPException(status_code=422, detail=f"Unknown backend id(s): {', '.join(str(m) for m in missing)}")
    if body.offline_policy == OfflinePolicy.WAKE_ON_DEMAND:
        if body.routing_mode == RoutingMode.PRIMARY_FALLBACK:
            primary = backends.get(body.primary_backend_id) if body.primary_backend_id is not None else None
            if primary is None or not primary.wol_enabled:
                raise HTTPException(
                    status_code=422,
                    detail="WAKE_ON_DEMAND requires a primary backend with Wake-on-LAN enabled",
                )
        elif not any(backends[t.backend_id].wol_enabled for t in body.race_targets):
            raise HTTPException(status_code=422, detail="WAKE_ON_DEMAND requires at least one race target with Wake-on-LAN enabled")
    if body.fallback_wake_if_sleeping and body.fallback_backend_id is not None:
        fb = backends.get(body.fallback_backend_id)
        if fb is None or not fb.wol_enabled:
            raise HTTPException(status_code=422, detail="fallback_wake_if_sleeping requires a fallback backend with Wake-on-LAN enabled")
    for target in body.race_targets:
        if target.wake_if_sleeping and not backends[target.backend_id].wol_enabled:
            raise HTTPException(status_code=422, detail=f"wake_if_sleeping requires Wake-on-LAN on {backends[target.backend_id].name}")


def _apply(route: ModelRoute, body: RouteCreate | RouteUpdate) -> None:
    route.public_model_name = body.public_model_name
    route.routing_mode = body.routing_mode
    route.primary_backend_id = body.primary_backend_id
    route.primary_upstream_model = body.primary_upstream_model
    route.fallback_backend_id = body.fallback_backend_id
    route.fallback_upstream_model = body.fallback_upstream_model
    route.offline_policy = body.offline_policy
    route.fallback_wake_primary = body.fallback_wake_primary
    route.fallback_wake_if_sleeping = body.fallback_wake_if_sleeping
    route.is_enabled = body.is_enabled
    route.workspace = body.workspace
    route.race_strategy = body.race_strategy
    route.timeout_seconds = body.timeout_seconds
    route.balanced_models = []  # legacy model-list balancer, no longer used
    # Keep the row of a server that stays in the race: replacing it would insert the same (route, backend) pair
    # before the old row is deleted and trip the unique constraint.
    existing = {t.backend_id: t for t in route.race_targets}
    targets = []
    for t in body.race_targets:
        target = existing.get(t.backend_id) or ModelRouteRaceTarget(backend_id=t.backend_id)
        target.upstream_model_name = t.upstream_model_name
        target.priority_weight = t.priority_weight
        target.wake_if_sleeping = t.wake_if_sleeping
        targets.append(target)
    route.race_targets = targets


async def _reload(session: AsyncSession, route_id: int) -> ModelRoute:
    session.expire_all()
    route = await session.get(ModelRoute, route_id, populate_existing=True)
    assert route is not None
    return route


@router.get("", response_model=list[RouteOut])
async def list_routes(session: AsyncSession = Depends(get_db)):
    rows = (await session.execute(select(ModelRoute).order_by(ModelRoute.id))).scalars().unique().all()
    return [RouteOut.from_model(r) for r in rows]


@router.post("", response_model=RouteOut, status_code=status.HTTP_201_CREATED, dependencies=[manage])
async def create_route(body: RouteCreate, session: AsyncSession = Depends(get_db)):
    await _validate(session, body)
    route = ModelRoute()
    _apply(route, body)
    session.add(route)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="public_model_name already exists")
    return RouteOut.from_model(await _reload(session, route.id))


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")


async def _draft_route(request: Request, body: RouteCreate) -> ModelRoute:
    """A detached, never stored ModelRoute built from an unsaved canvas draft, with its servers loaded."""
    async with request.app.state.db.session_factory() as session:
        await _validate(session, body)
        ids = {t.backend_id for t in body.race_targets} | {i for i in (body.primary_backend_id, body.fallback_backend_id) if i is not None}
        rows = (await session.execute(select(BackendServer).where(BackendServer.id.in_(ids)))).scalars().all() if ids else []
        session.expunge_all()
    backends = {b.id: b for b in rows}
    route = ModelRoute()
    _apply(route, body)
    route.primary_backend = backends.get(body.primary_backend_id) if body.primary_backend_id is not None else None
    route.fallback_backend = backends.get(body.fallback_backend_id) if body.fallback_backend_id is not None else None
    for target in route.race_targets:
        target.backend = backends[target.backend_id]
    return route


def _test_backend_ids(user: User) -> set[int] | None:
    if user.is_admin or acl_allows(user.allowed_backends, "*"):
        return None
    return {int(v) for v in user.allowed_backends or [] if str(v).isdigit()}


# How long the simulator waits for the engine's closing REQUEST_COMPLETED event once the response has ended.
TEST_SETTLE_SECONDS = 1.0


@router.post("/test")
async def test_route(body: RouteTestRequest, request: Request, user: User = Depends(require_user)):
    """Live flow simulator: sends one real streamed chat request through the routing engine as the logged-in
    account (its model / server ACLs apply and the request is logged like any other) and streams back, as SSE,
    `route` events (every engine event of this request: ROUTE_DECISION, FALLBACK, WAKING, STREAM_STARTED, ...),
    `delta` events (answer text), `reasoning` events (thinking of reasoning models) and one final `result` event with server, upstream model, status, latency
    and the prompt / completion / total token counts.

    With `route` (an unsaved draft wired to the Test Request block) the request follows that rule instead of the
    saved ones; nothing is stored. Trying out a draft needs the same permission as saving it."""
    if not user.model_allowed(body.model):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"The model '{body.model}' is not permitted for your account.")
    draft: ModelRoute | None = None
    if body.route is not None:
        if not (user.is_admin or user.can_manage_routes):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Testing an unsaved rule needs the Manage Model Routes permission.")
        draft = await _draft_route(request, body.route)
    engine = request.app.state.router_engine
    payload: dict = {"model": body.model, "messages": [{"role": "user", "content": body.prompt}], "stream": True}
    if body.max_tokens is not None:
        payload["max_tokens"] = body.max_tokens  # unset by default: the model writes its whole answer
    proxy = ProxyRequest(
        endpoint="chat",
        payload=payload,
        stream=True,
        request_id=uuid.uuid4().hex,
        api_key_name="Test Request",
        user_id=user.id,
        username=user.username,
        allowed_backend_ids=_test_backend_ids(user),
        client_ip=request.client.host if request.client else None,
        route_override=draft,
    )
    subscription = request.app.state.event_bus.subscribe()
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()
    result: dict = {"request_id": proxy.request_id, "requested_model": body.model, "status_code": None}
    failure: dict = {}
    started = time.perf_counter()

    async def pump_events() -> None:
        async for event in subscription:
            if event.get("request_id") != proxy.request_id:
                continue
            await queue.put(("route", event))
            if event.get("type") == "REQUEST_COMPLETED":
                for field in ("backend", "backend_id", "upstream_model", "routing_mode", "fallback_used", "status_code", "ttft_ms", "duration_ms", "prompt_tokens", "completion_tokens", "total_tokens"):
                    result[field] = event.get(field)
                return

    async def run_request() -> None:
        try:
            routed = await engine.handle(proxy)
        except RoutingError as exc:
            failure.update(status_code=exc.status_code, error=exc.message)
            return
        result.update(status_code=routed.status_code, backend=routed.headers.get("X-RMT-Routed-Backend"), upstream_model=routed.headers.get("X-RMT-Upstream-Model"))
        buffer = b""
        async for chunk in routed.body_iter:
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                line = line.strip()
                if not line.startswith(b"data:") or line[5:].strip() in (b"", b"[DONE]"):
                    continue
                try:
                    obj = json.loads(line[5:])
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("error"):
                    result["error"] = str((obj["error"] or {}).get("message") if isinstance(obj["error"], dict) else obj["error"])
                if not isinstance(obj, dict):
                    continue
                thought = extract_reasoning_text(obj)
                if thought:
                    await queue.put(("reasoning", {"text": thought}))
                text = extract_delta_text(obj)
                if text:
                    await queue.put(("delta", {"text": text}))

    async def drive() -> None:
        events_task = asyncio.create_task(pump_events())
        try:
            await run_request()
            # The engine publishes REQUEST_COMPLETED before the body ends / the error is raised, so this is
            # normally immediate (requests rejected before routing, e.g. unknown model, publish nothing).
            await asyncio.wait_for(asyncio.shield(events_task), timeout=0.2 if failure else TEST_SETTLE_SECONDS)
        except asyncio.TimeoutError:
            pass
        except Exception:  # the simulator must always answer with a result, but internals stay in the server log
            log.exception("Test request %s failed", proxy.request_id)
            failure.update(status_code=500, error="Internal error while running the test request (see the gateway log)")
        finally:
            events_task.cancel()
            subscription.close()
            result.update(failure)
            if result.get("backend") == "none":
                result["backend"] = None
            result.setdefault("duration_ms", round((time.perf_counter() - started) * 1000.0, 2))
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(drive())
        try:
            while (item := await queue.get()) is not None:
                yield _sse(*item)
            yield _sse("result", result)
        finally:
            task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/{route_id}", response_model=RouteOut)
async def get_route(route_id: int, session: AsyncSession = Depends(get_db)):
    return RouteOut.from_model(await _get_or_404(session, route_id))


@router.put("/{route_id}", response_model=RouteOut, dependencies=[manage])
async def update_route(route_id: int, body: RouteUpdate, session: AsyncSession = Depends(get_db)):
    route = await _get_or_404(session, route_id)
    await _validate(session, body)
    _apply(route, body)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="public_model_name already exists")
    return RouteOut.from_model(await _reload(session, route.id))


@router.delete("/{route_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[manage])
async def delete_route(route_id: int, session: AsyncSession = Depends(get_db)):
    route = await _get_or_404(session, route_id)
    await session.delete(route)
    await session.commit()
    return None
