"""User and backend avatars: uploaded images stored in {data_dir}/avatars and served from /api/avatars.

Everything stays on this machine (no Gravatar, no CDN). An upload is the raw image as the request body (no multipart
parser needed); its type is checked against the file's magic bytes, so a PNG label on HTML or an SVG (which can carry
script) is refused. Files get a server-generated random name that is never reused: the database stores only that
name, the name is the cache key, and nothing a client sends ever becomes part of a path.

The files are served without a session (the kiosk shows server avatars), as capability URLs: 128 random bits per name,
listed only to accounts that can see the user or server, and only on the admin listener (the inference port serves
/v1 alone).
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response
from starlette.types import Scope

from app.core.config import Settings

log = logging.getLogger("rmt.avatars")

AVATAR_URL_PREFIX = "/api/avatars"
MAX_AVATAR_BYTES = 2 * 1024 * 1024
# Raster formats only: SVG is deliberately missing, it can carry script.
AVATAR_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
AVATAR_MEDIA_TYPES = {ext: media for media, ext in AVATAR_TYPES.items()}
AVATAR_NAME = re.compile(r"(user|backend)-[0-9a-f]{32}\.(png|jpg|webp|gif)")
UNSUPPORTED = "Avatars must be a PNG, JPEG, WebP or GIF image"

AvatarKind = Literal["user", "backend"]


def avatars_dir(settings: Settings) -> Path:
    return settings.data_dir / "avatars"


def ensure_avatars_dir(settings: Settings) -> Path:
    directory = avatars_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def avatar_url(name: str | None) -> str | None:
    return f"{AVATAR_URL_PREFIX}/{name}" if name else None


def sniff_image(data: bytes) -> str | None:
    """The image type the bytes really are (by magic number), or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def read_image_body(request: Request) -> tuple[bytes, str]:
    """The uploaded image and its file extension. 415 for anything but PNG / JPEG / WebP / GIF (declared and real
    type must agree), 413 above MAX_AVATAR_BYTES (checked while reading, so a huge body is never buffered), 422 empty."""
    declared = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if declared not in AVATAR_TYPES:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=UNSUPPORTED)
    too_large = HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=f"Avatars may be at most {MAX_AVATAR_BYTES / (1024 * 1024):g} MB")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_AVATAR_BYTES:
        raise too_large
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_AVATAR_BYTES:
            raise too_large
    if not data:
        raise HTTPException(status_code=422, detail="The upload is empty")
    if sniff_image(bytes(data)) != declared:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=f"Not a valid image of that type. {UNSUPPORTED}")
    return bytes(data), AVATAR_TYPES[declared]


def avatar_file(settings: Settings, name: str | None) -> Path | None:
    """The file behind a stored avatar name, or None for anything that is not a generated name inside the folder."""
    if not name or not AVATAR_NAME.fullmatch(name):
        return None
    root = avatars_dir(settings).resolve()
    path = (root / name).resolve()
    return path if root in path.parents else None


def store_avatar(settings: Settings, kind: AvatarKind, data: bytes, ext: str) -> str:
    directory = ensure_avatars_dir(settings)
    name = f"{kind}-{secrets.token_hex(16)}{ext}"
    tmp = directory / f".{name}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, directory / name)
    return name


def remove_avatar(settings: Settings, name: str | None) -> None:
    """Delete a stored avatar file; a missing or unremovable file is logged, never reported to the client."""
    path = avatar_file(settings, name)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.exception("could not remove avatar %s", name)


async def replace_avatar(request: Request, session: AsyncSession, row, kind: AvatarKind) -> None:
    """Store the uploaded image as `row`'s avatar (a User or BackendServer) and delete the one it replaces."""
    settings: Settings = request.app.state.settings
    data, ext = await read_image_body(request)
    name = store_avatar(settings, kind, data, ext)
    old = row.avatar_path
    row.avatar_path = name
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        remove_avatar(settings, name)
        raise
    await session.refresh(row)
    remove_avatar(settings, old)


async def clear_avatar(request: Request, session: AsyncSession, row) -> None:
    old = row.avatar_path
    row.avatar_path = None
    await session.commit()
    await session.refresh(row)
    remove_avatar(request.app.state.settings, old)


class AvatarFiles(StaticFiles):
    """StaticFiles that serves generated avatar names only, with headers that keep a browser from treating the
    bytes as anything but an image."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if not AVATAR_NAME.fullmatch(path):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return await super().get_response(path, scope)

    def file_response(self, full_path, stat_result, scope, status_code: int = 200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        if response.status_code != status.HTTP_304_NOT_MODIFIED:
            # From the stored name, never the host's MIME table: python:3.12-slim has no /etc/mime.types, so a WebP
            # went out as application/octet-stream, which nosniff tells the browser not to second-guess.
            response.headers["Content-Type"] = AVATAR_MEDIA_TYPES[Path(full_path).suffix]
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'none'"
        # A name is never reused: a new upload gets a new URL.
        response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return response


def mount_avatars(app: FastAPI, settings: Settings) -> None:
    """Mount before the SPA fallback (its catch-all GET would answer the path first). The folder is created in the
    lifespan, so check_dir is off here."""
    app.mount(AVATAR_URL_PREFIX, AvatarFiles(directory=str(avatars_dir(settings)), check_dir=False), name="avatars")
