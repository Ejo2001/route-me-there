"""Dedicated inference listener (API_PORT, default 8000).

The same FastAPI application (state, database engine, router engine, event bus, background workers) is served on
two sockets. The admin listener (PORT, default 8443, HTTPS) serves everything. This wrapper is what the second
socket runs: it lets through ONLY `/v1/*`, `/api/<slug>/v1/*` and `/healthz`, answering 404 for the Web UI, the
admin/user API and WebSockets so the inference port can be exposed on a LAN or through a firewall while the
admin UI stays private. Lifespan events are swallowed here: the admin listener owns startup/shutdown.
"""
from __future__ import annotations

import json

INFERENCE_PORT_ONLY = {"detail": "Inference API port only. Admin UI is disabled on this port."}
ALLOWED_EXACT = {"/healthz"}


def inference_path_allowed(path: str, slug: str | None) -> bool:
    if path in ALLOWED_EXACT:
        return True
    if path == "/v1" or path.startswith("/v1/"):
        return True
    if slug:
        prefix = f"/api/{slug}/v1"
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False


class InferenceApp:
    def __init__(self, app):
        self.app = app  # the FastAPI application (its outermost middleware included)

    @property
    def state(self):
        return self.app.state

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        path = scope.get("path", "")
        slug = getattr(self.app.state, "gateway_slug", None)
        if scope["type"] == "websocket" or not inference_path_allowed(path, slug):
            await self._reject(scope, send)
            return
        scope = dict(scope)
        scope["rmt_inference_port"] = True
        await self.app(scope, receive, send)

    @staticmethod
    async def _lifespan(receive, send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return

    @staticmethod
    async def _reject(scope, send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps(INFERENCE_PORT_ONLY).encode("utf-8")
        await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
