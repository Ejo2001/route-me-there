"""Upgrade / no-regression proof: a database created by the real Alembic migrations up to 0016 (the last revision of
1.1.0), seeded with servers, keys and rules (Advanced Settings included), is started by the current code (create_all +
schema_sync is the upgrade) and driven through a fixed script of requests. Everything observable is recorded:

* every request each fake upstream received (path, body, headers),
* the client's status, body and X-RMT-* headers,
* the events on the bus,
* the request log rows,
* /v1/models, /api/admin/backends and /api/admin/routes.

The result must equal `tests/data/upgrade_baseline.json`, recorded on main before the media work (1.1.0 + Advanced
Settings, commit 934fd37) with `RMT_RECORD_UPGRADE_BASELINE=1 uv run pytest tests/test_upgrade_no_regression.py`.
The only differences allowed are additive: the `endpoint` field on every request event (it must name the request's
endpoint) and the `capabilities` / `manual_models` fields of a server (they must be the defaults)."""
from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.core.security import SecretBox, hash_api_key, hash_password, load_or_create_secret_key
from app.services.bootstrap import load_gateway_state
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER
from tests.fakes import FakeBackend, default_chunks

BACKEND_DIR = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).parent / "data" / "upgrade_baseline.json"
RECORD = os.environ.get("RMT_RECORD_UPGRADE_BASELINE") == "1"

KEY_MAIN = "rmt-sk-upgrade-main-key-0000000000000"
KEY_LIMITED = "rmt-sk-upgrade-limited-key-00000000000"
KEY_BACKEND = "rmt-sk-upgrade-backend-key-00000000000"
TENANT_SECRET = "tenant-secret-value"
FALLBACK_SECRET = "fallback-secret-value"
ZETA_SECRET = "zeta-secret-value"
DEFAULT_CAPABILITIES = ["chat", "completions", "embeddings"]
NOW = "2026-12-01 10:00:00.000000"

# (name, provider, base_url, discovered models, latency, extra columns)
BACKENDS: list[tuple[str, str, str, list[str], float, dict[str, Any]]] = [
    ("alpha", "vllm", "http://alpha.local:8000", ["model-a", "shared-m"], 12.0, {}),
    ("beta", "anthropic", "https://beta.local", ["claude-opus-4-6"], 40.0, {"api_key": "sk-ant-upgrade"}),
    ("gamma", "ollama", "http://gamma.local:11434", ["llama3:8b"], 5.0, {}),
    ("delta", "openai_compat", "http://delta.local:8000/v1", ["model-d", "shared-m"], 30.0, {}),
    ("epsilon", "llamacpp", "http://epsilon.local:8080", ["bal-m"], 10.0, {}),
    ("zeta", "llamacpp", "http://zeta.local:8080", ["bal-m"], 20.0, {}),
    ("eta", "openai_compat", "http://eta.local:9000", [], 15.0, {"wol_enabled": 1, "mac_address": "AA:BB:CC:DD:EE:FF"}),
    ("theta", "llamacpp", "http://theta.local:8080", ["m-t"], 50.0, {}),
    ("iota", "openai_compat", "http://iota.local:8000", ["m-i"], 8.0, {"max_concurrent_requests": 2}),
    ("kappa", "openai", "https://api.openai.com", ["dall-e-3", "gpt-4o-mini", "tts-1", "whisper-1"], 90.0, {"api_key": "sk-openai-upgrade"}),
    ("lam", "llamacpp", "http://lam.local:8080", ["model-a"], 1.0, {"is_enabled": 0}),
]
BACKEND_ID = {name: index for index, (name, *_rest) in enumerate(BACKENDS, start=1)}


def _settings(box: SecretBox, *params, thinking=None, extra_body=None, headers=None) -> str:
    out: dict[str, Any] = {"v": 1}
    if params:
        out["params"] = [{"name": n, "value": v, "mode": m} for n, v, m in params]
    if thinking:
        out["thinking"] = {"level": thinking[0], "mode": thinking[1]}
    if extra_body:
        out["extra_body"] = extra_body
    if headers:
        out["headers"] = [{"name": n, "value_encrypted": box.encrypt(v)} for n, v in headers.items()]
    return json.dumps(out)


