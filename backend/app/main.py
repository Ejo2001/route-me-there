"""FastAPI application factory, lifespan management and static UI serving."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api import about, admin_backends, admin_emulations, admin_gateway, admin_keys, admin_routes, admin_users, auth, kiosk
from app.api.auth import LoginRateLimiter
from app.api.deps import count_users
from app.core.config import Settings, ensure_data_dir, get_settings, load_persisted_db_config
from app.core.security import SecretBox, hash_password, load_or_create_secret_key, setup_code
from app.db.models import User, UserRole
from app.db.session import Database
from app.services.alias import EndpointAliasMiddleware
from app.services.avatars import ensure_avatars_dir, mount_avatars
from app.services.gateway_state import GatewayRuntime
from app.version import get_version

log = logging.getLogger("rmt")

DOCS_URL = "/api/docs"
SWAGGER_UI_DIR = Path(__file__).parent / "vendor" / "swagger-ui"


async def bootstrap_admin(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    if not (settings.rmt_admin_user and settings.rmt_admin_password):
        return
    async with app.state.db.session_factory() as session:
        if await count_users(session) > 0:
            return
        existing = (
            await session.execute(select(User).where(User.username == settings.rmt_admin_user))
        ).scalar_one_or_none()
        if existing is None:
            session.add(User(username=settings.rmt_admin_user, password_hash=hash_password(settings.rmt_admin_password), role=UserRole.ADMIN))
            await session.commit()
            log.info("Bootstrapped admin user '%s' from environment", settings.rmt_admin_user)


async def announce_setup_code(app: FastAPI) -> None:
    """While no account exists, log the code the setup wizard asks for (api/auth._require_setup_code)."""
    async with app.state.db.session_factory() as session:
        if await count_users(session) > 0:
            return
    log.warning("No admin account yet: open the web UI and enter the setup code %s to create it", setup_code(app.state.secret))


def create_app(settings: Settings | None = None, http_transport=None, disable_health_loop: bool = False) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ensure_data_dir(settings)
        ensure_avatars_dir(settings)
        app.state.settings = settings
        app.state.secret = load_or_create_secret_key(settings.secret_key_file, settings.rmt_secret_key)
        app.state.secret_box = SecretBox(app.state.secret)
        app.state.login_limiter = LoginRateLimiter(settings.login_max_failures_per_minute)
        app.state.kiosk_limiter = LoginRateLimiter(settings.login_max_failures_per_minute)
        # The wizard may have chosen PostgreSQL/MySQL: db_config.json (encrypted with the app secret) wins over
        # the default SQLite file unless DATABASE_URL is forced through the environment.
        load_persisted_db_config(settings, app.state.secret_box.decrypt)
        app.state.db = Database(settings.effective_database_url)
        await app.state.db.init_schema()
        await bootstrap_admin(app)
        await announce_setup_code(app)
        await _start_services(app)
        try:
            yield
        finally:
            await _stop_services(app)
            await app.state.db.dispose()

    # The version comes from backend/pyproject.toml (app/version.py); Swagger UI shows it next to the title.
    app = FastAPI(title="RMT - Route Me There", version=get_version(), lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.http_transport = http_transport
    app.state.disable_health_loop = disable_health_loop

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.include_router(about.router)
    app.include_router(auth.router)
    app.include_router(admin_backends.router)
    app.include_router(admin_routes.router)
    app.include_router(admin_keys.router)
    app.include_router(admin_gateway.router)
    app.include_router(admin_emulations.router)
    app.include_router(admin_users.router)
    app.include_router(kiosk.router)
    app.include_router(kiosk.auth_router)
    _include_service_routers(app)
    _quiet_aborted_media_streams()
    _mount_api_docs(app)
    mount_avatars(app, settings)  # before the SPA fallback's catch-all route
    _mount_frontend(app, settings)
    app.state.gateway_slug = None
    app.state.gateway = GatewayRuntime()
    # Outermost ASGI layer: rewrites /api/<slug>/v1/* to /v1/* before routing (slug set in gateway settings).
    app.add_middleware(EndpointAliasMiddleware, state=app.state)
    # Outside even that: request.client is the X-Forwarded-For client only when the peer is a trusted proxy
    # (FORWARDED_ALLOW_IPS); a header sent by anyone else is ignored.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.forwarded_allow_ips)
    return app


def _mount_api_docs(app: FastAPI) -> None:
    """Swagger UI at /api/docs from the bundled copy in app/vendor/swagger-ui (works offline / air-gapped).

    FastAPI's built-in page (`docs_url`) loads its JS, CSS and favicon from cdn.jsdelivr.net and fastapi.tiangolo.com.
    The paths stay what FastAPI served: /api/docs and the OAuth2 redirect.
    """
    static = f"{DOCS_URL}/static"
    app.mount(static, StaticFiles(directory=str(SWAGGER_UI_DIR)), name="swagger-ui")

    async def swagger_ui(request: Request) -> HTMLResponse:
        root = request.scope.get("root_path", "").rstrip("/")
        return get_swagger_ui_html(
            openapi_url=f"{root}{app.openapi_url}",
            title=f"{app.title} v{app.version} - Swagger UI",
            swagger_js_url=f"{root}{static}/swagger-ui-bundle.js",
            swagger_css_url=f"{root}{static}/swagger-ui.css",
            swagger_favicon_url=f"{root}{static}/favicon-32x32.png",
            oauth2_redirect_url=f"{root}{app.swagger_ui_oauth2_redirect_url}",
            # Swagger UI's default validatorUrl sends the spec URL to validator.swagger.io
            swagger_ui_parameters={"validatorUrl": "none"},
        )

    async def swagger_ui_redirect(_: Request) -> HTMLResponse:
        return get_swagger_ui_oauth2_redirect_html()

    app.add_route(DOCS_URL, swagger_ui, include_in_schema=False)
    app.add_route(app.swagger_ui_oauth2_redirect_url, swagger_ui_redirect, include_in_schema=False)


# --- hooks filled in by later phases ------------------------------------
async def _start_services(app: FastAPI) -> None:
    from app.services.bootstrap import start_services

    await start_services(app)


async def _stop_services(app: FastAPI) -> None:
    from app.services.bootstrap import stop_services

    await stop_services(app)


def _include_service_routers(app: FastAPI) -> None:
    from app.services.bootstrap import include_routers

    include_routers(app)


def _quiet_aborted_media_streams() -> None:
    from app.services.bootstrap import quiet_aborted_media_streams

    quiet_aborted_media_streams()


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    from app.services.bootstrap import mount_frontend

    mount_frontend(app, settings)


app = create_app()
