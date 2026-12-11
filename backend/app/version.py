"""The running version and build: backend/pyproject.toml is the only place the version is written.

`scripts/bump_version.py` changes it (and the copies in frontend/package.json and the lockfiles). The backend reads
it from the installed package metadata, so it is never repeated in code. The image bakes the commit it was built
from into `RMT_GIT_SHA` (build argument, default "dev").
"""
from __future__ import annotations

import os
import re
from functools import cache
from importlib.metadata import PackageNotFoundError, version as distribution_version

DISTRIBUTION = "rmt"
UNKNOWN_VERSION = "0.0.0+unknown"
DEV_SHA = "dev"

# Python packaging normalises the SemVer pre-releases bump_version.py accepts: 1.1.0-rc.1 is stored as 1.1.0rc1.
_PEP440_PRE = re.compile(r"(\d+\.\d+\.\d+)(a|b|rc)(\d+)")
_SEMVER_PRE = {"a": "alpha", "b": "beta", "rc": "rc"}
_HEX_SHA = re.compile(r"[0-9a-f]{7,64}")


def to_semver(version: str) -> str:
    """`1.1.0rc1` -> `1.1.0-rc.1`, `1.2.0a2` -> `1.2.0-alpha.2`; anything else is returned unchanged."""
    match = _PEP440_PRE.fullmatch(version)
    if match is None:
        return version
    release, pre, number = match.groups()
    return f"{release}-{_SEMVER_PRE[pre]}.{number}"


@cache
def get_version() -> str:
    """The SemVer of the installed backend, or 0.0.0+unknown when it runs without being installed."""
    try:
        return to_semver(distribution_version(DISTRIBUTION))
    except PackageNotFoundError:
        return UNKNOWN_VERSION


def git_sha() -> str:
    """The commit the image was built from (`RMT_GIT_SHA`), "dev" for a source checkout."""
    return os.environ.get("RMT_GIT_SHA", "").strip() or DEV_SHA


def short_sha(sha: str) -> str:
    """The first 7 characters of a commit hash; other values ("dev") as they are."""
    return sha[:7] if _HEX_SHA.fullmatch(sha.lower()) else sha


def product_line() -> str:
    """`Route Me There v1.1.0 (abc1234)`: the startup banner and `python -m app --version`."""
    return f"Route Me There v{get_version()} ({short_sha(git_sha())})"
