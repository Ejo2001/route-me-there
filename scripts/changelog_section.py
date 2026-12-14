#!/usr/bin/env python3
"""Print one version's section of CHANGELOG.md: the body of the GitHub Release the release workflow creates.

    python3 scripts/changelog_section.py 1.2.0

The section is everything under `## [1.2.0]` (Keep a Changelog: `## [1.2.0] - 2026-12-11`) up to the next `## `
heading or the link references at the bottom. Exit code 1 when the section is missing or empty, so a release never
goes out without notes. Standard library only.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

LINK_REFERENCE = re.compile(r"^\[[^\]]+\]:\s*\S+")


class ChangelogError(Exception):
    pass


def section(text: str, version: str) -> str:
    """The body of `## [version]`, without its heading and surrounding blank lines."""
    heading = re.compile(rf"^## \[{re.escape(version)}\](?:\s|$)")
    lines = text.splitlines()
    start = next((n for n, line in enumerate(lines) if heading.match(line)), None)
    if start is None:
        raise ChangelogError(f"CHANGELOG.md has no '## [{version}]' section: add one before tagging v{version} (RELEASING.md)")
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## ") or LINK_REFERENCE.match(line):
            break
        body.append(line)
    notes = "\n".join(body).strip()
    if not notes:
        raise ChangelogError(f"the '## [{version}]' section of CHANGELOG.md is empty")
    return notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print one version's section of CHANGELOG.md.")
    parser.add_argument("version", help="the version without the leading v, e.g. 1.2.0")
    parser.add_argument("--file", type=Path, default=Path(__file__).resolve().parents[1] / "CHANGELOG.md", help="default: CHANGELOG.md of this checkout")
    args = parser.parse_args(argv)
    try:
        print(section(args.file.read_text(encoding="utf-8"), args.version))
    except (OSError, ChangelogError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
