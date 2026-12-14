"""The version has one source (backend/pyproject.toml) and is shown in the banner, `--version`, the API docs and
GET /api/version (signed-in accounts only; never on the inference port or in /healthz)."""
from __future__ import annotations

import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import httpx
import pytest

from app import __main__ as entrypoint
from app import version as version_module
from app.services.ports import INFERENCE_PORT_ONLY, InferenceApp
from app.version import get_version, product_line, short_sha, to_semver

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
SHA = "0123456789abcdef0123456789abcdef01234567"


def _pyproject_version() -> str:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]


def test_version_comes_from_pyproject():
    assert get_version() == _pyproject_version()
    assert "1.0.0" not in (PYPROJECT.parent / "app" / "main.py").read_text(encoding="utf-8")


def test_unknown_version_when_not_installed(monkeypatch):
    def missing(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(version_module, "distribution_version", missing)
    get_version.cache_clear()
    try:
        assert get_version() == "0.0.0+unknown"
    finally:
        get_version.cache_clear()


def test_pep440_prereleases_are_shown_as_semver():
    assert to_semver("1.1.0rc1") == "1.1.0-rc.1"
    assert to_semver("2.0.0a3") == "2.0.0-alpha.3"
    assert to_semver("2.0.0b10") == "2.0.0-beta.10"
    assert to_semver("1.1.0") == "1.1.0" and to_semver("0.0.0+unknown") == "0.0.0+unknown"


def test_product_line_names_the_build(monkeypatch):
    monkeypatch.delenv("RMT_GIT_SHA", raising=False)
    assert product_line() == f"Route Me There v{get_version()} (dev)"
    monkeypatch.setenv("RMT_GIT_SHA", SHA)
    assert product_line() == f"Route Me There v{get_version()} (0123456)"
    assert short_sha("dev") == "dev" and short_sha("not-a-sha") == "not-a-sha"


def test_dash_dash_version_prints_and_exits_before_reading_the_environment(monkeypatch, capsys):
    monkeypatch.setenv("RMT_GIT_SHA", SHA)
    monkeypatch.setattr(entrypoint, "get_settings", lambda: pytest.fail("--version must not read the settings"))
    with pytest.raises(SystemExit) as exited:
        entrypoint.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out.strip() == f"Route Me There v{get_version()} (0123456)"


async def test_api_version_needs_a_signed_in_account(app, client, admin_client, monkeypatch):
    monkeypatch.setenv("RMT_GIT_SHA", SHA)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as anonymous:
        assert (await anonymous.get("/api/version")).status_code == 401
    resp = await admin_client.get("/api/version")
    assert resp.status_code == 200 and resp.json() == {"version": get_version(), "git_sha": SHA}

    created = await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bobs-password-1", "role": "user"})
    assert created.status_code in (200, 201), created.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as bob:
        assert (await bob.post("/api/auth/login", json={"username": "bob", "password": "bobs-password-1"})).status_code == 200
        resp = await bob.get("/api/version")
        assert resp.status_code == 200 and resp.json()["version"] == get_version()


async def test_version_stays_off_the_inference_port_and_healthz(app, admin_client):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        resp = await api.get("/api/version", cookies=admin_client.cookies)
        assert resp.status_code == 404 and resp.json() == INFERENCE_PORT_ONLY
        assert (await api.get("/healthz")).json() == {"status": "alive"}
    assert (await admin_client.get("/healthz")).json() == {"status": "alive"}


async def test_api_docs_show_the_version(client):
    assert (await client.get("/openapi.json")).json()["info"]["version"] == get_version()
    page = await client.get("/api/docs")
    assert f"<title>RMT - Route Me There v{get_version()} - Swagger UI</title>" in page.text
