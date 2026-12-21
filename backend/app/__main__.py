"""Entrypoint: `python -m app` starts the dual-listener server.

* Admin listener  (PORT, default 8443, HTTPS with an auto-generated self-signed certificate): Web UI, /api/*,
  WebSockets and, unless switched off in Settings, /v1 for local testing.
* Inference listener (API_PORT, default 8000, plain HTTP unless API_TLS_ENABLED=true): ONLY /v1/*,
  /api/<slug>/v1/* and /healthz. Everything else answers 404 so the port can be exposed on a LAN safely.

Both Uvicorn servers run in one event loop and share one FastAPI app (one database engine, one router engine,
one event bus). SIGTERM / SIGINT stop both gracefully. `python -m app --version` prints the version and exits.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence

import uvicorn
from pydantic import ValidationError

from app.banner import print_banner
from app.core.config import Settings, ensure_data_dir, get_settings
from app.core.net import url_host
from app.core.tls import ensure_self_signed_cert
from app.services.ports import InferenceApp
from app.version import product_line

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


def listener_urls(settings: Settings) -> tuple[str, str | None]:
    """Base URLs of the admin listener and the inference listener (None when /v1 is served on the admin port)."""
    scheme = "https" if settings.tls_enabled else "http"
    admin = f"{scheme}://{url_host(settings.host)}:{settings.effective_port}"
    if settings.effective_api_port is None:
        return admin, None
    api_scheme = "https" if settings.api_tls_enabled else "http"
    return admin, f"{api_scheme}://{url_host(settings.host)}:{settings.effective_api_port}"


def banner_lines(settings: Settings) -> list[str]:
    """The lines printed under the startup banner: the version, then the listeners."""
    admin, api = listener_urls(settings)
    inference = f"{api}/v1" if api else f"{admin}/v1 (admin port)"
    return [product_line(), f"inference  {inference}", f"admin      {admin}"]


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


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app", description="Route Me There: the admin and inference listeners.")
    parser.add_argument("--version", action="version", version=product_line())
    return parser.parse_args(list(argv))


def main(argv: Sequence[str] = ()) -> None:
    parse_args(argv)  # --version exits here, before the environment is read
    try:
        settings = get_settings()
    except ValidationError as exc:  # e.g. a placeholder RMT_SECRET_KEY: say why in one place, no traceback
        raise SystemExit(f"RMT cannot start, fix its environment first. {exc}") from None
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ensure_data_dir(settings)
    servers = build_servers(settings)
    print_banner(extra=banner_lines(settings))
    admin, api = listener_urls(settings)
    log.info("Admin UI + management API: %s", admin)
    if api is not None:
        log.info("Inference API (/v1 only): %s/v1", api)
    else:
        log.info("Dedicated inference listener disabled; /v1 is served on the admin port")
    asyncio.run(serve(servers))


if __name__ == "__main__":
    main(sys.argv[1:])
