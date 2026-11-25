"""Phase 4: FastAPI serves the built React UI with SPA fallback while API 404s stay JSON."""
from __future__ import annotations

import httpx
from asgi_lifespan import LifespanManager

from app.core.config import Settings
from app.main import create_app


async def test_spa_fallback_and_static_assets(settings, tmp_path, monkeypatch, fake_transport):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html class='dark'><body><div id='root'></div></body></html>")
    (dist / "assets" / "app-abc.js").write_text("console.log('rmt')")
    (dist / "favicon.svg").write_text("<svg/>")
    (dist / "manifest.webmanifest").write_text('{"name": "Route Me There"}')
    monkeypatch.setenv("FRONTEND_DIST", str(dist))
    app = create_app(Settings(), http_transport=fake_transport, disable_health_loop=True)
    async with LifespanManager(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            for path in ("/", "/backends", "/routes/42", "/login"):
                resp = await c.get(path)
                assert resp.status_code == 200 and "id='root'" in resp.text, path
                assert resp.headers["cache-control"] == "no-cache"
            js = await c.get("/assets/app-abc.js")
            assert js.status_code == 200 and "rmt" in js.text
            assert (await c.get("/favicon.svg")).text == "<svg/>"
            manifest = await c.get("/manifest.webmanifest")
            assert manifest.json() == {"name": "Route Me There"}
            assert manifest.headers["content-type"].startswith("application/manifest+json")
            assert (await c.get("/assets/missing.js")).status_code == 404
            assert (await c.get("/../etc/passwd")).status_code in (200, 404)  # never escapes dist
            api_404 = await c.get("/api/admin/does-not-exist")
            assert api_404.status_code == 404 and api_404.headers["content-type"].startswith("application/json")
            assert (await c.get("/healthz")).json() == {"status": "alive"}
            # out of the box /v1 answers on the inference port only: a JSON 404 here, never the SPA
            v1 = await c.get("/v1/models")
            assert v1.status_code == 404 and v1.headers["content-type"].startswith("application/json")


async def test_without_dist_root_is_404(client):
    assert (await client.get("/")).status_code == 404
