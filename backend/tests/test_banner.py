"""Startup banner: `python -m app` prints it once, listing the admin and inference listeners it is about to open."""
from __future__ import annotations

import io
import logging

import pytest

from app import __main__ as entrypoint
from app.banner import print_banner
from app.core.config import Settings
from app.version import get_version


@pytest.fixture
def listener_env(monkeypatch):
    for name in ("HOST", "PORT", "TLS_ENABLED", "API_PORT", "API_ENABLED", "API_TLS_ENABLED", "RMT_GIT_SHA"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _settings() -> Settings:
    return Settings(_env_file=None)


def _version_line() -> str:
    return f"Route Me There v{get_version()} (dev)"


def test_banner_lists_default_listeners(listener_env):
    assert entrypoint.banner_lines(_settings()) == [_version_line(), "inference  http://0.0.0.0:8000/v1", "admin      https://0.0.0.0:8443"]


def test_banner_follows_configured_ports_and_tls(listener_env):
    for name, value in {"HOST": "10.0.0.5", "PORT": "9443", "API_PORT": "9000", "API_TLS_ENABLED": "true"}.items():
        listener_env.setenv(name, value)
    assert entrypoint.banner_lines(_settings()) == [_version_line(), "inference  https://10.0.0.5:9000/v1", "admin      https://10.0.0.5:9443"]


def test_banner_without_inference_listener_points_v1_at_admin_port(listener_env):
    listener_env.setenv("TLS_ENABLED", "false")
    listener_env.setenv("API_PORT", "0")
    assert entrypoint.banner_lines(_settings()) == [_version_line(), "inference  http://0.0.0.0:8080/v1 (admin port)", "admin      http://0.0.0.0:8080"]


def test_main_prints_the_banner_once(listener_env, monkeypatch):
    settings = _settings()
    printed: list[list[str]] = []

    async def no_serve(servers):
        return None

    monkeypatch.setattr(entrypoint, "get_settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "ensure_data_dir", lambda s: None)
    monkeypatch.setattr(entrypoint, "build_servers", lambda s: [])
    monkeypatch.setattr(entrypoint, "serve", no_serve)
    monkeypatch.setattr(entrypoint, "print_banner", lambda extra=(): printed.append(list(extra)))
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: None)
    entrypoint.main()
    assert printed == [entrypoint.banner_lines(settings)]


def test_banner_is_plain_text_off_a_terminal(listener_env):
    listener_env.delenv("FORCE_COLOR", raising=False)
    out = io.StringIO()
    print_banner(extra=entrypoint.banner_lines(_settings()), stream=out)
    text = out.getvalue()
    assert "\x1b[" not in text
    assert "@-< inference  http://0.0.0.0:8000/v1" in text and "@-< admin      https://0.0.0.0:8443" in text


def test_banner_names_the_version_and_build(listener_env):
    listener_env.setenv("RMT_GIT_SHA", "0123456789abcdef0123456789abcdef01234567")
    out = io.StringIO()
    print_banner(extra=entrypoint.banner_lines(_settings()), stream=out)
    assert f"@-< Route Me There v{get_version()} (0123456)\n" in out.getvalue()
