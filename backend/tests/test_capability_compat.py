"""No breaking changes within 1.x: every backend save 1.2.0 accepted is still accepted. The capability matrix only drives
the UI's defaults and adds a warning (`capability_warnings` in the response, and the log) for what it does not offer;
RMT 2.0 will refuse that (CHANGELOG, Deprecated). What 1.2.0 refused stays refused, and so does what is new since
(classification, the tei / infinity provider types) when the matrix does not allow it."""
from __future__ import annotations

import logging

import pytest

from app.db.models import ProviderType
from app.db.provider_matrix import ACCEPTED_IN_1_2_0, CAPABILITIES_1_2_0, PROVIDER_MATRIX

URL = "/api/admin/backends"
# A server as a 1.2.0 client creates one: what its form sent (capabilities left out = the provider's default).
BASE = {"base_url": "http://compat.local:8080", "health_check_path": "/v1/models", "wol_enabled": False}


def _round_trip(listed: dict, name: str) -> dict:
    """A backend as GET returns it, posted back as a new one (a clone)."""
    return {**listed, "name": name}


@pytest.mark.parametrize("provider", [p.value for p in ProviderType])
async def test_a_get_then_post_round_trip_of_any_backend_is_accepted(admin_client, provider):
    created = await admin_client.post(URL, json={**BASE, "name": f"{provider}-plain", "provider_type": provider})
    assert created.status_code == 201, created.text
    listed = (await admin_client.get(f"{URL}/{created.json()['id']}")).json()
    clone = await admin_client.post(URL, json=_round_trip(listed, f"{provider}-clone"))
    assert clone.status_code == 201, clone.text
    assert clone.json()["capabilities"] == listed["capabilities"]


@pytest.mark.parametrize("provider", sorted(ACCEPTED_IN_1_2_0))
async def test_every_capability_1_2_0_accepted_is_still_accepted_with_a_warning(admin_client, provider, caplog):
    accepted = list(ACCEPTED_IN_1_2_0[provider])
    caplog.set_level(logging.WARNING, logger="rmt.backends")
    created = await admin_client.post(URL, json={**BASE, "name": f"{provider}-all", "provider_type": provider, "capabilities": accepted})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["capabilities"] == accepted
    off_matrix = [c for c in accepted if c not in PROVIDER_MATRIX[provider].allowed]
    if off_matrix:
        assert len(body["capability_warnings"]) == len(off_matrix)
        for capability, warning in zip(off_matrix, body["capability_warnings"]):
            assert warning.startswith(f"{provider} servers do not serve {capability} per the capability matrix (")
            assert warning.endswith("saved because RMT 1.x accepts it, RMT 2.0 will refuse it")
        assert [r.getMessage() for r in caplog.records] == [f"backend '{provider}-all': {w}" for w in body["capability_warnings"]]
    else:
        assert "capability_warnings" not in body
    # the same on an update, and a GET -> POST round trip of the result
    listed = (await admin_client.get(f"{URL}/{body['id']}")).json()
    assert "capability_warnings" not in listed  # only a save says it
    updated = await admin_client.put(f"{URL}/{body['id']}", json={"capabilities": accepted[:1]})
    assert updated.status_code == 200, updated.text
    assert (await admin_client.post(URL, json=_round_trip(listed, f"{provider}-clone"))).status_code == 201


async def test_an_update_to_what_1_2_0_accepted_is_accepted_and_warned_about_once(admin_client):
    created = (await admin_client.post(URL, json={**BASE, "name": "llm", "provider_type": "llamacpp"})).json()
    resp = await admin_client.put(f"{URL}/{created['id']}", json={"capabilities": ["chat", "image", "video"]})
    assert resp.status_code == 200, resp.text
    assert [w.split(" per ")[0] for w in resp.json()["capability_warnings"]] == ["llamacpp servers do not serve image", "llamacpp servers do not serve video"]
    # what the server is already sent is not warned about again; an unrelated change says nothing
    resp = await admin_client.put(f"{URL}/{created['id']}", json={"capabilities": ["chat", "image", "video"], "name": "llm2"})
    assert resp.status_code == 200 and "capability_warnings" not in resp.json()


@pytest.mark.parametrize(
    ("provider", "capabilities", "refused"),
    [
        ("anthropic", ["chat", "tts"], "tts"),  # 1.2.0 refused media for Anthropic
        ("piper", ["tts", "chat"], "chat"),  # and anything a media server does not do
        ("whispercpp", ["image"], "image"),
        ("tei", ["chat"], "chat"),  # a provider type added since: the matrix only
        ("llamacpp", ["chat", "classify"], "classify"),  # a capability added since: the matrix only
    ],
)
async def test_what_1_2_0_refused_or_is_new_follows_the_matrix(admin_client, provider, capabilities, refused):
    resp = await admin_client.post(URL, json={**BASE, "name": f"{provider}-no", "provider_type": provider, "capabilities": capabilities})
    assert resp.status_code == 422 and f"{provider} servers cannot serve {refused}" in resp.text


def test_the_1_2_0_table_is_what_1_2_0_accepted():
    """1.2.0 refused media for Anthropic and Gemini and anything else for its three media servers, and nothing for the
    rest of its eleven provider types (it knew no classification)."""
    assert set(ACCEPTED_IN_1_2_0) == {"llamacpp", "vllm", "ollama", "strata", "openai_compat", "openai", "anthropic", "gemini", "piper", "voicebox", "whispercpp"}
    assert CAPABILITIES_1_2_0 == ("chat", "completions", "embeddings", "stt", "tts", "image", "video")
    assert {p: v for p, v in ACCEPTED_IN_1_2_0.items() if v != CAPABILITIES_1_2_0} == {
        "anthropic": ("chat", "completions", "embeddings"), "gemini": ("chat", "completions", "embeddings"),
        "piper": ("tts",), "voicebox": ("stt", "tts"), "whispercpp": ("stt",),
    }
