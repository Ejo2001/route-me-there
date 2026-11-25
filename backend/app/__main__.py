"""Entrypoint: `python -m app` starts the dual-listener server.

* Admin listener  (PORT, default 8443, HTTPS with an auto-generated self-signed certificate): Web UI, /api/*,
  WebSockets and, unless switched off in Settings, /v1 for local testing.
* Inference listener (API_PORT, default 8000, plain HTTP unless API_TLS_ENABLED=true): ONLY /v1/*,
  /api/<slug>/v1/* and /healthz. Everything else answers 404 so the port can be exposed on a LAN safely.

Both Uvicorn servers run in one event loop and share one FastAPI app (one database engine, one router engine,
one event bus). SIGTERM / SIGINT stop both gracefully.
"""
from __future__ import annotations

import asyncio
import logging
import signal

import uvicorn

from app.core.config import Settings, ensure_data_dir, get_settings
from app.core.tls import ensure_self_signed_cert
from app.services.ports import InferenceApp

log = logging.getLogger("rmt.server")


def _ssl_kwargs(settings: Settings) -> dict:
    cert_path, key_path = ensure_self_signed_cert(settings.effective_cert_dir)
    return {"ssl_certfile": str(cert_path), "ssl_keyfile": str(key_path)}


def build_servers(settings: Settings, app=None) -> list[uvicorn.Server]:
    """One server per listener. The inference listener wraps the same app and runs with lifespan off."""
    from app.main import app as fastapi_app

    app = app or fastapi_app
    # Forwarded headers are resolved by the app itself (ProxyHeadersMiddleware, FORWARDED_ALLOW_IPS), never here.
    common = {"host": settings.host, "log_level": settings.log_level.lower(), "proxy_headers": False}
    admin = uvicorn.Config(app, port=settings.effective_port, **common, **(_ssl_kwargs(settings) if settings.tls_enabled else {}))
    servers = [uvicorn.Server(admin)]
    api_port = settings.effective_api_port
    if api_port is not None:
        api = uvicorn.Config(
            InferenceApp(app), port=api_port, lifespan="off", **common, **(_ssl_kwargs(settings) if settings.api_tls_enabled else {})
        )
        servers.append(uvicorn.Server(api))
    return servers


async def serve(servers: list[uvicorn.Server]) -> None:
    loop = asyncio.get_running_loop()

    def _stop(*_: object) -> None:
        for server in servers:
            server.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _stop)
        except (NotImplementedError, RuntimeError):  # pragma: no cover - Windows / non-main thread
            signal.signal(sig, _stop)
    await asyncio.gather(*(server._serve() for server in servers))


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ensure_data_dir(settings)
    servers = build_servers(settings)
    scheme = "https" if settings.tls_enabled else "http"
    log.info("Admin UI + management API: %s://%s:%d", scheme, settings.host, settings.effective_port)
    if settings.effective_api_port is not None:
        api_scheme = "https" if settings.api_tls_enabled else "http"
        log.info("Inference API (/v1 only): %s://%s:%d/v1", api_scheme, settings.host, settings.effective_api_port)
    else:
        log.info("Dedicated inference listener disabled; /v1 is served on the admin port")
    asyncio.run(serve(servers))


if __name__ == "__main__":
    main()
