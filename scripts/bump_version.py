#!/usr/bin/env python3
"""Set RMT's version in every file that records it, or check that they agree.

backend/pyproject.toml is the single source of truth: the backend reads it from the installed package metadata and
the web UI from frontend/package.json (vite.config.ts `define`), which this script keeps equal to it. The copies:

* backend/pyproject.toml       [project] version
* backend/uv.lock              the `rmt` package entry (PEP 440 spelling: 1.1.0-rc.1 is written 1.1.0rc1)
* frontend/package.json        "version"
* frontend/package-lock.json   "version" and packages[""].version

    python3 scripts/bump_version.py 1.2.0          # write all of them
    python3 scripts/bump_version.py --check        # exit 1 unless they agree; prints the version
    python3 scripts/bump_version.py --check 1.2.0  # ... and equal 1.2.0 (the release workflow passes the tag)

Versions are SemVer 2.0.0 without build metadata; pre-releases are -alpha.N, -beta.N or -rc.N, the ones Python
packaging can represent. Standard library only, so CI runs it with the runner's python3.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

# SemVer 2.0.0 (https://semver.org), the official grammar: no leading zeros, optional pre-release and build parts.
SEMVER = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?"
)
PRERELEASE = re.compile(r"(alpha|beta|rc)\.(0|[1-9]\d*)")
PEP440_PRE = {"alpha": "a", "beta": "b", "rc": "rc"}

PYPROJECT = "backend/pyproject.toml"
UV_LOCK = "backend/uv.lock"
PACKAGE_JSON = "frontend/package.json"
PACKAGE_LOCK = "frontend/package-lock.json"
DISTRIBUTION = "rmt"

# [project] version = "...": the first `version =` line after the [project] header, never past the next table.
PYPROJECT_VERSION = re.compile(r'(?m)^(\[project\][ \t]*\n(?:(?!\[)[^\n]*\n)*?version[ \t]*=[ \t]*)"([^"]*)"')
UV_LOCK_VERSION = re.compile(rf'(?m)^(\[\[package\]\]\nname = "{DISTRIBUTION}"\nversion = )"([^"]*)"')


class VersionError(Exception):
    """The files cannot be read, updated or do not agree (exit code 1)."""


class InvalidVersion(VersionError):
    """The requested version is refused (exit code 2, nothing written)."""


def validate(version: str) -> str:
    """The version if bump_version.py accepts it; otherwise InvalidVersion says why."""
    if version.startswith(("v", "V")) and SEMVER.fullmatch(version[1:]):
        raise InvalidVersion(f"'{version}': leave out the leading 'v' (the git tag has it, the version does not)")
    match = SEMVER.fullmatch(version)
    if match is None:
        raise InvalidVersion(f"'{version}' is not a SemVer version (MAJOR.MINOR.PATCH, e.g. 1.2.0, no leading zeros)")
    if match.group(5) is not None:
        raise InvalidVersion(f"'{version}': build metadata (+...) is not used; the image records its commit in RMT_GIT_SHA")
    if match.group(4) is not None and PRERELEASE.fullmatch(match.group(4)) is None:
        raise InvalidVersion(
            f"'{version}': pre-releases must be -alpha.N, -beta.N or -rc.N (e.g. 1.2.0-rc.1), the ones Python packaging "
            "can represent"
        )
    return version


def pep440(version: str) -> str:
    """How Python packaging (and uv.lock) spells a validated version: 1.2.0-rc.1 -> 1.2.0rc1."""
    release, _, pre = version.partition("-")
    if not pre:
        return release
    kind, number = pre.split(".")
    return f"{release}{PEP440_PRE[kind]}{number}"


def lock_spelling(version: str) -> str:
    """What uv.lock records for `version` (an invalid one is compared as it is)."""
    try:
        return pep440(validate(version))
    except InvalidVersion:
        return version


def _dump_json(data: dict) -> str:
    """The way npm writes package.json and package-lock.json: two-space indent, trailing newline."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _load_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    if _dump_json(data) != text:
        raise VersionError(f"{path.name} is not formatted the way npm writes it; run `npm install` first so it can be rewritten safely")
    return data


