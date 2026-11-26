"""Shared FastAPI dependencies: database sessions, session-cookie auth and role / permission checks."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import jwt
from fastapi import Depends, HTTPException, Request, WebSocket, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import SecretBox, decode_session_token
from app.db.models import User, UserRole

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
    return user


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


async def websocket_user(websocket: WebSocket) -> User | None:
    token = websocket.cookies.get(websocket.app.state.settings.cookie_name)
    if not token:
        token = websocket.query_params.get("token")
    async with websocket.app.state.db.session_factory() as session:
        return await _user_from_token(websocket.app, token, session)


async def count_users(session: AsyncSession) -> int:
    from sqlalchemy import func

    return int((await session.execute(select(func.count(User.id)))).scalar_one())