def _seed(url: str, box: SecretBox) -> None:
    """Rows as an RMT 1.1.0 install holds them, written straight into the 0016 schema."""
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        x = conn.execute
        x(sa.text(
            "INSERT INTO users (id, username, password_hash, created_at, updated_at, role) VALUES (1, :u, :p, :t, :t, 'admin')"
        ), {"u": ADMIN_USER, "p": hash_password(ADMIN_PASSWORD), "t": NOW})
        for key_id, raw, name, models, backends in (
            (1, KEY_MAIN, "main", ["*"], ["*"]),
            (2, KEY_LIMITED, "limited", ["tuned", "model-a"], ["*"]),
            (3, KEY_BACKEND, "backend-limited", ["*"], [str(BACKEND_ID["delta"])]),
        ):
            x(sa.text(
                "INSERT INTO api_keys (id, name, key_prefix, key_hash, is_active, created_at, user_id, allowed_models, allowed_backends) "
                "VALUES (:id, :name, :prefix, :hash, 1, :t, 1, :models, :backends)"
            ), {"id": key_id, "name": name, "prefix": raw[7:13], "hash": hash_api_key(raw), "t": NOW, "models": json.dumps(models), "backends": json.dumps(backends)})
        for backend_id, (name, provider, base_url, models, latency, extra) in enumerate(BACKENDS, start=1):
            api_key = extra.get("api_key")
            x(sa.text(
                "INSERT INTO backend_servers (id, name, provider_type, base_url, encrypted_api_key, health_check_path, status, last_latency_ms, "
                "last_checked_at, wol_enabled, mac_address, broadcast_ip, wol_port, wol_timeout_seconds, created_at, updated_at, is_enabled, "
                "discovered_models, models_synced_at, max_concurrent_requests) VALUES (:id, :name, :provider, :url, :key, '/v1/models', 'ONLINE', "
                ":latency, :t, :wol, :mac, '255.255.255.255', 9, 60, :t, :t, :enabled, :models, :t, :limit)"
            ), {
                "id": backend_id, "name": name, "provider": provider, "url": base_url, "key": box.encrypt(api_key) if api_key else None,
                "latency": latency, "t": NOW, "wol": extra.get("wol_enabled", 0), "mac": extra.get("mac_address"),
                "enabled": extra.get("is_enabled", 1), "models": json.dumps(models), "limit": extra.get("max_concurrent_requests"),
            })
        b = BACKEND_ID
        routes = [
            # id, name, mode, primary, primary upstream, fallback, fallback upstream, policy, strategy, timeout, enabled, workspace, primary params, fallback params
            (1, "tuned", "PRIMARY_FALLBACK", b["alpha"], "qwen3-32b", b["beta"], "claude-opus-4-6", "FALLBACK_MODEL", "complete", None, 1, "Default",
             _settings(box, ("temperature", 0.3, "override"), ("top_k", 40, "default"), ("max_tokens", 256, "default"), thinking=("low", "override"),
                       extra_body={"chat_template_kwargs": {"custom_flag": True}, "cache_prompt": True}, headers={"X-Tenant": TENANT_SECRET}),
             _settings(box, ("max_tokens", 512, "override"), thinking=("high", "override"), headers={"X-Fallback": FALLBACK_SECRET})),
            (2, "race-complete", "RACE_FASTEST", None, None, None, None, "FAIL_IMMEDIATELY", "complete", None, 1, "Default", None, None),
            (3, "race-token", "RACE_FASTEST", None, None, None, None, "FAIL_IMMEDIATELY", "token", None, 1, "Default", None, None),
            (4, "race-ping", "RACE_FASTEST", None, None, None, None, "FAIL_IMMEDIATELY", "ping", None, 1, "Lab", None, None),
            (5, "group", "LOAD_BALANCE", None, None, None, None, "FAIL_IMMEDIATELY", "complete", None, 1, "Default", None, None),
            (6, "bal", "BALANCER", None, None, None, None, "FAIL_IMMEDIATELY", "complete", None, 1, "Default", None, None),
            (7, "slow", "PRIMARY_FALLBACK", b["theta"], "m-t", b["iota"], "m-i", "FAIL_IMMEDIATELY", "complete", 0.3, 1, "Default", None, None),
            (8, "*", "PRIMARY_FALLBACK", b["eta"], "*", None, None, "FAIL_IMMEDIATELY", "complete", None, 0, "Default", None, None),
        ]
        for rid, name, mode, primary, pup, fallback, fup, policy, strategy, timeout, enabled, workspace, pparams, fparams in routes:
            x(sa.text(
                "INSERT INTO model_routes (id, public_model_name, routing_mode, primary_backend_id, primary_upstream_model, fallback_backend_id, "
                "fallback_upstream_model, offline_policy, race_strategy, timeout_seconds, is_enabled, workspace, primary_params, fallback_params, "
                "created_at, updated_at) VALUES (:id, :name, :mode, :p, :pup, :f, :fup, :policy, :strategy, :timeout, :enabled, :ws, :pp, :fp, :t, :t)"
            ), {"id": rid, "name": name, "mode": mode, "p": primary, "pup": pup, "f": fallback, "fup": fup, "policy": policy, "strategy": strategy,
                "timeout": timeout, "enabled": enabled, "ws": workspace, "pp": pparams, "fp": fparams, "t": NOW})
        members = [
            (2, b["gamma"], "llama3:8b", _settings(box, ("temperature", 0.9, "override"))), (2, b["delta"], "model-d", None),
            (3, b["gamma"], "llama3:8b", None), (3, b["delta"], "model-d", None),
            (4, b["gamma"], "llama3:8b", None), (4, b["delta"], "model-d", None),
            (5, b["iota"], "m-i", None), (5, b["theta"], "m-t", _settings(box, ("seed", 7, "override"))),
            (6, b["epsilon"], "bal-m", None),
            (6, b["zeta"], "bal-m", _settings(box, extra_body={"cache_prompt": False}, headers={"X-Zeta": ZETA_SECRET})),
        ]
        for route_id, backend_id, upstream, params in members:
            x(sa.text(
                "INSERT INTO model_route_race_targets (route_id, backend_id, upstream_model_name, priority_weight, params) VALUES (:r, :b, :u, 1, :p)"
            ), {"r": route_id, "b": backend_id, "u": upstream, "p": params})
        x(sa.text(
            "INSERT INTO gateway_settings (id, name, created_at, updated_at, allow_v1_on_admin_port, require_api_keys) VALUES (1, 'Upgrade Lab', :t, :t, 1, 1)"
        ), {"t": NOW})
    engine.dispose()


