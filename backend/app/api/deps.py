"""Shared FastAPI dependencies: database sessions, session-cookie auth and role / permission checks."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import timezone

import jwt
from fastapi import Depends, HTTPException, Request, WebSocket, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import SecretBox, decode_session_token
from app.db.models import User, UserRole, identity_ref

ACCESS_DENIED = "Contact admin to request access"


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_secret_box(request: Request) -> SecretBox:
    return request.app.state.secret_box


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.session_factory() as session:
        yield session


async def _user_from_token(app, token: str | None, session: AsyncSession) -> User | None:
    if not token:
        return None
    try:
        payload = decode_session_token(app.state.secret, token)
    except jwt.PyJWTError:
        return None
    try:
        user_id = int(payload.get("sub", ""))
    except (TypeError, ValueError):
        return None
    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        return None
    # Signed out everywhere since this token was issued. Tokens from before epochs existed carry none: epoch 0.
    if payload.get("sep", 0) != user.session_epoch:
        return None
    if not _issued_to(payload, user):
        return None
    return user


def _issued_to(payload: dict, user: User) -> bool:
    """The token was issued to this account, not to an earlier one whose id SQLite gave to it. `ref` names the account
    (id and the moment it was created). A token from before `ref` existed (at most JWT_EXPIRE_MINUTES old, so nobody is
    signed out by the upgrade) must have been issued in or after the second the account was created: an account that
    got a deleted one's id was created after every token of the deleted one. `users.created_at` is NOT NULL on every
    database RMT made since 1.0.0 (Alembic 0001, create_all, ORM inserts only; tests/test_session_identity.py)."""
    ref = payload.get("ref")
    if ref is not None:
        return ref == identity_ref("user", user)
    try:
        issued = int(payload["iat"])
    except (KeyError, TypeError, ValueError):
        return False
    created = user.created_at if user.created_at.tzinfo is not None else user.created_at.replace(tzinfo=timezone.utc)
    return issued >= int(created.timestamp())


async def get_current_user(request: Request, session: AsyncSession = Depends(get_db)) -> User | None:
    token = request.cookies.get(request.app.state.settings.cookie_name)
    return await _user_from_token(request.app, token, session)


async def require_user(user: User | None = Depends(get_current_user)) -> User:
    """Any active, logged-in account (admin or standard user)."""
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return user


async def require_admin(user: User = Depends(require_user)) -> User:
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Admin role required. {ACCESS_DENIED}")
    return user


def require_permission(flag: str) -> Callable:
    """Dependency factory: admins always pass; standard users need the given feature ACL (e.g. can_manage_routes)."""

    async def _check(user: User = Depends(require_user)) -> User:
        if user.role == UserRole.ADMIN or bool(getattr(user, flag, False)):
            return user
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED)

    return _check


def websocket_token(websocket: WebSocket) -> str | None:
    return websocket.cookies.get(websocket.app.state.settings.cookie_name) or websocket.query_params.get("token")


async def websocket_user(websocket: WebSocket, token: str | None = None) -> User | None:
    """The account of the socket's session token (`token`, else the one it connected with), or None."""
    async with websocket.app.state.db.session_factory() as session:
        return await _user_from_token(websocket.app, token or websocket_token(websocket), session)


async def count_users(session: AsyncSession) -> int:
    from sqlalchemy import func

    return int((await session.execute(select(func.count(User.id)))).scalar_one())
