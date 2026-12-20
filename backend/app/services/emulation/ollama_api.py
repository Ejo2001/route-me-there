"""The Ollama API emulation: RMT answers like an Ollama server, so Ollama-only clients (Home Assistant's Ollama
integration, Ollama apps) use RMT's routing, fallback, Wake-on-LAN, ACLs, quotas and logging. Every request is a
normal `RouterEngine.handle` request (rules per request type, Advanced Settings, races, ...), tagged source "ollama".

Sources (checked 2026-12-18): github.com/ollama/ollama v0.40.24 (`api/types.go`, `server/routes.go` routes
L2438-2496, `docs/openapi.yaml`, `docs/api/errors.mdx`, `docs/api/streaming.mdx`); docs.ollama.com/api;
ollama-python 0.6.2 (`ollama/_types.py`, `ollama/_client.py`); Home Assistant 2026.12.2
`homeassistant/components/ollama/` (`config_flow.py` L278-333: the model must be listed exactly, else it pulls).

| Ollama                                   | RMT                                                                   |
|------------------------------------------|-----------------------------------------------------------------------|
| GET/HEAD /, /api/version                 | "Ollama is running" / {"version": OLLAMA_API_VERSION} (no key needed) |
| GET/HEAD /api/tags                       | models the caller may use for chat / completions / embeddings          |
| POST /api/show, GET /api/ps              | a minimal valid model card; no loaded models                           |
| POST /api/chat, /api/generate            | endpoint chat (generate with raw or suffix: completions)              |
| POST /api/embed, /api/embeddings         | endpoint embeddings                                                    |
| POST /api/pull of a model the caller has | Ollama's answer for a model already present; anything else: 501        |
| push, create, copy, delete, blobs        | 501 with an Ollama-shaped error, never a silent success               |
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

from app.api.v1_proxy import ClientIdentity, _route_while_connected
from app.services.emulation import ollama_codec as codec
from app.services.emulation.access import EmulationRefused, bearer_token, identity_for, log_ref, visible_models
from app.services.emulation.config import EmulationConfig
from app.services.emulation.listeners import HttpServer
from app.services.router_engine import ProxyRequest, RoutingError

SOURCE = "ollama"
TEXT_CAPABILITIES = {"chat", "completions", "embeddings"}
CLIENT_GONE = 499


def ollama_error(status: int, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    """Ollama's error shape: `{"error": "<message>"}` with the HTTP status (docs/api/errors.mdx)."""
    return JSONResponse({"error": message}, status_code=status, headers=headers)


def not_available(what: str) -> JSONResponse:
    return ollama_error(501, f"Route Me There emulates Ollama: models are managed in RMT, '{what}' is not available.")


class Refusal(Exception):
    def __init__(self, response: Response):
        self.response = response


class AllowListCheck:
    """The allow-list again, per request (the connection was already admitted at accept). A change of the list closes
    the refused peers' connections at once (`HttpServer.configure`); this catches a request racing that close."""

    def __init__(self, app: Any, server: HttpServer):
        self.app = app
        self.server = server

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            client = scope.get("client")
            host = client[0] if client else None
            if not self.server.config.allows(host):
                self.server.manager.rejected(self.server.config.kind, host, "not in the allow-list", code="not_allowed")
                await ollama_error(403, "forbidden: this address may not use this emulation")(scope, receive, send)
                return
        await self.app(scope, receive, send)


