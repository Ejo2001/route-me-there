""".github/workflows/release.yml and docker-build.yml keep what RELEASING.md promises, which otherwise only a pushed tag
would show: no third-party code, least privilege, each architecture built natively and pushed by digest, and Docker
Hub tags written only once both architectures are pushed."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
RELEASE = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
DOCKER_BUILD = yaml.safe_load((WORKFLOWS / "docker-build.yml").read_text(encoding="utf-8"))
JOBS = RELEASE["jobs"]
BUILDS = {"build-amd64": ("ubuntu-24.04", "linux/amd64"), "build-arm64": ("ubuntu-24.04-arm", "linux/arm64")}


def _strings(node) -> str:
    """Every key and value below node, one per line: for "does this job mention X" checks."""
    if isinstance(node, dict):
        return "\n".join(f"{key}\n{_strings(value)}" for key, value in node.items())
    if isinstance(node, list):
        return "\n".join(_strings(item) for item in node)
    return str(node)


def _keys(node) -> set[str]:
    if isinstance(node, dict):
        return set(map(str, node)).union(*(_keys(value) for value in node.values()))
    if isinstance(node, list):
        return set().union(*(_keys(item) for item in node))
    return set()


def _step(job: str, step_id: str) -> str:
    return next(step for step in JOBS[job]["steps"] if step.get("id") == step_id)["run"]


def test_release_runs_only_for_tags_and_no_third_party_code():
    assert RELEASE[True] == {"push": {"tags": ["v*.*.*"]}}  # PyYAML reads the key `on` as True
    assert "uses" not in _keys(RELEASE)


def test_every_job_has_least_privilege_and_only_pushing_jobs_see_docker_hub():
    assert RELEASE["permissions"] == {}
    assert {name: job["permissions"] for name, job in JOBS.items()} == {
        "verify": {}, "build-amd64": {}, "build-arm64": {}, "merge": {}, "release": {"contents": "write"},
    }
    assert {name for name, job in JOBS.items() if "secrets." in _strings(job)} == {"build-amd64", "build-arm64", "merge"}


@pytest.mark.parametrize("job", BUILDS)
def test_each_architecture_is_built_natively_smoke_tested_and_pushed_by_digest(job):
    runner, platform = BUILDS[job]
    build = JOBS[job]
    assert build["runs-on"] == runner and build["env"]["PLATFORM"] == platform and build["needs"] == "verify"
    assert build["outputs"] == {"digest": "${{ steps.push.outputs.digest }}"}
    names = [step["name"] for step in build["steps"]]
    assert names.index("Smoke-test the image before anything is pushed") < names.index("Log in to Docker Hub")
    push = _step(job, "push")
    assert "push-by-digest=true" in push and "--tag" not in push
    assert "--provenance=mode=max" in push and "type=sbom,generator=$SBOM_SCANNER_IMAGE" in push
    assert "TAGS" not in _strings(build)


def test_both_architectures_run_the_same_steps():
    amd64, arm64 = JOBS["build-amd64"], JOBS["build-arm64"]
    assert amd64["steps"] == arm64["steps"]
    differs = {"name", "runs-on", "env"}
    assert {k: v for k, v in amd64.items() if k not in differs} == {k: v for k, v in arm64.items() if k not in differs}
    assert {k: v for k, v in amd64["env"].items() if k != "PLATFORM"} == {k: v for k, v in arm64["env"].items() if k != "PLATFORM"}


def test_tags_are_written_only_once_both_architectures_are_pushed():
    merge = JOBS["merge"]
    assert sorted(merge["needs"]) == ["build-amd64", "build-arm64", "verify"]
    assert merge["env"]["AMD64_DIGEST"] == "${{ needs.build-amd64.outputs.digest }}"
    assert merge["env"]["ARM64_DIGEST"] == "${{ needs.build-arm64.outputs.digest }}"
    assert [name for name, job in JOBS.items() if "needs.verify.outputs.tags" in _strings(job)] == ["merge"]
    script = _step("merge", "merge")
    # the index is checked (both platforms, both attestations) before the run that writes the tags
    assert script.index("imagetools create --dry-run") < script.index('imagetools create "${args[@]}"')
    assert merge["outputs"] == {"digest": "${{ steps.merge.outputs.digest }}"}
    release = JOBS["release"]
    assert sorted(release["needs"]) == ["merge", "verify"]
    assert release["steps"][0]["env"]["DIGEST"] == "${{ needs.merge.outputs.digest }}"


def test_no_emulation_is_left_in_the_docker_workflows():
    for name in ("release.yml", "docker-build.yml"):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert "binfmt" not in text and "setup-qemu" not in text
    build = DOCKER_BUILD["jobs"]["build"]
    assert build["runs-on"] == "${{ matrix.runner }}"
    matrix = build["strategy"]["matrix"]["include"]
    assert {entry["platform"]: entry["runner"] for entry in matrix} == {"linux/amd64": "ubuntu-24.04", "linux/arm64": "ubuntu-24.04-arm"}
