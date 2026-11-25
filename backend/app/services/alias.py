"""Outermost ASGI layer for the shared FastAPI app.

* `/api/<slug>/v1/*` is served exactly like `/v1/*` when the admin named the endpoint alias.
* When "Allow /v1 on the admin port" is switched off, inference paths are refused on the admin listener and are
  only reachable through the dedicated inference port (see app.services.ports.InferenceApp, which tags scopes).
"""
from __future__ import annotations

import json
from urllib.parse import quote

ADMIN_PORT_V1_DISABLED = {"detail": "The inference API is disabled on the admin port. Use the dedicated API port."}


def is_inference_path(path: str) -> bool:
    return path == "/v1" or path.startswith("/v1/")


class EndpointAliasMiddleware:
    def __init__(self, app, state):
        self.app = app
        self.state = state  # FastAPI app.state; `gateway_slug` / `gateway` are kept current by the settings API

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            slug = getattr(self.state, "gateway_slug", None)
            path = scope.get("path", "")
            if slug:
                prefix = f"/api/{slug}/v1"
                if path == prefix or path.startswith(prefix + "/"):
                    new_path = "/v1" + path[len(prefix):]
                    scope = dict(scope)
                    scope["path"] = new_path
                    scope["raw_path"] = quote(new_path).encode("ascii")
                    scope["rmt_alias"] = slug
                    path = new_path
            if scope["type"] == "http" and is_inference_path(path) and not scope.get("rmt_inference_port"):
                gateway = getattr(self.state, "gateway", None)
                settings = getattr(self.state, "settings", None)
                # Without a dedicated inference listener the admin port is the only place /v1 can answer.
                dedicated = settings is None or settings.effective_api_port is not None
                if dedicated and gateway is not None and not gateway.allow_v1_on_admin_port:
                    await _json_404(send, ADMIN_PORT_V1_DISABLED)
                    return
        await self.app(scope, receive, send)


async def _json_404(send, payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