class OllamaApi:
    def __init__(self, server: HttpServer):
        self.server = server

    @property
    def config(self) -> EmulationConfig:
        return self.server.config

    @property
    def state(self):
        return self.server.manager.state

    # ------------------------------------------------------------------ plumbing
    async def body(self, request: Request) -> dict[str, Any]:
        limit = int(self.config.options.max_body_mb) * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise Refusal(ollama_error(413, f"request body too large (the limit is {self.config.options.max_body_mb} MB)"))
        raw = bytearray()
        try:
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > limit:
                    raise Refusal(ollama_error(413, f"request body too large (the limit is {self.config.options.max_body_mb} MB)"))
        except ClientDisconnect:
            raise Refusal(Response(status_code=CLIENT_GONE)) from None
        if not raw.strip():
            raise Refusal(ollama_error(400, "missing request body"))
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise Refusal(ollama_error(400, "invalid JSON in the request body")) from None
        if not isinstance(body, dict):
            raise Refusal(ollama_error(400, "the request body must be a JSON object"))
        return body

    def client_ip(self, request: Request) -> str | None:
        # The TCP peer, never X-Forwarded-For (see listeners.py).
        return request.client.host[:64] if request.client and request.client.host else None

    async def identity(self, request: Request, count_use: bool) -> ClientIdentity:
        """Who the request runs as. A use is counted only with `count_use`; without it, the check `build_app` made
        from the headers before the body was read is reused."""
        checked = getattr(request.state, "identity", None)
        if checked is not None and not count_use:
            return checked
        try:
            return await identity_for(self.state, self.config, bearer_token(request.headers.get("authorization")), self.client_ip(request), count_use)
        except EmulationRefused as exc:
            self.server.manager.refused_request(self.config.kind, self.client_ip(request), exc.status, exc.code, exc.detail, exc.ref)
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
            raise Refusal(ollama_error(exc.status, exc.message, headers)) from None

    async def visible(self, identity: ClientIdentity, capabilities: set[str]) -> dict[str, dict[str, Any]]:
        return await visible_models(self.state, identity, capabilities)

    async def model_for(self, identity: ClientIdentity, requested: Any, capabilities: set[str], status: int = 404) -> str:
        if not isinstance(requested, str) or not requested.strip():
            raise Refusal(ollama_error(400, "model is required"))
        requested = requested.strip()
        resolved = codec.resolve_model(requested, set(await self.visible(identity, capabilities)))
        if resolved is None:
            if not identity.model_allowed(requested):
                self.refused(identity, 403, "model_not_permitted", f"model '{requested[:100]}' is not in the allowed models of {_who(identity)}")
                raise Refusal(ollama_error(403, f"model '{requested}' is not permitted for this client. Contact admin to request access."))
            raise Refusal(ollama_error(status, f"model '{requested}' not found"))
        return resolved

    def refused(self, identity: ClientIdentity, status: int, code: str, reason: str) -> None:
        """A refusal for the card (the admin's view): what was refused and why, never a key."""
        self.server.manager.refused_request(self.config.kind, identity.client_ip, status, code, reason, log_ref(identity))

    def proxy_request(self, identity: ClientIdentity, mapped: codec.Mapped) -> ProxyRequest:
        return ProxyRequest(
            endpoint=mapped.endpoint, payload=mapped.payload, stream=mapped.stream, api_key_id=identity.api_key_id,
            request_id=uuid.uuid4().hex, api_key_name=identity.api_key_name, user_id=identity.user_id, username=identity.username,
            allowed_backend_ids=identity.allowed_backend_ids, client_ip=identity.client_ip, source=SOURCE, thinking=mapped.thinking,
            soft_params=mapped.soft,
        )

    async def route(self, request: Request, proxy_request: ProxyRequest):
        try:
            routed = await _route_while_connected(request, proxy_request, self.state.router_engine)
        except RoutingError as exc:
            message = exc.message
            if exc.status_code == 404 and exc.code in ("model_not_found", "model_not_routed"):
                message = f"model '{proxy_request.payload.get('model')}' not found"
            raise Refusal(ollama_error(exc.status_code, message)) from None
        if routed is None:
            raise Refusal(Response(status_code=CLIENT_GONE))
        return routed

    # ------------------------------------------------------------------ endpoints
    async def root(self, _: Request) -> Response:
        # GET / and HEAD / (server/routes.go: c.String(http.StatusOK, "Ollama is running"))
        return PlainTextResponse("Ollama is running")

    async def version(self, _: Request) -> Response:
        return JSONResponse({"version": codec.OLLAMA_API_VERSION})

    async def tags(self, request: Request) -> Response:
        identity = await self.identity(request, count_use=False)
        return JSONResponse({"models": tag_listing(await self.visible(identity, TEXT_CAPABILITIES))})

    async def show(self, request: Request) -> Response:
        body = await self.body(request)
        identity = await self.identity(request, count_use=False)
        name = await self.model_for(identity, body.get("model") or body.get("name"), TEXT_CAPABILITIES)  # 404, like writeShowError (server/show_manifest.go, v0.40.24)
        model = (await self.visible(identity, TEXT_CAPABILITIES))[name]
        entry = codec.tag_entry(name, model["created"])
        return JSONResponse({
            "modelfile": f"# {entry['name']} is served by Route Me There\n", "parameters": "", "template": "",
            "details": codec.details(), "model_info": {}, "capabilities": codec.show_capabilities(model["capabilities"]),
            "modified_at": entry["modified_at"],
        })

    async def ps(self, request: Request) -> Response:
        await self.identity(request, count_use=False)
        return JSONResponse({"models": []})  # RMT holds no model in memory; its servers do

    async def pull(self, request: Request) -> Response:
        body = await self.body(request)
        identity = await self.identity(request, count_use=False)
        requested = body.get("model") or body.get("name")
        try:
            name = await self.model_for(identity, requested, TEXT_CAPABILITIES)
        except Refusal as refusal:
            if refusal.response.status_code in (400, 403):
                raise
            self.refused(identity, 501, "model_not_offered", f"a download of model '{str(requested)[:100]}', which RMT does not offer to {_who(identity)}: pick a listed model")
            return ollama_error(501, f"Route Me There emulates Ollama: '{requested}' is not available to this client; models are managed in RMT. Pick one from /api/tags.")
        progress = codec.pull_progress(name)
        if body.get("stream") is False:
            return JSONResponse(progress[-1])
        return Response(b"".join(codec.line(p) for p in progress), media_type=codec.NDJSON)

    async def chat(self, request: Request) -> Response:
        return await self._generate(request, generate=False)

    async def generate(self, request: Request) -> Response:
        return await self._generate(request, generate=True)

    async def _generate(self, request: Request, generate: bool) -> Response:
        body = await self.body(request)
        if not isinstance(body.get("model"), str) or not body["model"].strip():
            return ollama_error(400, "model is required")
        requested = body["model"].strip()
        empty = not body.get("prompt") if generate else not body.get("messages")
        if empty:
            # An empty prompt / message list loads the model (keep_alive 0: unloads it) and routes nothing.
            identity = await self.identity(request, count_use=False)
            await self.model_for(identity, requested, {"completions", "chat"} if generate else {"chat"})
            reason = "unload" if body.get("keep_alive") in (0, "0", "0s") else "load"
            answer: dict[str, Any] = {"model": requested, "created_at": codec.created_at()}
            answer.update({"response": ""} if generate else {"message": {"role": "assistant", "content": ""}})
            return JSONResponse({**answer, "done": True, "done_reason": reason})
        identity = await self.identity(request, count_use=True)
        try:
            preview = codec.map_generate(body, requested) if generate else codec.map_chat(body, requested)
        except codec.OllamaBadRequest as exc:
            return ollama_error(400, str(exc))
        name = await self.model_for(identity, requested, {preview.endpoint})
        preview.payload["model"] = name
        started = time.perf_counter()
        proxy_request = self.proxy_request(identity, preview)
        routed = await self.route(request, proxy_request)
        headers = {"X-RMT-Request-Id": proxy_request.request_id}
        if routed.body_iter is None:
            if routed.status_code >= 400:
                return ollama_error(routed.status_code, _error_text(routed.json_body))
            ttft = _ttft(routed.headers)
            prompt = codec.estimate_prompt_tokens(preview.endpoint, preview.payload)
            return JSONResponse(codec.openai_to_chat(routed.json_body or {}, requested, generate, started, ttft, prompt), headers=headers)
        writer = codec.NdjsonWriter(requested, generate, started, preview.payload, preview.endpoint)
        return StreamingResponse(_ndjson(routed.body_iter, writer), media_type=codec.NDJSON, headers=headers)

    async def embed(self, request: Request) -> Response:
        body = await self.body(request)
        if not isinstance(body.get("model"), str) or not body["model"].strip():
            return ollama_error(400, "model is required")
        try:
            inputs = codec.embed_inputs(body.get("input"))
        except codec.OllamaBadRequest as exc:
            return ollama_error(400, str(exc))
        return await self._embed(request, body, inputs, legacy=False)

    async def embeddings(self, request: Request) -> Response:
        body = await self.body(request)
        if not isinstance(body.get("model"), str) or not body["model"].strip():
            return ollama_error(400, "model is required")
        prompt = body.get("prompt")
        if prompt is not None and not isinstance(prompt, str):
            return ollama_error(400, "prompt must be a string")
        return await self._embed(request, body, [prompt] if prompt else [], legacy=True)

    async def _embed(self, request: Request, body: dict[str, Any], inputs: list[str], legacy: bool) -> Response:
        requested = body["model"].strip()
        started = time.perf_counter()
        if not inputs:  # Ollama loads the model and answers nothing
            identity = await self.identity(request, count_use=False)
            await self.model_for(identity, requested, {"embeddings"})
            return JSONResponse({"embedding": []} if legacy else {"model": requested, "embeddings": []})
        identity = await self.identity(request, count_use=True)
        name = await self.model_for(identity, requested, {"embeddings"})
        try:
            mapped = codec.map_embed(body, name, inputs)
        except codec.OllamaBadRequest as exc:
            return ollama_error(400, str(exc))
        proxy_request = self.proxy_request(identity, mapped)
        routed = await self.route(request, proxy_request)
        if routed.status_code >= 400 or routed.json_body is None:
            return ollama_error(routed.status_code if routed.status_code >= 400 else 502, _error_text(routed.json_body))
        answer = codec.openai_to_embed(routed.json_body, requested, started)
        headers = {"X-RMT-Request-Id": proxy_request.request_id}
        if legacy:
            return JSONResponse({"embedding": answer["embeddings"][0] if answer["embeddings"] else []}, headers=headers)
        return JSONResponse(answer, headers=headers)

    async def management(self, request: Request) -> Response:
        what = request.url.path.removeprefix("/api/").split("/", 1)[0] or "this"
        return not_available(what)


