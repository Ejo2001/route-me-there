"""Admin authentication: login, logout, session introspection and first-run setup."""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import count_users, get_current_user, get_db, require_user
from app.api.schemas import (
    DatabaseConfig,
    DatabaseTestResult,
    LoginRequest,
    MessageOut,
    PasswordChange,
    SetupRequest,
    SetupStatus,
    UserOut,
)
from app.core.config import Settings, save_persisted_db_config
from app.core.security import create_session_token, hash_password_async, setup_code_matches, verify_password_async
from app.db.models import GatewaySettings, User, UserRole, identity_ref, utcnow
from app.db.session import Database, probe_database
from app.db.urls import DatabaseUrlError, build_database_url, engine_of, ensure_sqlite_inside, redact_database_url
from app.services.avatars import clear_avatar, replace_avatar

router = APIRouter(prefix="/api/auth", tags=["auth"])

# The setup wizard's endpoints need the code RMT prints in its log while no account exists (security.setup_code).
SETUP_CODE_HEADER = "X-RMT-Setup-Code"
SETUP_CODE_REQUIRED = (
    "Enter the setup code from the RMT log: it is printed at start-up while no admin account exists "
    "(docker logs rmt, kubectl logs deploy/rmt -n rmt)."
)


class LoginRateLimiter:
    """Sliding-window limiter for login attempts per client IP: every attempt counts until a success resets it."""

    def __init__(self, max_failures: int, window_seconds: float = 60.0):
        self.max_failures = max_failures
        self.window = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, ip: str, now: float) -> deque[float]:
        bucket = self._failures[ip]
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        return bucket

    def acquire(self, ip: str) -> bool:
        """Count one attempt for `ip`, or refuse it (False) once the window is full. Checking and counting are one
        synchronous step taken before the password is verified, so a burst of concurrent attempts cannot all pass a
        limit that none of them has been counted against yet."""
        now = time.monotonic()
        bucket = self._prune(ip, now)
        if len(bucket) >= self.max_failures:
            return False
        bucket.append(now)
        return True

    def reset(self, ip: str) -> None:
        self._failures.pop(ip, None)


def client_ip(request: Request) -> str:
    """Rate-limit key. X-Forwarded-For only counts through a trusted proxy (applied by ProxyHeadersMiddleware)."""
    return request.client.host if request.client else "unknown"


def set_session_cookie(response: Response, request: Request, user: User) -> None:
    """`user` as read from the database (its `created_at` as stored, which the cookie's `ref` carries)."""
    settings = request.app.state.settings
    token = create_session_token(
        request.app.state.secret, user.id, user.username, settings.jwt_expire_minutes, user.session_epoch, identity_ref("user", user),
    )
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        max_age=settings.jwt_expire_minutes * 60,
        httponly=True,
        secure=settings.effective_cookie_secure,
        samesite="strict",
        path="/",
    )
    # Kiosk isolation: an admin login ends any kiosk session in this browser, so /kioskTopology shows its keypad.
    response.delete_cookie(key=f"{settings.cookie_name}_kiosk", path="/", httponly=True, secure=settings.effective_cookie_secure, samesite="strict")


@router.get("/setup-status", response_model=SetupStatus)
async def setup_status(request: Request, session: AsyncSession = Depends(get_db)) -> SetupStatus:
    settings = request.app.state.settings
    return SetupStatus(
        needs_setup=(await count_users(session)) == 0,
        database_url_forced=settings.database_url_is_forced,
        database_engine=engine_of(settings.effective_database_url),
    )


def _require_setup_code(request: Request) -> None:
    """Before the first account exists the wizard answers whoever reaches the admin port: without the code from the log
    nobody can claim the instance or make it probe database hosts."""
    if not setup_code_matches(request.app.state.secret, request.headers.get(SETUP_CODE_HEADER, "")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=SETUP_CODE_REQUIRED)


def _database_url_for(config: DatabaseConfig, settings: Settings) -> str:
    try:
        url = build_database_url(
            config.engine, host=config.host, port=config.port, database=config.database,
            username=config.username, password=config.password, uri=config.uri,
        )
        # Anyone can reach the wizard before the first account exists: a SQLite file stays in the data directory.
        return ensure_sqlite_inside(url, settings.data_dir)
    except DatabaseUrlError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/setup/test-db", response_model=DatabaseTestResult)
async def setup_test_database(body: DatabaseConfig, request: Request, session: AsyncSession = Depends(get_db)):
    """Verify connectivity to the PostgreSQL / MySQL server the wizard is about to use. Only before setup completes."""
    if await count_users(session) > 0:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Setup already completed")
    _require_setup_code(request)
    if request.app.state.settings.database_url_is_forced:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="DATABASE_URL is set in the environment and cannot be changed here")
    if body.is_default_sqlite:
        return DatabaseTestResult(ok=True, engine="sqlite", detail="SQLite needs no connection: the database lives in the data directory.")
    url = _database_url_for(body, request.app.state.settings)
    try:
        latency, version = await probe_database(url)
    except Exception as exc:  # driver errors differ per engine; report the message
        detail = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        return DatabaseTestResult(ok=False, engine=body.engine, detail=f"Connection failed: {detail}")
    return DatabaseTestResult(ok=True, engine=body.engine, detail=f"Connected to {redact_database_url(url)}", server_version=version, latency_ms=round(latency, 1))


