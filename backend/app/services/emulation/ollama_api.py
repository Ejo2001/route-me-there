"""The Ollama API emulation: RMT answers like an Ollama server, so Ollama-only clients (Home Assistant's Ollama
integration, Ollama apps) use RMT's routing, fallback, Wake-on-LAN, ACLs, quotas and logging.

Sources (checked 2026-12-18): github.com/ollama/ollama v0.40.24 (`api/types.go`, `server/routes.go`,
`docs/openapi.yaml`, `docs/api/errors.mdx`, `docs/api/streaming.mdx`); docs.ollama.com/api; ollama-python 0.6.2
(`ollama/_types.py`, `ollama/_client.py`); Home Assistant 2026.12.2 `homeassistant/components/ollama/`.
"""
from __future__ import annotations

from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from app.services.emulation.config import EmulationConfig
from app.services.emulation.listeners import HttpServer


def ollama_error(status: int, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    """Ollama's error shape: `{"error": "<message>"}` with the HTTP status (docs/api/errors.mdx)."""
    return JSONResponse({"error": message}, status_code=status, headers=headers)


class AllowListCheck:
    """The allow-list again, per request (the connection was already admitted at accept): a keep-alive connection
    outliving a change of the list is refused from its next request on."""

    def __init__(self, app: Any, server: HttpServer):
        self.app = app
        self.server = server

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            client = scope.get("client")
            host = client[0] if client else None
            if not self.server.config.allows(host):
                self.server.manager.rejected(self.server.config.kind, host, "not in the allow-list")
                await ollama_error(403, "forbidden: this address may not use this emulation")(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(server: HttpServer) -> Any:
    async def root(_: Request) -> Response:
        # GET / and HEAD / (server/routes.go: c.String(http.StatusOK, "Ollama is running"))
        return PlainTextResponse("Ollama is running")

    async def not_found(_: Request, __: Exception) -> Response:
        return ollama_error(404, "not found")

    app = Starlette(routes=[Route("/", root, methods=["GET", "HEAD"])], exception_handlers={404: not_found, 405: not_found})
    return AllowListCheck(app, server)


def ollama_server(manager, config: EmulationConfig) -> HttpServer:
    return HttpServer(manager, config, build_app)
