"""Offline-first: the API docs are served from bundled files, never from a CDN (air-gapped homelab VLANs)."""
from __future__ import annotations

import re

import httpx

from app.services.ports import InferenceApp

BUNDLED = ["/api/docs/static/favicon-32x32.png", "/api/docs/static/swagger-ui-bundle.js", "/api/docs/static/swagger-ui.css"]


async def test_api_docs_load_only_bundled_assets(client):
    page = await client.get("/api/docs")
    assert page.status_code == 200
    # FastAPI's own page loads cdn.jsdelivr.net and fastapi.tiangolo.com; nothing here may name another host
    assert "http://" not in page.text and "https://" not in page.text
    assert sorted(re.findall(r'(?:src|href)="([^"]+)"', page.text)) == BUNDLED
    assert '"validatorUrl": "none"' in page.text  # no spec URL sent to validator.swagger.io
    for path in BUNDLED:
        asset = await client.get(path)
        assert asset.status_code == 200 and asset.content, path
    assert "url: '/openapi.json'" in page.text and (await client.get("/openapi.json")).status_code == 200
    assert (await client.get("/docs/oauth2-redirect")).status_code == 200


async def test_bundled_docs_stay_off_the_inference_port(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=InferenceApp(app)), base_url="http://api") as api:
        for path in ["/api/docs", *BUNDLED, "/docs/oauth2-redirect"]:
            assert (await api.get(path)).status_code == 404, path