async def _switch_database(request: Request, url: str, config: DatabaseConfig) -> Database:
    """Hot-swap the running app onto `url`: create the schema there, persist db_config.json, rebind services."""
    from app.services.bootstrap import swap_database

    new_db = Database(url)
    try:
        await new_db.init_schema()
    except Exception as exc:
        await new_db.dispose()
        detail = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Could not initialise the database: {detail}")
    meta = {"engine": engine_of(url), "host": config.host, "port": config.port, "database": config.database, "username": config.username}
    if config.uri:
        meta.update({k: None for k in ("host", "port", "database", "username")})
        meta["redacted_url"] = redact_database_url(url)
    save_persisted_db_config(request.app.state.settings, url, request.app.state.secret_box.encrypt, meta)
    await swap_database(request.app, new_db)
    return new_db


@router.post("/setup", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def setup(body: SetupRequest, request: Request, response: Response, session: AsyncSession = Depends(get_db)):
    if await count_users(session) > 0:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Setup already completed")
    _require_setup_code(request)
    settings = request.app.state.settings
    target_session_factory = request.app.state.db.session_factory
    if not body.database.is_default_sqlite:
        if settings.database_url_is_forced:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="DATABASE_URL is set in the environment and cannot be changed here")
        url = _database_url_for(body.database, settings)
        try:
            await probe_database(url)
        except Exception as exc:
            detail = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Database connection failed: {detail}")
        new_db = await _switch_database(request, url, body.database)
        target_session_factory = new_db.session_factory
        async with target_session_factory() as target:
            if await count_users(target) > 0:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The selected database already contains an RMT admin account; log in instead")

    async with target_session_factory() as target:
        user = User(username=body.username, password_hash=await hash_password_async(body.password), role=UserRole.ADMIN, last_login_at=utcnow())
        target.add(user)
        gateway = await target.get(GatewaySettings, 1)
        if gateway is None:
            target.add(GatewaySettings(id=1, name=body.gateway_name))
        else:
            gateway.name = body.gateway_name
        await target.commit()
        await target.refresh(user)
    set_session_cookie(response, request, user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=UserOut)
async def login(body: LoginRequest, request: Request, response: Response, session: AsyncSession = Depends(get_db)):
    limiter: LoginRateLimiter = request.app.state.login_limiter
    ip = client_ip(request)
    if not limiter.acquire(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Try again in a minute.",
            headers={"Retry-After": "60"},
        )
    user = (await session.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    # Verified even for an unknown name (against a decoy hash), so both take the same time
    valid = await verify_password_async(body.password, user.password_hash if user is not None else None)
    if user is None or not valid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="This account is disabled. Contact admin to request access")
    limiter.reset(ip)
    user.last_login_at = utcnow()
    await session.commit()
    set_session_cookie(response, request, user)
    return UserOut.model_validate(user)


@router.post("/logout", response_model=MessageOut)
async def logout(
    request: Request, response: Response, user: User | None = Depends(get_current_user), session: AsyncSession = Depends(get_db)
):
    """Signs the account out everywhere, so a copy of the session cookie stops working as well."""
    if user is not None:
        user.end_sessions()
        await session.commit()
    settings = request.app.state.settings
    response.delete_cookie(
        key=settings.cookie_name, path="/", httponly=True, secure=settings.effective_cookie_secure, samesite="strict"
    )
    return MessageOut(message="Logged out")


@router.get("/me", response_model=UserOut)
async def me(user: User | None = Depends(get_current_user)):
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return UserOut.model_validate(user)


@router.put("/password", response_model=MessageOut)
async def change_password(
    body: PasswordChange, request: Request, response: Response, user: User = Depends(require_user), session: AsyncSession = Depends(get_db)
):
    """Any logged-in account may change its own password after confirming the current one. Every other session of
    the account ends; this browser gets a fresh cookie and stays signed in."""
    if not await verify_password_async(body.current_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
    row = await session.get(User, user.id)
    assert row is not None
    row.password_hash = await hash_password_async(body.new_password)
    row.end_sessions()
    await session.commit()
    set_session_cookie(response, request, row)
    return MessageOut(message="Password updated")


@router.put("/me/avatar", response_model=UserOut)
async def set_my_avatar(request: Request, user: User = Depends(require_user), session: AsyncSession = Depends(get_db)):
    """Any logged-in account may set its own avatar: the raw PNG / JPEG / WebP / GIF image is the request body."""
    row = await session.get(User, user.id)
    assert row is not None
    await replace_avatar(request, session, row, "user")
    return UserOut.model_validate(row)


@router.delete("/me/avatar", response_model=UserOut)
async def remove_my_avatar(request: Request, user: User = Depends(require_user), session: AsyncSession = Depends(get_db)):
    row = await session.get(User, user.id)
    assert row is not None
    await clear_avatar(request, session, row)
    return UserOut.model_validate(row)
