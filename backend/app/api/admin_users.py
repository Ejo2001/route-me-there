"""Users & Access (ACL): admins create standard users, set feature/resource ACLs and request/token quotas."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import set_session_cookie
from app.api.deps import get_db, require_admin
from app.api.schemas import MessageOut, PasswordReset, UserCreate, UserOut, UserUpdate, UserUsage, UserWithUsage
from app.core.security import hash_password_async
from app.db import references
from app.db.models import ApiKey, RequestLog, User, UserRole
from app.services.avatars import clear_avatar, remove_avatar, replace_avatar

router = APIRouter(prefix="/api/admin/users", tags=["admin:users"], dependencies=[Depends(require_admin)])


async def _get_or_404(session: AsyncSession, user_id: int) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


async def user_usage(session: AsyncSession, user_id: int) -> UserUsage:
    now = datetime.now(timezone.utc)

    async def count(since: datetime) -> int:
        return int((await session.execute(select(func.count(RequestLog.id)).where(RequestLog.user_id == user_id, RequestLog.timestamp >= since))).scalar_one())

    async def tokens(since: datetime) -> int:
        return int((await session.execute(select(func.coalesce(func.sum(RequestLog.total_tokens), 0)).where(RequestLog.user_id == user_id, RequestLog.timestamp >= since))).scalar_one())

    requests_total = int((await session.execute(select(func.count(RequestLog.id)).where(RequestLog.user_id == user_id))).scalar_one())
    prompt_total, completion_total, tokens_total = (
        int(v)
        for v in (
            await session.execute(
                select(
                    func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
                    func.coalesce(func.sum(RequestLog.completion_tokens), 0),
                    func.coalesce(func.sum(RequestLog.total_tokens), 0),
                ).where(RequestLog.user_id == user_id)
            )
        ).one()
    )
    keys = int((await session.execute(select(func.count(ApiKey.id)).where(ApiKey.user_id == user_id))).scalar_one())
    return UserUsage(
        requests_last_minute=await count(now - timedelta(minutes=1)),
        requests_last_hour=await count(now - timedelta(hours=1)),
        requests_last_day=await count(now - timedelta(days=1)),
        tokens_last_hour=await tokens(now - timedelta(hours=1)),
        tokens_last_day=await tokens(now - timedelta(days=1)),
        tokens_last_week=await tokens(now - timedelta(weeks=1)),
        tokens_last_month=await tokens(now - timedelta(days=30)),
        requests_total=requests_total,
        prompt_tokens_total=prompt_total,
        completion_tokens_total=completion_total,
        tokens_total=tokens_total,
        api_keys=keys,
    )


async def _with_usage(session: AsyncSession, user: User) -> UserWithUsage:
    out = UserWithUsage.model_validate(user)
    out.usage = await user_usage(session, user.id)
    return out


async def _admin_count(session: AsyncSession) -> int:
    return int((await session.execute(select(func.count(User.id)).where(User.role == UserRole.ADMIN, User.is_active.is_(True)))).scalar_one())


@router.get("", response_model=list[UserWithUsage])
async def list_users(session: AsyncSession = Depends(get_db)):
    rows = (await session.execute(select(User).order_by(User.id))).scalars().all()
    return [await _with_usage(session, u) for u in rows]


@router.post("", response_model=UserWithUsage, status_code=status.HTTP_201_CREATED)
async def create_user(body: UserCreate, session: AsyncSession = Depends(get_db)):
    data = body.model_dump(exclude={"password"})
    password_hash = await hash_password_async(body.password)
    async with references.turn(session, needed="allowed_backends" in body.model_fields_set):
        data["allowed_backends"] = await references.keep_existing(session, User.allowed_backends, data["allowed_backends"])
        user = User(password_hash=password_hash, **data)
        session.add(user)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A user with this name already exists")
    await session.refresh(user)
    return await _with_usage(session, user)


@router.get("/{user_id}", response_model=UserWithUsage)
async def get_user(user_id: int, session: AsyncSession = Depends(get_db)):
    return await _with_usage(session, await _get_or_404(session, user_id))


@router.patch("/{user_id}", response_model=UserWithUsage)
async def update_user(user_id: int, body: UserUpdate, request: Request, session: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    changes = body.model_dump(exclude_unset=True)
    async with references.turn(session, needed="allowed_backends" in changes):
        user = await _get_or_404(session, user_id)
        demoting = (changes.get("role") == UserRole.USER and user.role == UserRole.ADMIN) or (changes.get("is_active") is False and user.role == UserRole.ADMIN)
        if demoting and await _admin_count(session) <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="At least one active admin account must remain")
        if user.id == admin.id and (changes.get("role") == UserRole.USER or changes.get("is_active") is False):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="You cannot demote or disable your own account")
        if "allowed_backends" in changes:
            changes["allowed_backends"] = await references.keep_existing(session, User.allowed_backends, changes["allowed_backends"])
        for field, value in changes.items():
            setattr(user, field, value)
        if changes.get("is_active") is False:
            user.end_sessions()  # re-enabling the account later must not bring its old sessions back
        await session.commit()
    await session.refresh(user)
    limiter = getattr(request.app.state, "api_key_limiter", None)
    if limiter is not None:
        limiter.forget(f"user:{user.id}")
    return await _with_usage(session, user)


@router.post("/{user_id}/password", response_model=MessageOut)
async def reset_password(
    user_id: int, body: PasswordReset, request: Request, response: Response,
    session: AsyncSession = Depends(get_db), admin: User = Depends(require_admin),
):
    """Every session of the account ends; an admin resetting their own password keeps this browser signed in."""
    user = await _get_or_404(session, user_id)
    user.password_hash = await hash_password_async(body.password)
    user.end_sessions()
    await session.commit()
    if user.id == admin.id:
        set_session_cookie(response, request, user)
    return MessageOut(message=f"Password for {user.username} reset")


@router.put("/{user_id}/avatar", response_model=UserWithUsage)
async def set_avatar(user_id: int, request: Request, session: AsyncSession = Depends(get_db)):
    """Set a user's avatar: the raw PNG / JPEG / WebP / GIF image is the request body."""
    user = await _get_or_404(session, user_id)
    await replace_avatar(request, session, user, "user")
    return await _with_usage(session, user)