def _alembic(path: Path) -> Config:
    """The project's migrations against `path` (no alembic.ini: its logging setup would reconfigure pytest's)."""
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{path}")
    return config


@pytest.fixture
def database_at_0016(tmp_path, monkeypatch) -> Path:
    """The SQLite file a 1.1.0 install leaves behind: real Alembic revisions up to 0016, then that install's rows. It
    is the file the `app` fixture opens (RMT_DATA_DIR = tmp_path/data), with the data directory's own secret."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "rmt.db"
    command.upgrade(_alembic(path), "0016")
    box = SecretBox(load_or_create_secret_key(data_dir / ".secret_key"))
    _seed(f"sqlite:///{path}", box)
    return path


# ------------------------------------------------------------------ normalisation
_HEX = re.compile(r"[0-9a-f]{16,}")
VOLATILE = {"ts", "created", "ttft_ms", "duration_ms", "latency_ms", "created_at", "updated_at", "last_checked_at", "models_synced_at"}


class Ids:
    """Request ids are random: each is replaced by its order of appearance."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}

    def __call__(self, value: Any) -> Any:
        if not isinstance(value, str) or not value:
            return value
        return self.seen.setdefault(value, f"req-{len(self.seen) + 1}")


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        return _HEX.sub("<hex>", value)
    return value


