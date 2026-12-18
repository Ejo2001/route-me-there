"""Several rules per model name, one per request type (migration 0021): every card of the visual builder compiles
to one rule, and the cards of one Incoming Model Request block share its name. A request follows the rule of its name
whose applies_to names its type, else the one without applies_to ("every other request type"), else the "*" rule /
Smart Auto-Routing. The API refuses overlapping request types (409) and saves every card of a name in one
transaction (PUT /api/admin/routes/group). One rule per name with no applies_to routes exactly as before
(test_upgrade_no_regression proves it on a whole 1.1.0 install)."""
from __future__ import annotations

import asyncio

from tests.fakes import AUDIO_CHUNKS, FakeBackend

CHAT = [{"role": "user", "content": "hi"}]
GROUP = "/api/admin/routes/group"


async def _servers(make_backend, fake_transport):
    """An LLM, a second LLM (its backup), a voice server and a second voice server (its backup; both also transcribe
    and draw)."""
    fakes = {
        "llm": fake_transport.add(FakeBackend("llm.local")),
        "llm2": fake_transport.add(FakeBackend("llm2.local")),
        "voice": fake_transport.add(FakeBackend("voice.local", kind="media", media_models=["kokoro"])),
        "voice2": fake_transport.add(FakeBackend("voice2.local", kind="media", media_models=["kokoro"])),
    }
    servers = {
        "llm": await make_backend("llm", base_url="http://llm.local:8080"),
        "llm2": await make_backend("llm2", base_url="http://llm2.local:8080"),
        # what the scopes below name (a rule's applies_to may only name what its servers serve)
        "voice": await make_backend("voice", provider_type="openai_compat", base_url="http://voice.local:8000", capabilities=["stt", "tts", "image"]),
        "voice2": await make_backend("voice2", provider_type="openai_compat", base_url="http://voice2.local:8000", capabilities=["stt", "tts", "image"]),
    }
    return servers, fakes


def _rule(name: str, primary: dict, upstream: str, scope: list[str] | None = None, fallback: dict | None = None, **extra) -> dict:
    body = {"public_model_name": name, "primary_backend_id": primary["id"], "primary_upstream_model": upstream, **extra}
    if scope is not None:
        body["applies_to"] = scope
    if fallback is not None:
        body.update(fallback_backend_id=fallback["id"], fallback_upstream_model=upstream, offline_policy="FALLBACK_MODEL")
    return body


def _speak(client, key, auth_header, model="assistant"):
    return client.post("/v1/audio/speech", json={"model": model, "input": "Hello", "voice": "alloy"}, headers=auth_header(key["raw_key"]))


def _chat(client, key, auth_header, model="assistant"):
    return client.post("/v1/chat/completions", json={"model": model, "messages": CHAT}, headers=auth_header(key["raw_key"]))


