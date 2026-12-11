"""scripts/bump_version.py keeps every recorded copy of the version equal to backend/pyproject.toml;
scripts/changelog_section.py and scripts/release_tags.py give the release workflow its notes and Docker Hub tags.
They run on temporary copies here."""
from __future__ import annotations

import importlib.util
import json
import shutil
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
FILES = ("backend/pyproject.toml", "backend/uv.lock", "frontend/package.json", "frontend/package-lock.json")


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bump_version = _script("bump_version")
changelog_section = _script("changelog_section")
release_tags = _script("release_tags")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, tmp_path / name)
    return tmp_path


def _snapshot(root: Path) -> dict[str, str]:
    return {name: (root / name).read_text(encoding="utf-8") for name in FILES}


def test_the_repository_agrees_with_itself():
    version = tomllib.loads((REPO / "backend/pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert bump_version.check(REPO) == version
    assert bump_version.main(["--check", "--root", str(REPO)]) == 0


def test_bump_updates_every_copy_and_nothing_else(checkout):
    before = _snapshot(checkout)
    assert bump_version.main(["9.8.7", "--root", str(checkout)]) == 0
    after = _snapshot(checkout)
    assert tomllib.loads(after["backend/pyproject.toml"])["project"]["version"] == "9.8.7"
    assert json.loads(after["frontend/package.json"])["version"] == "9.8.7"
    lock = json.loads(after["frontend/package-lock.json"])
    assert lock["version"] == "9.8.7" and lock["packages"][""]["version"] == "9.8.7"
    assert '[[package]]\nname = "rmt"\nversion = "9.8.7"\n' in after["backend/uv.lock"]
    for name in FILES:  # exactly the version lines changed: one in each file, two in package-lock.json
        changed = [(a, b) for a, b in zip(before[name].splitlines(), after[name].splitlines()) if a != b]
        assert len(changed) == (2 if name.endswith("package-lock.json") else 1), (name, changed)
        assert len(before[name].splitlines()) == len(after[name].splitlines())
    assert bump_version.check(checkout, "9.8.7") == "9.8.7"


def test_a_prerelease_is_written_in_pep440_spelling_to_uv_lock(checkout):
    assert bump_version.main(["2.0.0-rc.1", "--root", str(checkout)]) == 0
    assert 'name = "rmt"\nversion = "2.0.0rc1"\n' in (checkout / "backend/uv.lock").read_text(encoding="utf-8")
    assert json.loads((checkout / "frontend/package.json").read_text(encoding="utf-8"))["version"] == "2.0.0-rc.1"
    assert bump_version.check(checkout, "2.0.0-rc.1") == "2.0.0-rc.1"
    assert bump_version.pep440("1.2.0-alpha.3") == "1.2.0a3" and bump_version.pep440("1.2.0-beta.0") == "1.2.0b0"


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("v1.2.0", "leading 'v'"),
        ("1.2", "not a SemVer"),
        ("1.2.0.1", "not a SemVer"),
        ("01.2.0", "not a SemVer"),
        ("1.02.0", "not a SemVer"),
        ("1.2.0-", "not a SemVer"),
        ("1.2.0-foo", "pre-releases must be"),
        ("1.2.0-rc", "pre-releases must be"),
        ("1.2.0-rc.01", "not a SemVer"),
        ("1.2.0+build.5", "build metadata"),
        ("latest", "not a SemVer"),
    ],
)
def test_invalid_versions_are_refused_and_nothing_is_written(checkout, capsys, version, reason):
    before = _snapshot(checkout)
    with pytest.raises(bump_version.InvalidVersion, match=reason):
        bump_version.validate(version)
    assert bump_version.main([version, "--root", str(checkout)]) == 2
    assert reason in capsys.readouterr().err
    assert _snapshot(checkout) == before


def test_check_reports_every_copy_that_differs(checkout, capsys):
    package = checkout / "frontend/package.json"
    package.write_text(package.read_text(encoding="utf-8").replace(f'"version": "{bump_version.check(checkout)}"', '"version": "7.7.7"', 1))
    assert bump_version.main(["--check", "--root", str(checkout)]) == 1
    err = capsys.readouterr().err
    assert "frontend/package.json: 7.7.7" in err and "backend/pyproject.toml says" in err


def test_check_against_the_tag(checkout, capsys):
    current = bump_version.check(checkout)
    assert bump_version.main(["--check", current, "--root", str(checkout)]) == 0
    assert capsys.readouterr().out.strip() == current
    assert bump_version.main(["--check", "9.9.9", "--root", str(checkout)]) == 1
    assert "expected 9.9.9 everywhere" in capsys.readouterr().err
    assert bump_version.main(["--check", "v9.9.9", "--root", str(checkout)]) == 2


