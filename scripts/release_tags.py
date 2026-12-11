#!/usr/bin/env python3
"""The Docker Hub tags a release pushes, one per line.

* Always the exact version: `1.2.0`, `1.2.0-rc.1`.
* For a final release (no pre-release part) also `1.2`, `1` and `latest`, each only when this version is the newest
  final release it covers, so a floating tag never moves backwards: a 1.0.5 patch tagged after 1.1.0 gets `1.0.5`
  and `1.0`, while `1` and `latest` stay on 1.1.x.
* Pre-releases get only their exact version, never a floating tag.

The versions already released are read from stdin, as `git ls-remote --tags` lines or bare versions:

    git ls-remote --tags --refs https://github.com/Ejo2001/route-me-there.git 'v*' | python3 scripts/release_tags.py 1.2.0

The release workflow validates the version first (scripts/bump_version.py --check). Standard library only.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable

FINAL = re.compile(r"(\d+)\.(\d+)\.(\d+)")
RELEASED = re.compile(r"(?:^|refs/tags/v|^v)(\d+\.\d+\.\d+)$")


def _key(version: str) -> tuple[int, int, int]:
    match = FINAL.fullmatch(version)
    if match is None:
        raise ValueError(f"'{version}' is not a final MAJOR.MINOR.PATCH version")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def released_versions(lines: Iterable[str]) -> set[tuple[int, int, int]]:
    """The final releases named in `git ls-remote --tags` output (pre-release tags and anything else are skipped)."""
    found = set()
    for line in lines:
        match = RELEASED.search(line.strip())
        if match:
            found.add(_key(match.group(1)))
    return found


def release_tags(version: str, released: Iterable[str] = ()) -> list[str]:
    if "-" in version:
        return [version]
    this = _key(version)
    finals = released_versions(released) | {this}
    major, minor, _ = this
    tags = [version]
    if this == max(v for v in finals if v[:2] == (major, minor)):
        tags.append(f"{major}.{minor}")
    if this == max(v for v in finals if v[0] == major):
        tags.append(f"{major}")
    if this == max(finals):
        tags.append("latest")
    return tags


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the Docker Hub tags a release pushes; released versions on stdin.")
    parser.add_argument("version", help="the version being released, without the leading v")
    args = parser.parse_args(argv)
    try:
        tags = release_tags(args.version, [] if sys.stdin.isatty() else sys.stdin.read().splitlines())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("\n".join(tags))
    return 0


if __name__ == "__main__":
    sys.exit(main())