async def test_one_name_routes_each_request_type_to_its_own_rule(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    s, f = await _servers(make_backend, fake_transport)
    chat_rule = await make_route(**_rule("assistant", s["llm"], "qwen3", ["chat", "completions"]))
    tts_rule = await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts"]))
    assert chat_rule["applies_to"] == ["chat", "completions"] and tts_rule["applies_to"] == ["tts"]
    key = await make_api_key()
    resp = await _chat(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm" and resp.headers["x-rmt-routing-mode"] == "primary"
    assert f["llm"].requests[-1]["body"]["model"] == "qwen3"
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200 and resp.content == b"".join(AUDIO_CHUNKS) and resp.headers["x-rmt-routed-backend"] == "voice"
    assert f["voice"].requests[-1]["body"]["model"] == "kokoro"
    # a type neither rule names, and no rule without applies_to: nothing else routes it, said plainly
    resp = await client.post("/v1/embeddings", json={"model": "assistant", "input": "x"}, headers=auth_header(key["raw_key"]))
    assert resp.status_code == 400 and resp.json()["error"]["message"] == (
        "Rules 'assistant' apply only to chat / completions / text to speech requests, and nothing else routes /v1/embeddings for 'assistant'."
    )
    # /v1/models lists the name once
    ids = [m["id"] for m in (await client.get("/v1/models", headers=auth_header(key["raw_key"]))).json()["data"]]
    assert ids.count("assistant") == 1


async def test_each_rule_falls_back_for_its_own_request_types(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    s, f = await _servers(make_backend, fake_transport)
    await make_route(**_rule("assistant", s["llm"], "qwen3", ["chat"], fallback=s["llm2"]))
    await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts"], fallback=s["voice2"]))
    key = await make_api_key()
    f["llm"].status = 500
    f["voice"].status = 500
    resp = await _chat(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm2" and resp.headers["x-rmt-fallback-used"] == "true"
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "voice2" and resp.headers["x-rmt-fallback-used"] == "true"
    assert not f["voice2"].requests[0]["path"].endswith("chat/completions") and not any(r["path"].endswith("/audio/speech") for r in f["llm2"].requests)


async def test_the_rule_naming_a_type_wins_over_the_one_without_applies_to(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    s, f = await _servers(make_backend, fake_transport)
    await make_route(**_rule("assistant", s["llm"], "qwen3"))  # every other request type
    await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts"]))
    key = await make_api_key()
    assert (await _speak(client, key, auth_header)).headers["x-rmt-routed-backend"] == "voice"
    for resp in (await _chat(client, key, auth_header), await client.post("/v1/embeddings", json={"model": "assistant", "input": "x"}, headers=auth_header(key["raw_key"]))):
        assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm"


async def test_a_disabled_rule_leaves_its_types_to_the_rule_without_applies_to_then_auto_routing(admin_client, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    s, f = await _servers(make_backend, fake_transport)
    await admin_client.put(f"/api/admin/backends/{s['voice2']['id']}", json={"manual_models": ["assistant"]})
    tts = await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts"], is_enabled=False))
    await make_route(**_rule("assistant", s["llm"], "qwen3", ["chat"]))
    key = await make_api_key()
    # no rule for tts is enabled and none is open-ended: the auto-pool (voice2 lists the name) answers
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "voice2" and resp.headers["x-rmt-routing-mode"] == "auto"
    await admin_client.put(f"/api/admin/routes/{tts['id']}", json={**_rule("assistant", s["voice"], "kokoro", ["tts"]), "is_enabled": True})
    assert (await _speak(client, key, auth_header)).headers["x-rmt-routed-backend"] == "voice"


async def test_a_single_rule_without_applies_to_routes_every_type_as_before(client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    s, f = await _servers(make_backend, fake_transport)
    await make_route(**_rule("assistant", s["llm"], "qwen3"))
    key = await make_api_key()
    for resp in (await _chat(client, key, auth_header), await client.post("/v1/embeddings", json={"model": "assistant", "input": "x"}, headers=auth_header(key["raw_key"]))):
        assert resp.status_code == 200 and resp.headers["x-rmt-routed-backend"] == "llm" and resp.headers["x-rmt-routing-mode"] == "primary"
    # the rule's server cannot speak: the same 400 as before (no capable server), never another server
    resp = await _speak(client, key, auth_header)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "capability_not_supported"


async def test_overlapping_request_types_are_refused(admin_client, make_backend, make_route, fake_transport):
    s, _ = await _servers(make_backend, fake_transport)
    base = await make_route(**_rule("assistant", s["llm"], "qwen3"))
    # a second rule of the name for every request type: refused exactly as a duplicate name always was
    resp = await admin_client.post("/api/admin/routes", json=_rule("assistant", s["llm2"], "qwen3"))
    assert resp.status_code == 409 and resp.json()["detail"] == "public_model_name already exists"
    tts = await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts", "stt"]))
    resp = await admin_client.post("/api/admin/routes", json=_rule("assistant", s["voice2"], "kokoro", ["tts", "image"]))
    assert resp.status_code == 409
    assert resp.json()["detail"] == f"Rule #{tts['id']} for 'assistant' already handles text to speech requests: each request type of a name goes to one rule"
    # renaming another rule into the name with an overlapping scope: refused, and nothing changed
    other = await make_route(**_rule("narrator", s["voice2"], "kokoro", ["tts"]))
    resp = await admin_client.put(f"/api/admin/routes/{other['id']}", json=_rule("assistant", s["voice2"], "kokoro", ["tts"]))
    assert resp.status_code == 409
    assert (await admin_client.get(f"/api/admin/routes/{other['id']}")).json()["public_model_name"] == "narrator"
    # a rename with a free request type is fine; so is an update keeping its own scope
    resp = await admin_client.put(f"/api/admin/routes/{other['id']}", json=_rule("assistant", s["voice2"], "kokoro", ["image"]))
    assert resp.status_code == 200, resp.text
    assert (await admin_client.put(f"/api/admin/routes/{tts['id']}", json=_rule("assistant", s["voice"], "kokoro", ["tts", "stt"]))).status_code == 200
    names = [r["public_model_name"] for r in (await admin_client.get("/api/admin/routes")).json()]
    assert names.count("assistant") == 3 and base["id"]


async def test_a_group_save_swaps_request_types_between_rules_in_one_transaction(admin_client, client, make_backend, make_route, make_api_key, fake_transport, auth_header):
    s, f = await _servers(make_backend, fake_transport)
    first = await make_route(**_rule("assistant", s["llm"], "qwen3", ["chat"]))
    second = await make_route(**_rule("assistant", s["llm2"], "qwen3", ["completions"]))
    swap = {"public_model_name": "assistant", "rules": [
        {**_rule("assistant", s["llm"], "qwen3", ["completions"]), "id": first["id"]},
        {**_rule("assistant", s["llm2"], "qwen3", ["chat"]), "id": second["id"]},
        _rule("assistant", s["voice"], "kokoro", ["tts"]),  # and a new card
    ]}
    resp = await admin_client.put(GROUP, json=swap)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["applies_to"] for r in body["rules"]] == [["completions"], ["chat"], ["tts"]]
    assert [r["id"] for r in body["rules"]][:2] == [first["id"], second["id"]] and body["deleted"] == []
    key = await make_api_key()
    assert (await _chat(client, key, auth_header)).headers["x-rmt-routed-backend"] == "llm2"
    assert (await _speak(client, key, auth_header)).headers["x-rmt-routed-backend"] == "voice"
    # an open-ended rule and a scoped one trade places in one save too, and a card can go in the same save
    trade = {"public_model_name": "assistant", "rules": [
        {**_rule("assistant", s["llm"], "qwen3"), "applies_to": None, "id": first["id"]},  # null: every other type
        {**_rule("assistant", s["llm2"], "qwen3", ["chat", "completions"]), "id": second["id"]},
    ], "delete": [body["rules"][2]["id"]]}
    resp = await admin_client.put(GROUP, json=trade)
    assert resp.status_code == 200, resp.text
    assert "applies_to" not in resp.json()["rules"][0] and resp.json()["deleted"] == [body["rules"][2]["id"]]
    assert len((await admin_client.get("/api/admin/routes")).json()) == 2


async def test_a_group_save_that_fails_anywhere_changes_nothing(admin_client, make_backend, make_route, fake_transport):
    s, _ = await _servers(make_backend, fake_transport)
    keep = await make_route(**_rule("assistant", s["llm"], "qwen3", ["chat"]))
    gone = await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts"]))
    before = (await admin_client.get("/api/admin/routes")).json()
    attempts = [
        # the first card is fine, the second names a server that does not exist (422 before anything is written)
        ({"public_model_name": "assistant", "rules": [{**_rule("assistant", s["llm"], "qwen3", ["completions"]), "id": keep["id"]}, {**_rule("assistant", s["llm2"], "qwen3", ["tts"]), "primary_backend_id": 999}]}, 422),
        # the update and the deletion are written, then two new cards both want every other request type (409)
        ({"public_model_name": "assistant", "rules": [{**_rule("assistant", s["llm"], "qwen3", ["completions"]), "id": keep["id"]}, _rule("assistant", s["llm2"], "qwen3"), _rule("assistant", s["voice2"], "kokoro")], "delete": [gone["id"]]}, 409),
        # the final state overlaps (chat twice) although every single write was fine (409)
        ({"public_model_name": "assistant", "rules": [_rule("assistant", s["llm2"], "qwen3", ["chat", "embeddings"])], "delete": [gone["id"]]}, 409),
        # an id that does not exist (404)
        ({"public_model_name": "assistant", "rules": [{**_rule("assistant", s["llm"], "qwen3", ["chat"]), "id": 9999}]}, 404),
        # a card of another name (422)
        ({"public_model_name": "assistant", "rules": [_rule("narrator", s["voice"], "kokoro", ["tts"])]}, 422),
    ]
    for payload, expected in attempts:
        resp = await admin_client.put(GROUP, json=payload)
        assert resp.status_code == expected, resp.text
        assert (await admin_client.get("/api/admin/routes")).json() == before


async def test_concurrent_saves_of_one_name_never_leave_overlapping_rules(admin_client, make_backend, fake_transport):
    s, _ = await _servers(make_backend, fake_transport)
    one = {"public_model_name": "assistant", "rules": [_rule("assistant", s["llm"], "qwen3"), _rule("assistant", s["voice"], "kokoro", ["tts", "stt"])]}
    two = {"public_model_name": "assistant", "rules": [_rule("assistant", s["llm2"], "qwen3", ["chat"]), _rule("assistant", s["voice2"], "kokoro", ["tts", "image"])]}
    results = await asyncio.gather(admin_client.put(GROUP, json=one), admin_client.put(GROUP, json=two))
    assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
    rules = [r for r in (await admin_client.get("/api/admin/routes")).json() if r["public_model_name"] == "assistant"]
    assert len(rules) == 2
    claimed = [c for r in rules for c in r.get("applies_to") or []]
    assert len(claimed) == len(set(claimed)) and sum("applies_to" not in r for r in rules) <= 1
    # single-rule saves take turns too: three new rules whose request types overlap pairwise, but are never equal (so
    # the database's own unique index cannot tell), saved at once for a fresh name: exactly one is created
    scopes = (["chat", "embeddings"], ["embeddings", "completions"], ["completions", "chat"])
    results = await asyncio.gather(*(admin_client.post("/api/admin/routes", json=_rule("narrator", s["llm2"], "qwen3", scope)) for scope in scopes))
    assert sorted(r.status_code for r in results) == [201, 409, 409], [r.text for r in results]
    assert len([r for r in (await admin_client.get("/api/admin/routes")).json() if r["public_model_name"] == "narrator"]) == 1


async def test_a_group_save_never_deletes_a_rule_of_another_name(admin_client, make_backend, make_route, fake_transport):
    s, _ = await _servers(make_backend, fake_transport)
    mine = await make_route(**_rule("assistant", s["llm"], "qwen3"))
    other = await make_route(**_rule("narrator", s["voice"], "kokoro", ["tts"]))
    before = (await admin_client.get("/api/admin/routes")).json()
    resp = await admin_client.put(GROUP, json={"public_model_name": "assistant", "rules": [{**_rule("assistant", s["llm"], "qwen3"), "id": mine["id"]}], "delete": [other["id"]]})
    assert resp.status_code == 422
    assert resp.json()["detail"] == f"Rule #{other['id']} is a rule for 'narrator', not 'assistant': a group save only deletes rules of its own name"
    assert (await admin_client.get("/api/admin/routes")).json() == before


async def test_a_group_save_names_the_rule_it_left_alone_that_holds_a_request_type(admin_client, make_backend, make_route, fake_transport):
    """A rule of the name the save does not mention keeps its scope: taking the same scope is refused with the rule's
    number and the request type, never the database's bare "already exists"."""
    s, _ = await _servers(make_backend, fake_transport)
    base = await make_route(**_rule("assistant", s["llm"], "qwen3"))
    speech = await make_route(**_rule("assistant", s["voice"], "kokoro", ["tts"]))
    before = (await admin_client.get("/api/admin/routes")).json()
    payload = {"public_model_name": "assistant", "rules": [{**_rule("assistant", s["llm"], "qwen3"), "id": base["id"]}, _rule("assistant", s["voice2"], "kokoro", ["tts"])]}
    resp = await admin_client.put(GROUP, json=payload)
    assert resp.status_code == 409
    assert resp.json()["detail"] == f"Rule #{speech['id']} for 'assistant' already handles text to speech requests: each request type of a name goes to one rule"
    assert (await admin_client.get("/api/admin/routes")).json() == before