@router.delete("/{user_id}/avatar", response_model=UserWithUsage)
async def remove_avatar_of(user_id: int, request: Request, session: AsyncSession = Depends(get_db)):
    user = await _get_or_404(session, user_id)
    await clear_avatar(request, session, user)
    return await _with_usage(session, user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(user_id: int, request: Request, session: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    async with references.turn(session):
        user = await _get_or_404(session, user_id)
        if user.id == admin.id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="You cannot delete your own account")
        if user.role == UserRole.ADMIN and user.is_active and await _admin_count(session) <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="At least one active admin account must remain")
        # Keys owned by the user cascade (their ids leave the lists with the user's); request logs keep their rows
        # with user_id set to NULL.
        key_ids = list((await session.execute(select(ApiKey.id).where(ApiKey.user_id == user.id))).scalars())
        await references.release(session, users=[user.id], keys=key_ids)
        avatar = user.avatar_path
        await session.delete(user)
        await session.commit()
    remove_avatar(request.app.state.settings, avatar)
    limiter = getattr(request.app.state, "api_key_limiter", None)
    if limiter is not None:
        for bucket in (f"user:{user_id}", *(f"key:{key_id}" for key_id in key_ids)):
            limiter.forget(bucket)
    return None


@router.get("/{user_id}/usage", response_model=UserUsage)
async def usage(user_id: int, session: AsyncSession = Depends(get_db)):
    await _get_or_404(session, user_id)
    return await user_usage(session, user_id)