def _body(response) -> Any:
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        lines = []
        for line in response.text.split("\n"):
            if line.startswith("data: ") and line[6:].startswith("{"):
                lines.append(_clean(json.loads(line[6:])))
            else:
                lines.append(line)
        return lines
    try:
        return _clean(response.json())
    except ValueError:
        return response.text


def _response(response) -> dict[str, Any]:
    headers = {
        k: v for k, v in sorted(response.headers.items())
        if (k.startswith("x-rmt-") and k not in ("x-rmt-request-id", "x-rmt-ttft-ms", "x-rmt-race-ttft-ms")) or k == "content-type"
    }
    return {"status": response.status_code, "headers": headers, "body": _body(response)}


def _event(event: dict[str, Any], ids: Ids, endpoint: str | None) -> dict[str, Any]:
    event = dict(event)
    # Additive since the media foundation: every request event names its endpoint. REQUEST_STARTED always did.
    stated = event.pop("endpoint", None)
    if event.get("type") == "REQUEST_STARTED":
        assert stated == endpoint, event
    elif stated is not None:
        assert stated == endpoint, event
    if "request_id" in event:
        event["request_id"] = ids(event["request_id"])
    return _clean(event)


def _backend_view(item: dict[str, Any]) -> dict[str, Any]:
    item = dict(item)
    # Additive since the media foundation: an upgraded server serves exactly what it always did.
    assert item.pop("capabilities", DEFAULT_CAPABILITIES) == DEFAULT_CAPABILITIES, item
    assert item.pop("manual_models", None) in (None, []), item
    return _clean(item)


LOG_COLUMNS = (
    "public_model_name, upstream_model, routing_mode, routed_backend_id, routed_backend_name, fallback_used, race_candidates_count, "
    "wol_triggered, status_code, prompt_tokens, completion_tokens, total_tokens, tokens_estimated, api_key_id, user_id, request_id, "
    "client_ip, endpoint, streamed, request_content, response_content"
)


# ------------------------------------------------------------------ the script
CHAT = [{"role": "user", "content": "hello"}]


def _chat(model: str, stream: bool = True, **extra) -> dict[str, Any]:
    return {"model": model, "messages": CHAT, "stream": stream, **extra}


async def _settle(app) -> None:
    """Wait until every request has been completed and logged (non-streamed answers log in a background task)."""
    engine = app.state.router_engine
    for _ in range(500):
        if not len(engine.in_flight):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)


