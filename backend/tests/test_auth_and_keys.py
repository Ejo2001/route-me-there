"""Phase 1 tests: security primitives, TLS generation, admin auth, API keys, backend/route CRUD."""
from __future__ import annotations

import time
from datetime import timedelta

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from sqlalchemy import select

from app.core import security
from app.core.tls import ensure_self_signed_cert
from app.db.models import ApiKey, BackendServer, ModelRouteRaceTarget
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER, wizard_headers

SECRET = "unit-test-jwt-secret-that-is-long-enough-for-hs256"


# --------------------------------------------------------------- primitives
def test_argon2_hash_and_verify():
    h = security.hash_password("s3cret")
    assert h.startswith("$argon2")
    assert security.verify_password("s3cret", h)
    assert not security.verify_password("wrong", h)
    assert not security.verify_password("s3cret", "not-a-hash")


def test_fernet_roundtrip_and_randomised_ciphertext():
    box = security.SecretBox("unit-test-secret")
    c1 = box.encrypt("sk-upstream")
    c2 = box.encrypt("sk-upstream")
    assert c1 != c2
    assert box.decrypt(c1) == "sk-upstream" == box.decrypt(c2)
    other = security.SecretBox("different-secret")
    with pytest.raises(ValueError):
        other.decrypt(c1)


def test_api_key_generation_and_hash():
    raw, prefix = security.generate_api_key()
    assert raw.startswith("rmt-sk-")
    assert len(prefix) == 8 and raw[len("rmt-sk-") :].startswith(prefix)
    assert security.hash_api_key(raw) == security.hash_api_key(raw)
    assert len(security.hash_api_key(raw)) == 64
    assert security.display_api_key(prefix) == f"rmt-sk-{prefix}…"


def test_jwt_roundtrip_and_expiry():
    token = security.create_session_token(SECRET, 7, "alice", expires_minutes=60)
    payload = security.decode_session_token(SECRET, token)
    assert payload["sub"] == "7" and payload["username"] == "alice"
    with pytest.raises(jwt.PyJWTError):
        security.decode_session_token(SECRET + "x", token)
    expired = security.create_session_token(SECRET, 7, "alice", expires_minutes=-1)
    with pytest.raises(jwt.ExpiredSignatureError):
        security.decode_session_token(SECRET, expired)


def test_secret_key_persisted(tmp_path):
    f = tmp_path / ".secret_key"
    first = security.load_or_create_secret_key(f)
    assert f.is_file() and len(first) > 32
    assert security.load_or_create_secret_key(f) == first
    assert security.load_or_create_secret_key(f, provided="explicit") == "explicit"