async def _ndjson(body_iter, writer: codec.NdjsonWriter):
    iterator = body_iter.__aiter__()
    try:
        async for chunk in iterator:
            for out in writer.feed(chunk):
                yield out
        for out in writer.finish():
            yield out
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()
        await body_iter.close()


def tag_listing(models: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """/api/tags entries of visible models, by name."""
    listed: dict[str, dict[str, Any]] = {}
    for name, model in sorted(models.items()):
        entry = codec.tag_entry(name, model["created"])
        # `x` and `x:latest` both exist: one entry, the exact `x:latest` (which is what resolve_model routes)
        if entry["name"] not in listed or name == entry["name"]:
            listed[entry["name"]] = entry
    return list(listed.values())


async def advertised(state, identity: ClientIdentity) -> dict[str, list[str]]:
    """What a client with this identity can chat with, named as /api/tags lists it (the Settings card's preview of
    Home Assistant's model list; Home Assistant adds suggestions of its own that RMT does not serve)."""
    return {"chat": [entry["name"] for entry in tag_listing(await visible_models(state, identity, {"chat"}))]}


def _who(identity: ClientIdentity) -> str:
    """The caller, for the admin's card only (a client is never told whose account the service runs as)."""
    if identity.api_key is not None:
        return f"the API key '{identity.api_key_name}'"
    return f"the user '{identity.username}'" if identity.user is not None else "this client"


def _ttft(headers: dict[str, str]) -> float | None:
    try:
        return float(headers.get("X-RMT-TTFT-Ms", ""))
    except ValueError:
        return None


def _error_text(body: Any) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str):
            return error
    return "upstream error"