async def _run(app, client, fakes: dict[str, FakeBackend], drain) -> dict[str, Any]:
    ids = Ids()
    out: dict[str, Any] = {}
    main = {"Authorization": f"Bearer {KEY_MAIN}"}

    async def step(name: str, method: str, path: str, *, endpoint: str | None = "chat", json_body: Any = None, content: bytes | None = None,
                   headers: dict[str, str] | None = None, before=None, after=None) -> None:
        if before:
            before()
        marks = {host: len(fake.requests) for host, fake in fakes.items()}
        drain()
        kwargs: dict[str, Any] = {"headers": main if headers is None else headers}
        if json_body is not None:
            kwargs["json"] = json_body
        if content is not None:
            kwargs["content"] = content
        response = await client.request(method, path, **kwargs)
        await _settle(app)
        upstream = {
            host: [_clean({"path": r.get("path"), "body": r.get("body"), "headers": r.get("headers"), "auth": r.get("auth")}) for r in fake.requests[marks[host]:]]
            for host, fake in sorted(fakes.items()) if len(fake.requests) > marks[host]
        }
        out[name] = {"response": _response(response), "upstream": upstream, "events": [_event(e, ids, endpoint) for e in drain()]}
        if after:
            after()

    alpha, delta, epsilon, iota = fakes["alpha.local"], fakes["delta.local"], fakes["epsilon.local"], fakes["iota.local"]

    def fail(fake: FakeBackend, status: int):
        return lambda: setattr(fake, "status", status)

    await step("01 chat stream tuned (primary params)", "POST", "/v1/chat/completions", json_body=_chat("tuned"))
    await step("02 chat json tuned (client values)", "POST", "/v1/chat/completions",
               json_body=_chat("tuned", stream=False, temperature=0.7, top_k=5, reasoning_effort="high"))
    await step("03 completions tuned", "POST", "/v1/completions", endpoint="completions", json_body={"model": "tuned", "prompt": "Once", "max_tokens": 9})
    await step("04 tuned falls back to anthropic", "POST", "/v1/chat/completions", json_body=_chat("tuned"), before=fail(alpha, 500), after=fail(alpha, 200))
    await step("05 race complete", "POST", "/v1/chat/completions", json_body=_chat("race-complete"))
    await step("06 race token", "POST", "/v1/chat/completions", json_body=_chat("race-token"))
    await step("07 race ping", "POST", "/v1/chat/completions", json_body=_chat("race-ping"))
    await step("08 group", "POST", "/v1/chat/completions", json_body=_chat("group", stream=False))
    await step("09 group fails over", "POST", "/v1/chat/completions", json_body=_chat("group", stream=False), before=fail(iota, 503), after=fail(iota, 200))
    await step("10 balancer", "POST", "/v1/chat/completions", json_body=_chat("bal"))
    await step("11 balancer fails over to tuned member", "POST", "/v1/chat/completions", json_body=_chat("bal"), before=fail(epsilon, 500), after=fail(epsilon, 200))
    await step("12 timeout switch", "POST", "/v1/chat/completions", json_body=_chat("slow"))
    await step("13 auto-pool stream", "POST", "/v1/chat/completions", json_body=_chat("shared-m"))
    await step("14 auto-pool fails over", "POST", "/v1/chat/completions", json_body=_chat("shared-m", stream=False), before=fail(alpha, 500), after=fail(alpha, 200))
    await step("15 embeddings auto-pool", "POST", "/v1/embeddings", endpoint="embeddings", json_body={"model": "model-a", "input": "vectors"})
    await step("16 openai cloud", "POST", "/v1/chat/completions", json_body=_chat("gpt-4o-mini", stream=False))
    await step("17 unknown model", "POST", "/v1/chat/completions", json_body=_chat("unknown-x"))
    await step("18 model acl", "POST", "/v1/chat/completions", endpoint=None, json_body=_chat("shared-m"), headers={"Authorization": f"Bearer {KEY_LIMITED}"})
    await step("19 backend acl restricts the pool", "POST", "/v1/chat/completions", json_body=_chat("shared-m", stream=False), headers={"Authorization": f"Bearer {KEY_BACKEND}"})
    await step("20 backend acl forbids", "POST", "/v1/chat/completions", endpoint=None, json_body=_chat("model-a"), headers={"Authorization": f"Bearer {KEY_BACKEND}"})
    await step("21 models", "GET", "/v1/models", endpoint=None)
    await step("22 model", "GET", "/v1/models/model-a", endpoint=None)
    await step("23 model missing", "GET", "/v1/models/nope", endpoint=None)
    await step("24 models for the limited key", "GET", "/v1/models", endpoint=None, headers={"Authorization": f"Bearer {KEY_LIMITED}"})

    async def set_sql(statement: str) -> None:
        async with app.state.db.engine.begin() as conn:
            await conn.execute(sa.text(statement))
        await load_gateway_state(app)

    await set_sql("UPDATE model_routes SET is_enabled = 1 WHERE public_model_name = '*'")
    await step("25 catch-all", "POST", "/v1/chat/completions", json_body=_chat("unknown-x"))
    await step("26 catch-all does not take a hosted model's rule", "POST", "/v1/chat/completions", json_body=_chat("tuned", stream=False))
    await step("27 models with a catch-all", "GET", "/v1/models", endpoint=None)
    await set_sql("UPDATE gateway_settings SET smart_auto_routing_enabled = 0")
    await step("28 strict mode with catch-all", "POST", "/v1/chat/completions", json_body=_chat("shared-m", stream=False))
    await set_sql("UPDATE model_routes SET is_enabled = 0 WHERE public_model_name = '*'")
    await step("29 strict mode", "POST", "/v1/chat/completions", json_body=_chat("shared-m"))
    await step("30 strict models", "GET", "/v1/models", endpoint=None)
    await set_sql("UPDATE gateway_settings SET smart_auto_routing_enabled = 1")
    await step("31 missing model", "POST", "/v1/chat/completions", endpoint=None, json_body={"messages": CHAT})
    await step("32 invalid json", "POST", "/v1/chat/completions", endpoint=None, content=b"{nope", headers={**main, "content-type": "application/json"})
    await step("33 no key", "POST", "/v1/chat/completions", endpoint=None, json_body=_chat("tuned"), headers={})
    await step("34 bad key", "POST", "/v1/chat/completions", endpoint=None, json_body=_chat("tuned"), headers={"Authorization": "Bearer rmt-sk-nope"})

    out["admin backends"] = [_backend_view(b) for b in (await client.get("/api/admin/backends")).json()]
    out["admin routes"] = _clean((await client.get("/api/admin/routes")).json())
    async with app.state.db.engine.connect() as conn:
        rows = (await conn.execute(sa.text(f"SELECT {LOG_COLUMNS} FROM request_logs ORDER BY id"))).mappings().all()
    out["request logs"] = [_clean({**dict(row), "request_id": ids(row["request_id"])}) for row in rows]
    return out