def test_tls_cert_generation(tmp_path):
    cert_dir = tmp_path / "certs"
    cert_path, key_path = ensure_self_signed_cert(cert_dir, extra_hosts=("rmt.example", "192.168.1.50"))
    assert cert_path.is_file() and key_path.is_file()
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    assert key.key_size == 4096
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns = san.get_values_for_type(x509.DNSName)
    ips = [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    assert "localhost" in dns and "rmt.example" in dns
    assert "127.0.0.1" in ips and "192.168.1.50" in ips
    # Second call must reuse the existing files.
    mtime = cert_path.stat().st_mtime
    ensure_self_signed_cert(cert_dir)
    assert cert_path.stat().st_mtime == mtime


# --------------------------------------------------------------- auth
async def test_login_sets_secure_httponly_cookie(client):
    resp = await client.post("/api/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    assert resp.status_code == 200
    assert resp.json()["username"] == ADMIN_USER
    cookie = resp.headers["set-cookie"].lower()
    assert "rmt_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    # TLS disabled in tests -> Secure flag follows TLS_ENABLED
    assert "secure" not in cookie.replace("samesite", "")

    me = await client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["username"] == ADMIN_USER

    out = await client.post("/api/auth/logout")
    assert out.status_code == 200
    client.cookies.clear()
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_cookie_secure_flag_when_tls_enabled(settings, monkeypatch):
    monkeypatch.setenv("TLS_ENABLED", "true")
    from app.core.config import Settings

    s = Settings()
    assert s.effective_cookie_secure is True and s.effective_port == 8443


async def test_login_rejects_bad_credentials_and_rate_limits(client):
    for _ in range(5):
        resp = await client.post("/api/auth/login", json={"username": ADMIN_USER, "password": "nope"})
        assert resp.status_code == 401
    blocked = await client.post("/api/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    assert blocked.status_code == 429
    assert blocked.headers.get("retry-after") == "60"


async def test_admin_endpoints_require_auth(client):
    assert (await client.get("/api/admin/backends")).status_code == 401
    assert (await client.get("/api/admin/routes")).status_code == 401
    assert (await client.get("/api/admin/keys")).status_code == 401


async def test_first_run_setup_flow(settings, monkeypatch):
    monkeypatch.delenv("RMT_ADMIN_USER")
    monkeypatch.delenv("RMT_ADMIN_PASSWORD")
    from asgi_lifespan import LifespanManager
    import httpx

    from app.core.config import Settings
    from app.main import create_app

    application = create_app(Settings())
    async with LifespanManager(application):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t", headers=wizard_headers(application)) as c:
            status = (await c.get("/api/auth/setup-status")).json()
            assert status == {"needs_setup": True, "database_url_forced": False, "database_engine": "sqlite"}
            resp = await c.post("/api/auth/setup", json={"username": "owner", "password": "longpassword1", "gateway_name": "Homelab AI Gateway"})
            assert resp.status_code == 201
            assert (await c.get("/api/auth/me")).json()["username"] == "owner"
            assert (await c.get("/api/auth/setup-status")).json()["needs_setup"] is False
            gateway = await c.get("/api/admin/gateway")
            assert gateway.status_code == 200 and gateway.json()["name"] == "Homelab AI Gateway"
            assert gateway.json()["api_paths"] == ["/v1"] and gateway.json()["database_engine"] == "sqlite"
            assert not (application.state.settings.db_config_file).exists()  # default SQLite: nothing persisted
            again = await c.post("/api/auth/setup", json={"username": "evil", "password": "longpassword1"})
            assert again.status_code == 409


# --------------------------------------------------------------- api keys
async def test_api_key_lifecycle(admin_client, app):
    created = (await admin_client.post("/api/admin/keys", json={"name": "ci", "rate_limit_rpm": 60})).json()
    raw = created["raw_key"]
    assert raw.startswith("rmt-sk-") and created["display_key"].startswith("rmt-sk-")
    assert created["rate_limit_rpm"] == 60 and created["is_active"] is True

    listed = (await admin_client.get("/api/admin/keys")).json()
    assert len(listed) == 1 and "raw_key" not in listed[0]

    async with app.state.db.session_factory() as session:
        row = (await session.execute(select(ApiKey))).scalar_one()
        assert row.key_hash == security.hash_api_key(raw)
        assert raw not in (row.key_hash, row.key_prefix)
        assert len(row.key_prefix) == 8

    patched = await admin_client.patch(f"/api/admin/keys/{created['id']}", json={"clear_rate_limit": True, "name": "ci2"})
    assert patched.json()["rate_limit_rpm"] is None and patched.json()["name"] == "ci2"

    # pausing is the Enabled toggle; revoking deletes the key for good
    paused = await admin_client.patch(f"/api/admin/keys/{created['id']}", json={"is_active": False})
    assert paused.json()["is_active"] is False and len((await admin_client.get("/api/admin/keys")).json()) == 1
    revoked = await admin_client.delete(f"/api/admin/keys/{created['id']}")
    assert revoked.status_code == 204
    assert (await admin_client.get("/api/admin/keys")).json() == []
    async with app.state.db.session_factory() as session:
        assert (await session.execute(select(ApiKey))).scalar_one_or_none() is None
    assert (await admin_client.delete(f"/api/admin/keys/{created['id']}")).status_code == 404
    assert (await admin_client.delete("/api/admin/keys/999")).status_code == 404


# --------------------------------------------------------------- backends
async def test_backend_crud_encrypts_secrets(admin_client, app):
    payload = {
        "name": "gpu-box",
        "provider_type": "vllm",
        "base_url": "http://10.0.0.5:8000/",
        "api_key": "upstream-secret",
        "wol_enabled": True,
        "mac_address": "aa-bb-cc-dd-ee-ff",
        "wol_webhook_url": "https://relay.local/wake",
        "wol_webhook_token": "hook-token",
    }
    resp = await admin_client.post("/api/admin/backends", json=payload)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["base_url"] == "http://10.0.0.5:8000"
    assert body["mac_address"] == "AA:BB:CC:DD:EE:FF"
    assert body["has_api_key"] is True and body["has_webhook_token"] is True
    assert "upstream-secret" not in resp.text and "hook-token" not in resp.text
    assert body["status"] == "OFFLINE"

    async with app.state.db.session_factory() as session:
        row = (await session.execute(select(BackendServer))).scalar_one()
        assert row.encrypted_api_key and "upstream-secret" not in row.encrypted_api_key
        assert app.state.secret_box.decrypt(row.encrypted_api_key) == "upstream-secret"
        assert app.state.secret_box.decrypt(row.encrypted_wol_webhook_token) == "hook-token"

    dup = await admin_client.post("/api/admin/backends", json=payload)
    assert dup.status_code == 409

    upd = await admin_client.put(f"/api/admin/backends/{body['id']}", json={"name": "gpu-box-2", "api_key": ""})
    assert upd.status_code == 200 and upd.json()["name"] == "gpu-box-2" and upd.json()["has_api_key"] is False
    keep = await admin_client.put(f"/api/admin/backends/{body['id']}", json={"wol_port": 7})
    assert keep.json()["wol_port"] == 7 and keep.json()["has_webhook_token"] is True

    bad = await admin_client.post(
        "/api/admin/backends",
        json={"name": "x", "provider_type": "ollama", "base_url": "http://o:11434", "wol_enabled": True},
    )
    assert bad.status_code == 422

    assert (await admin_client.delete(f"/api/admin/backends/{body['id']}")).status_code == 204
    assert (await admin_client.get(f"/api/admin/backends/{body['id']}")).status_code == 404
    assert (await admin_client.get("/api/admin/backends")).json() == []


# --------------------------------------------------------------- routes
async def test_route_crud_primary_fallback_and_race(admin_client, make_backend, app):
    a = await make_backend("a")
    b = await make_backend("b")
    c = await make_backend("c")

    # Validation: upstream model without a primary backend
    bad = await admin_client.post("/api/admin/routes", json={"public_model_name": "m", "primary_upstream_model": "x"})
    assert bad.status_code == 422
    # Validation: FALLBACK_MODEL needs a fallback backend
    bad = await admin_client.post(
        "/api/admin/routes",
        json={"public_model_name": "m", "primary_backend_id": a["id"], "offline_policy": "FALLBACK_MODEL"},
    )
    assert bad.status_code == 422
    # Validation: WAKE_ON_DEMAND needs a WoL-enabled primary
    bad = await admin_client.post(
        "/api/admin/routes",
        json={"public_model_name": "m", "primary_backend_id": a["id"], "offline_policy": "WAKE_ON_DEMAND"},
    )
    assert bad.status_code == 422 and "Wake-on-LAN" in bad.text
    # Validation: race targets on a PRIMARY_FALLBACK route
    bad = await admin_client.post(
        "/api/admin/routes",
        json={"public_model_name": "m", "primary_backend_id": a["id"], "race_targets": [{"backend_id": b["id"], "upstream_model_name": "x"}]},
    )
    assert bad.status_code == 422
    # Validation: unknown backend
    bad = await admin_client.post(
        "/api/admin/routes",
        json={"public_model_name": "m", "primary_backend_id": 999, "primary_upstream_model": "x"},
    )
    assert bad.status_code == 422 and "Unknown backend" in bad.text

    route = await admin_client.post(
        "/api/admin/routes",
        json={
            "public_model_name": "llama-3-70b",
            "primary_backend_id": a["id"],
            "primary_upstream_model": "llama3:70b",
            "fallback_backend_id": b["id"],
            "fallback_upstream_model": "llama3-fallback",
            "offline_policy": "FALLBACK_MODEL",
            "fallback_wake_primary": True,
        },
    )
    assert route.status_code == 201, route.text
    body = route.json()
    assert body["primary_backend_name"] == "a" and body["fallback_backend_name"] == "b"
    assert body["routing_mode"] == "PRIMARY_FALLBACK" and body["race_targets"] == []
    assert body["offline_policy"] == "FALLBACK_MODEL" and body["fallback_wake_primary"] is True
    assert body["fallback_wake_if_sleeping"] is False

    # Passthrough default: upstream model defaults to the public name; unassigned models are allowed
    pt = await admin_client.post("/api/admin/routes", json={"public_model_name": "qwen2:7b", "primary_backend_id": a["id"]})
    assert pt.status_code == 201 and pt.json()["primary_upstream_model"] == "qwen2:7b"
    assert pt.json()["offline_policy"] == "FAIL_IMMEDIATELY"
    virtual = await admin_client.post("/api/admin/routes", json={"public_model_name": "model-x", "routing_mode": "RACE_FASTEST"})
    assert virtual.status_code == 201 and virtual.json()["race_targets"] == []

    dup = await admin_client.post(
        "/api/admin/routes",
        json={"public_model_name": "llama-3-70b", "primary_backend_id": a["id"], "primary_upstream_model": "x"},
    )
    assert dup.status_code == 409

    # Switch to race mode with 3 targets
    upd = await admin_client.put(
        f"/api/admin/routes/{body['id']}",
        json={
            "public_model_name": "llama-3-70b",
            "routing_mode": "RACE_FASTEST",
            "race_targets": [
                {"backend_id": a["id"], "upstream_model_name": "llama3:70b"},
                {"backend_id": b["id"], "upstream_model_name": "llama-3-70b-instruct", "priority_weight": 2},
                {"backend_id": c["id"], "upstream_model_name": "l3"},
            ],
            "fallback_backend_id": c["id"],
            "fallback_upstream_model": "l3",
        },
    )
    assert upd.status_code == 200, upd.text
    targets = upd.json()["race_targets"]
    assert [t["backend_name"] for t in targets] == ["a", "b", "c"]
    assert targets[1]["priority_weight"] == 2

    listed = (await admin_client.get("/api/admin/routes")).json()
    assert len(listed) == 3 and len(listed[0]["race_targets"]) == 3

    # Deleting a backend cascades its race target rows
    assert (await admin_client.delete(f"/api/admin/backends/{c['id']}")).status_code == 204
    async with app.state.db.session_factory() as session:
        remaining = (await session.execute(select(ModelRouteRaceTarget))).scalars().all()
        assert len(remaining) == 2
    after = (await admin_client.get(f"/api/admin/routes/{body['id']}")).json()
    assert after["fallback_backend_id"] is None

    # Deleting the route cascades remaining targets
    assert (await admin_client.delete(f"/api/admin/routes/{body['id']}")).status_code == 204
    async with app.state.db.session_factory() as session:
        assert (await session.execute(select(ModelRouteRaceTarget))).scalars().all() == []


async def test_check_key_runs_the_v1_checks_on_a_key_found_any_way(admin_client, app, make_api_key):
    """`check_key` is what /v1 runs once it found the key of the Authorization header; an emulation acting as a key
    hands it the stored key directly. Same checks, same counting, no request needed."""
    from app.api.v1_proxy import ApiKeyRejected, check_key

    made = await make_api_key("acting", rate_limit_rpm=1, max_uses=5)
    limiter = app.state.api_key_limiter
    async with app.state.db.session_factory() as session:
        key = await session.get(ApiKey, made["id"])
        identity = await check_key(session, key, limiter, "10.0.0.7", count_use=True)
        assert identity.api_key_id == made["id"] and identity.client_ip == "10.0.0.7"
        await session.refresh(key)
        assert key.uses_count == 1 and key.last_ip == "10.0.0.7"
        with pytest.raises(ApiKeyRejected) as rpm:
            await check_key(session, key, limiter, "10.0.0.7", count_use=True)
        assert rpm.value.status == 429
        # a read-only use (like /v1/models) is never counted
        await check_key(session, key, limiter, "10.0.0.7", count_use=False)
        await session.refresh(key)
        assert key.uses_count == 1
        key.is_active = False
        await session.commit()
        with pytest.raises(ApiKeyRejected) as paused:
            await check_key(session, key, limiter, None, count_use=False)
        assert paused.value.status == 401
        with pytest.raises(ApiKeyRejected):
            await check_key(session, None, limiter, None, count_use=False)