def read_versions(root: Path) -> dict[str, str]:
    """What each file records, keyed by a short description."""
    pyproject = tomllib.loads((root / PYPROJECT).read_text(encoding="utf-8"))["project"]["version"]
    lock = UV_LOCK_VERSION.search((root / UV_LOCK).read_text(encoding="utf-8"))
    if lock is None:
        raise VersionError(f"{UV_LOCK} has no `{DISTRIBUTION}` package entry; run `uv lock` in backend/")
    package = json.loads((root / PACKAGE_JSON).read_text(encoding="utf-8"))
    package_lock = json.loads((root / PACKAGE_LOCK).read_text(encoding="utf-8"))
    return {
        PYPROJECT: pyproject,
        UV_LOCK: lock.group(2),
        PACKAGE_JSON: package.get("version", ""),
        f"{PACKAGE_LOCK} (version)": package_lock.get("version", ""),
        f'{PACKAGE_LOCK} (packages[""].version)': (package_lock.get("packages") or {}).get("", {}).get("version", ""),
    }


def check(root: Path, expected: str | None = None) -> str:
    """The version every file agrees on (and that equals `expected`), else VersionError listing what differs."""
    versions = read_versions(root)
    source = versions[PYPROJECT]
    want = expected if expected is not None else source
    problems = []
    for where, found in versions.items():
        if found != (lock_spelling(want) if where == UV_LOCK else want):
            problems.append(f"  {where}: {found or '(missing)'}")
    if problems:
        head = f"expected {want} everywhere" if expected is not None else f"{PYPROJECT} says {source}, but"
        raise VersionError(f"versions differ ({head}):\n" + "\n".join(problems) + "\nfix it with: python3 scripts/bump_version.py <version>")
    return source


def bump(root: Path, version: str) -> list[str]:
    """Write `version` into every file; nothing is written unless all of them can be updated. Returns the files."""
    validate(version)
    pyproject_path, lock_path = root / PYPROJECT, root / UV_LOCK
    pyproject = pyproject_path.read_text(encoding="utf-8")
    if PYPROJECT_VERSION.search(pyproject) is None:
        raise VersionError(f"no [project] version in {PYPROJECT}")
    lock = lock_path.read_text(encoding="utf-8")
    if UV_LOCK_VERSION.search(lock) is None:
        raise VersionError(f"{UV_LOCK} has no `{DISTRIBUTION}` package entry; run `uv lock` in backend/")
    package = _load_json(root / PACKAGE_JSON)
    package_lock = _load_json(root / PACKAGE_LOCK)
    if "" not in (package_lock.get("packages") or {}):
        raise VersionError(f'{PACKAGE_LOCK} has no packages[""] entry; regenerate it with npm 7 or newer')

    package["version"] = version
    package_lock["version"] = version
    package_lock["packages"][""]["version"] = version
    updates = {
        pyproject_path: PYPROJECT_VERSION.sub(lambda m: f'{m.group(1)}"{version}"', pyproject, count=1),
        lock_path: UV_LOCK_VERSION.sub(lambda m: f'{m.group(1)}"{pep440(version)}"', lock, count=1),
        root / PACKAGE_JSON: _dump_json(package),
        root / PACKAGE_LOCK: _dump_json(package_lock),
    }
    for path, text in updates.items():
        path.write_text(text, encoding="utf-8")
    check(root, version)
    return [path.relative_to(root).as_posix() for path in updates]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set RMT's version everywhere it is recorded, or check that the copies agree.")
    parser.add_argument("version", nargs="?", help="the new SemVer version, e.g. 1.2.0 or 1.2.0-rc.1 (no leading v)")
    parser.add_argument("--check", action="store_true", help="only check that every file records the same version (and equals VERSION if given)")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="repository root (default: this checkout)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.check:
            print(check(root, validate(args.version) if args.version else None))
            return 0
        if not args.version:
            parser.error("give the new version, or --check")
        old = read_versions(root)[PYPROJECT]
        for name in bump(root, args.version):
            print(f"updated {name}")
        print(f"{old} -> {args.version}. Next: add a CHANGELOG.md section, then run the checks (docs/DEVELOPMENT.md §6.3).")
        return 0
    except VersionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, InvalidVersion) else 1


if __name__ == "__main__":
    sys.exit(main())
