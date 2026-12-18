"""The live test (POST /api/admin/routes/test in every mode, POST /api/admin/routes/test/transcribe) applies a standard
account's own rate limits and token quotas exactly as /v1 does for its keys, and logs each request for the account
like the matching /v1 endpoint, so both draw on one count. Admins have no limits, and a standard user can still test
the saved rules they may use."""
from __future__ import annotations

from sqlalchemy import select

from app.db.models import RequestLog
from tests.fakes import FakeBackend
from tests.test_live_test_modes import CLIP, _media, _result

CHAT = {"model": "model-a", "prompt": "hi"}


async def _bob(client, admin_client, **limits) -> None:
    created = await admin_client.post("/api/admin/users", json={"username": "bob", "password": "bob-password-1", "role": "user", "can_create_keys": True, **limits})
    assert created.status_code == 201, created.text
    await admin_client.post("/api/auth/logout")
    assert (await client.post("/api/auth/login", json={"username": "bob", "password": "bob-password-1"})).status_code == 200


async def _servers(make_backend, fake_transport) -> None:
    fake_transport.add(FakeBackend("llm.local"))
    await make_backend("llm", base_url="http://llm.local:8080")
    await _media(make_backend, fake_transport)


async def test_every_mode_counts_against_the_accounts_request_quota_and_is_logged_like_v1(app, client, admin_client, make_backend, fake_transport):
    await _servers(make_backend, fake_transport)
    await _bob(client, admin_client, rate_limit_rpd=2)
    assert _result(await client.post("/api/admin/routes/test", json=CHAT))["status_code"] == 200
    assert _result(await client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "tts", "prompt": "Hello"}))["status_code"] == 200
    refused = await client.post("/api/admin/routes/test", json={"model": "tts-1", "mode": "image", "prompt": "a cat"})
    assert refused.status_code == 429 and refused.headers["retry-after"] == "3600"
    assert refused.json()["detail"] == "Daily quota of 2 requests exhausted for user 'bob'."
    # speech to text too, before the upload is even read
    refused = await client.post("/api/admin/routes/test/transcribe", data={"model": "whisper-1"}, files={"file": ("a.wav", CLIP, "audio/wav")})
    assert refused.status_code == 429 and "Daily quota of 2 requests" in refused.json()["detail"]
    async with app.state.db.session_factory() as session:
        logged = (await session.execute(select(RequestLog).order_by(RequestLog.id))).scalars().all()
    assert [(row.endpoint, row.public_model_name, row.status_code) for row in logged] == [("chat", "model-a", 200), ("audio.speech", "tts-1", 200)]
    assert {row.user_id for row in logged} == {2} and {row.api_key_id for row in logged} == {None}
    assert logged[0].total_tokens > 0  # tokens counted like a /v1 chat request (estimated without upstream usage)


async def test_the_per_minute_limit_and_token_quotas_are_one_count_with_v1(app, client, admin_client, make_backend, fake_transport, auth_header):
    await _servers(make_backend, fake_transport)
    await _bob(client, admin_client, rate_limit_rpm=2, token_limit_day=1)
    key = (await client.post("/api/admin/keys", json={"name": "bob-key"})).json()
    assert _result(await client.post("/api/admin/routes/test", json=CHAT))["status_code"] == 200  # spends the day's token
    resp = await client.post("/v1/chat/completions", json={"model": "model-a", "messages": [{"role": "user", "content": "hi"}]}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 429 and resp.json()["error"]["message"] == "Daily quota of 1 tokens exhausted for user 'bob'."
    # that /v1 request took the minute's second slot: the live test is refused by the same limiter
    refused = await client.post("/api/admin/routes/test", json=CHAT)
    assert refused.status_code == 429 and refused.json()["detail"] == "Rate limit of 2 requests/min exceeded for user 'bob'."
    assert int(refused.headers["retry-after"]) >= 1


async def test_admins_have_no_limits_and_standard_users_still_test_saved_rules(client, admin_client, make_backend, make_route, fake_transport):
    await _servers(make_backend, fake_transport)
    for _ in range(3):
        assert _result(await admin_client.post("/api/admin/routes/test", json=CHAT))["status_code"] == 200
    llm = next(b for b in (await admin_client.get("/api/admin/backends")).json() if b["name"] == "llm")
    await make_route(public_model_name="assistant", primary_backend_id=llm["id"], primary_upstream_model="model-a")
    await _bob(client, admin_client, rate_limit_rpd=100)
    assert _result(await client.post("/api/admin/routes/test", json={"model": "assistant", "prompt": "hi"}))["status_code"] == 200
