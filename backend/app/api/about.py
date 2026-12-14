"""Version and build of the running gateway, for any signed-in account (Settings → About)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import require_user
from app.api.schemas import VersionOut
from app.version import get_version, git_sha

router = APIRouter(prefix="/api", tags=["about"])


@router.get("/version", response_model=VersionOut, dependencies=[Depends(require_user)])
async def version() -> VersionOut:
    """Never on the inference port and never in /healthz: only a signed-in account learns the build."""
    return VersionOut(version=get_version(), git_sha=git_sha())