def _fakes(transport) -> dict[str, FakeBackend]:
    fakes = {
        "alpha.local": FakeBackend("alpha.local", chunks=default_chunks("qwen3-32b", with_usage=True)),
        "beta.local": FakeBackend("beta.local", kind="anthropic"),
        "gamma.local": FakeBackend("gamma.local", chunks=default_chunks("llama3:8b")),
        "delta.local": FakeBackend("delta.local", ttfb=0.6),
        "epsilon.local": FakeBackend("epsilon.local"),
        "zeta.local": FakeBackend("zeta.local"),
        "eta.local": FakeBackend("eta.local"),
        "theta.local": FakeBackend("theta.local", first_chunk_delay=1.0),
        "iota.local": FakeBackend("iota.local"),
        "api.openai.com": FakeBackend("api.openai.com"),
        "lam.local": FakeBackend("lam.local"),
    }
    for fake in fakes.values():
        transport.add(fake)
    return fakes


async def test_an_upgraded_install_routes_exactly_as_before(database_at_0016, app, admin_client, fake_transport, events):
    fakes = _fakes(fake_transport)
    actual = json.loads(json.dumps(await _run(app, admin_client, fakes, events), default=str))
    secrets = (TENANT_SECRET, FALLBACK_SECRET, ZETA_SECRET)
    # The custom headers did reach their upstreams, and nothing else ever shows them.
    assert all(any(s in json.dumps(v["upstream"]) for v in actual.values() if isinstance(v, dict) and "upstream" in v) for s in secrets)
    for name, value in actual.items():
        visible = {k: v for k, v in value.items() if k != "upstream"} if isinstance(value, dict) else value
        assert not any(s in json.dumps(visible) for s in secrets), name
    if RECORD:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(actual, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        pytest.skip(f"baseline recorded to {BASELINE}")
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert sorted(actual) == sorted(baseline)
    for name in baseline:
        assert actual[name] == baseline[name], name


def test_alembic_upgrades_a_0016_database_to_head_and_back(database_at_0016):
    config = _alembic(database_at_0016)
    engine = sa.create_engine(f"sqlite:///{database_at_0016}")

    def columns(table: str) -> set[str]:
        with engine.connect() as conn:
            return {c["name"] for c in sa.inspect(conn).get_columns(table)}

    command.upgrade(config, "head")
    assert {"capabilities", "manual_models"} <= columns("backend_servers")
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT capabilities, manual_models FROM backend_servers")).all()
    assert len(rows) == len(BACKENDS) and set(rows) == {(None, None)}
    command.downgrade(config, "0016")
    assert not {"capabilities", "manual_models"} & columns("backend_servers")
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM backend_servers")).scalar_one() == len(BACKENDS)
    engine.dispose()
