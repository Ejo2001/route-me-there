"""An IPv6 address next to a port is bracketed exactly once (`app/core/net.url_host`): the startup banner's URLs, an
emulation listener's bind error, a sleep-safe probe's message and the database URL the setup wizard builds. The guard
at the end fails on an f-string that joins a host and a port by hand."""
from __future__ import annotations

import ast
import errno
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import Settings, reset_settings_cache

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_url_host_brackets_an_ipv6_literal_exactly_once():
    from app.core.net import url_host

    assert url_host("::") == "[::]"
    assert url_host("::1") == "[::1]"
    assert url_host("[::1]") == "[::1]"
    assert url_host("fd00::10") == "[fd00::10]"
    assert url_host("0.0.0.0") == "0.0.0.0"
    assert url_host("192.168.1.10") == "192.168.1.10"
    assert url_host("rmt.local") == "rmt.local"


def test_the_startup_banner_brackets_an_ipv6_bind_address(monkeypatch, tmp_path):
    from app.__main__ import listener_urls

    monkeypatch.setenv("RMT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TLS_ENABLED", "false")
    for host, shown in (("::", "[::]"), ("0.0.0.0", "0.0.0.0"), ("fd00::10", "[fd00::10]")):
        monkeypatch.setenv("HOST", host)
        reset_settings_cache()
        settings = Settings()
        admin, api = listener_urls(settings)
        for url, port in ((admin, settings.effective_port), (api, settings.effective_api_port)):
            assert url == f"http://{shown}:{port}", url
            assert urlsplit(url).port == port  # a URL a client can parse
    reset_settings_cache()


def test_a_listener_error_names_an_ipv6_address_in_brackets():
    from app.services.emulation.listeners import bind_error

    assert bind_error(OSError(errno.EPERM, "Operation not permitted"), "fd00::5", 11434) == "Cannot listen on [fd00::5]:11434: Operation not permitted."
    assert bind_error(OSError(errno.EPERM, "Operation not permitted"), "10.0.0.5", 11434) == "Cannot listen on 10.0.0.5:11434: Operation not permitted."


async def test_a_sleep_safe_probe_names_an_ipv6_server_in_brackets():
    from app.services.health_worker import tcp_probe

    result = await tcp_probe("http://[100::1]:8080", timeout=0.2)  # the IPv6 discard prefix: nothing answers
    assert "tcp [100::1]:8080 unreachable" in result.detail


def test_every_host_and_port_joined_in_an_fstring_goes_through_url_host():
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        if "vendor" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.JoinedStr):
                continue
            values = node.values
            for i in range(len(values) - 2):
                host, colon, port = values[i], values[i + 1], values[i + 2]
                if not (isinstance(host, ast.FormattedValue) and isinstance(colon, ast.Constant) and colon.value == ":" and isinstance(port, ast.FormattedValue)):
                    continue
                host_src, port_src = ast.unparse(host.value), ast.unparse(port.value)
                if "port" in port_src.lower() and "port" not in host_src.lower() and not host_src.startswith("url_host("):
                    offenders.append(f"{path.relative_to(APP_DIR.parent)}:{node.lineno} {{{host_src}}}:{{{port_src}}}")
    assert offenders == [], "join a host and a port as f'{url_host(host)}:{port}'"
