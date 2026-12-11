""".github/scripts/check_pins.py: the Compose exception for RMT's own image is exactly one file and one tag, and images
that workflow `run:` steps pull (`*_IMAGE` env values) must carry a digest."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
DIGEST = "sha256:" + "a" * 64


def _check_pins() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_pins", REPO / ".github" / "scripts" / "check_pins.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up while they are created
    spec.loader.exec_module(module)
    return module


check_pins = _check_pins()


def _scan(root: Path, files: dict[str, str]):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    report = check_pins.scan(root)  # not a git checkout: every file under root is scanned
    return report.of("error"), report.of("notice")


def _compose(image: str) -> str:
    return f"services:\n  rmt:\n    image: {image}\n"


def test_the_published_image_is_allowed_by_tag_only_in_the_compose_file(tmp_path):
    errors, notices = _scan(tmp_path, {"deploy/docker-compose.yml": _compose("ejo2001/route-me-there:1")})
    assert not errors and [n.path for n in notices] == ["deploy/docker-compose.yml"]
    assert "patches" in notices[0].message


@pytest.mark.parametrize(
    ("name", "image"),
    [
        ("deploy/docker-compose.yml", "ejo2001/route-me-there:latest"),
        ("deploy/docker-compose.yml", "ejo2001/route-me-there:1.1"),
        ("deploy/docker-compose.yml", "docker.io/ejo2001/route-me-there:1"),
        ("deploy/docker-compose.yml", "redis:7"),
        ("examples/docker-compose.yml", "ejo2001/route-me-there:1"),
    ],
)
def test_the_exception_is_narrow(tmp_path, name, image):
    errors, _ = _scan(tmp_path, {name: _compose(image)})
    assert [e.path for e in errors] == [name], errors


def _workflow(workflow_env: str = "", job_env: str = "", step_env: str = "") -> str:
    return (
        "name: x\non: push\n"
        + (f"env:\n  {workflow_env}\n" if workflow_env else "")
        + "jobs:\n  build:\n    runs-on: ubuntu-24.04\n"
        + (f"    env:\n      {job_env}\n" if job_env else "")
        + "    steps:\n      - run: docker run --rm \"$BUILDKIT_IMAGE\"\n"
        + (f"        env:\n          {step_env}\n" if step_env else "")
    )


@pytest.mark.parametrize("level", ["workflow_env", "job_env", "step_env"])
def test_images_pulled_by_run_steps_need_a_digest(tmp_path, level):
    errors, _ = _scan(tmp_path, {".github/workflows/release.yml": _workflow(**{level: "BUILDKIT_IMAGE: moby/buildkit:v0.35.1"})})
    assert len(errors) == 1 and "BUILDKIT_IMAGE" in errors[0].message and "@sha256" in errors[0].message

    pinned = tmp_path / "pinned"
    errors, _ = _scan(pinned, {".github/workflows/release.yml": _workflow(**{level: f"BUILDKIT_IMAGE: moby/buildkit:v0.35.1@{DIGEST}"})})
    assert not errors


def test_other_env_values_are_not_images(tmp_path):
    errors, _ = _scan(tmp_path, {".github/workflows/ci.yml": _workflow(workflow_env="IMAGE_NAME: rmt:ci", job_env="REPOSITORY: docker.io/x/y")})
    assert not errors