def build_app(server: HttpServer) -> Any:
    api = OllamaApi(server)

    def endpoint(handler, reads_body: bool = False):
        async def run(request: Request) -> Response:
            try:
                if reads_body:
                    # The key (or the acting identity) from the headers first: a caller RMT would refuse never gets
                    # its body read or parsed. Nothing is counted here; the handler counts the use once it is known.
                    request.state.identity = await api.identity(request, count_use=False)
                return await handler(request)
            except Refusal as refusal:
                return refusal.response

        return run

    async def not_found(request: Request, _: Exception) -> Response:
        if request.url.path.startswith("/v1/"):
            return ollama_error(404, "not found (OpenAI clients use RMT's inference port)")
        return ollama_error(404, "not found")

    routes = [
        Route("/", endpoint(api.root), methods=["GET", "HEAD"]),
        Route("/api/version", endpoint(api.version), methods=["GET", "HEAD"]),
        Route("/api/tags", endpoint(api.tags), methods=["GET", "HEAD"]),
        Route("/api/show", endpoint(api.show, reads_body=True), methods=["POST"]),
        Route("/api/ps", endpoint(api.ps), methods=["GET"]),
        Route("/api/chat", endpoint(api.chat, reads_body=True), methods=["POST"]),
        Route("/api/generate", endpoint(api.generate, reads_body=True), methods=["POST"]),
        Route("/api/embed", endpoint(api.embed, reads_body=True), methods=["POST"]),
        Route("/api/embeddings", endpoint(api.embeddings, reads_body=True), methods=["POST"]),
        Route("/api/pull", endpoint(api.pull, reads_body=True), methods=["POST"]),
        Route("/api/push", endpoint(api.management), methods=["POST"]),
        Route("/api/create", endpoint(api.management), methods=["POST"]),
        Route("/api/copy", endpoint(api.management), methods=["POST"]),
        Route("/api/delete", endpoint(api.management), methods=["DELETE"]),
        Route("/api/blobs/{digest}", endpoint(api.management), methods=["HEAD", "POST"]),
    ]
    app = Starlette(routes=routes, exception_handlers={404: not_found, 405: not_found})
    return AllowListCheck(app, server)


def ollama_server(manager, config: EmulationConfig) -> HttpServer:
    return HttpServer(manager, config, build_app)