def test_hand_formatted_json_is_not_rewritten(checkout):
    package = checkout / "frontend/package.json"
    package.write_text(json.dumps(json.loads(package.read_text(encoding="utf-8")), indent=4) + "\n", encoding="utf-8")
    before = _snapshot(checkout)
    with pytest.raises(bump_version.VersionError, match="formatted the way npm writes it"):
        bump_version.bump(checkout, "9.8.7")
    assert _snapshot(checkout) == before


CHANGELOG = """# Changelog

## [Unreleased]

### Added
- Something new.

## [1.1.0-rc.1] - 2026-12-01

### Added
- A release candidate.

## [1.0.0] - 2026-11-27

### Added
- The first release.

[Unreleased]: https://github.com/Ejo2001/route-me-there/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/Ejo2001/route-me-there/releases/tag/v1.0.0
"""


def test_changelog_section_is_one_versions_notes():
    assert changelog_section.section(CHANGELOG, "1.0.0") == "### Added\n- The first release."
    assert changelog_section.section(CHANGELOG, "1.1.0-rc.1") == "### Added\n- A release candidate."
    with pytest.raises(changelog_section.ChangelogError, match=r"no '## \[1.1.0\]' section"):
        changelog_section.section(CHANGELOG, "1.1.0")  # the rc's heading does not count for the final release
    with pytest.raises(changelog_section.ChangelogError, match="empty"):
        changelog_section.section("## [2.0.0] - 2027-01-01\n\n## [1.0.0]\n- x\n", "2.0.0")


def test_the_changelog_has_the_released_versions(tmp_path, capsys):
    assert changelog_section.main(["1.0.0"]) == 0
    assert "### Added" in capsys.readouterr().out
    missing = tmp_path / "CHANGELOG.md"
    missing.write_text(CHANGELOG, encoding="utf-8")
    assert changelog_section.main(["3.0.0", "--file", str(missing)]) == 1


LS_REMOTE = [
    "7557c8d114a6808f6fd71d8329dc388cfa5eb6e9\trefs/tags/v1.0.0",
    "1111111111111111111111111111111111111111\trefs/tags/v1.1.0-rc.1",
    "2222222222222222222222222222222222222222\trefs/tags/v1.1.0",
    "3333333333333333333333333333333333333333\trefs/tags/not-a-version",
]


def test_a_final_release_moves_every_floating_tag():
    assert release_tags.release_tags("1.1.0", LS_REMOTE) == ["1.1.0", "1.1", "1", "latest"]
    assert release_tags.release_tags("1.1.1", LS_REMOTE) == ["1.1.1", "1.1", "1", "latest"]
    assert release_tags.release_tags("2.0.0", LS_REMOTE) == ["2.0.0", "2.0", "2", "latest"]
    assert release_tags.release_tags("1.0.0", []) == ["1.0.0", "1.0", "1", "latest"]


def test_a_prerelease_gets_only_its_exact_tag():
    assert release_tags.release_tags("1.2.0-rc.1", LS_REMOTE) == ["1.2.0-rc.1"]
    assert release_tags.release_tags("2.0.0-beta.3", []) == ["2.0.0-beta.3"]


def test_floating_tags_never_move_backwards():
    # a patch for an older line after 1.1.0: `1` and `latest` stay where they are
    assert release_tags.release_tags("1.0.5", LS_REMOTE) == ["1.0.5", "1.0"]
    assert release_tags.release_tags("1.0.5", [*LS_REMOTE, "x\trefs/tags/v1.0.7"]) == ["1.0.5"]
    # the newest 1.x after 2.0.0 keeps `1`, but `latest` stays on 2.x
    assert release_tags.release_tags("1.2.0", [*LS_REMOTE, "x\trefs/tags/v2.0.0"]) == ["1.2.0", "1.2", "1"]
    # pre-release tags never count as released
    assert release_tags.release_tags("1.1.0", ["x\trefs/tags/v1.2.0-rc.1"]) == ["1.1.0", "1.1", "1", "latest"]


def test_release_tags_cli(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(LS_REMOTE)))
    assert release_tags.main(["1.1.1"]) == 0
    assert capsys.readouterr().out.split() == ["1.1.1", "1.1", "1", "latest"]
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert release_tags.main(["1.1"]) == 2
