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
endpoint) and the `capabilities` / `manual_models` fields of a server (they must be the defaults).

With RMT_TEST_DATABASE_URL set (CI runs this module against PostgreSQL and MySQL service containers), the same
0016 database is built in that server instead of a SQLite file (it is emptied first): the migrations, the startup
upgrade (create_all + schema_sync) and the script then run there, and the result must equal the same baseline
(floats compared to 6 decimals: MySQL stores FLOAT columns in single precision)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import SecretBox, hash_api_key, hash_password, load_or_create_secret_key
from app.db.references import prune_dangling
from app.db.schema_sync import sync_schema, unique_on_public_model_name
from app.services.bootstrap import load_gateway_state
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER
from tests.fakes import FakeBackend, default_chunks

BACKEND_DIR = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).parent / "data" / "upgrade_baseline.json"
RECORD = os.environ.get("RMT_RECORD_UPGRADE_BASELINE") == "1"
# An external database server to run against (postgresql+asyncpg://… or mysql+aiomysql://…), else a SQLite file.
EXTERNAL = os.environ.get("RMT_TEST_DATABASE_URL") or None
pytestmark = pytest.mark.external_db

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


def _run_sync(url: str, fn, *args):
    """`fn(connection, *args)` in one transaction on the database at `url` (an async URL, as RMT uses them)."""
    async def go():
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                return await conn.run_sync(fn, *args)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def sync_url(url: str) -> str:
    """The synchronous driver's URL of a test database (SQLite: the file `database_at_0016` built)."""
    return url.replace("sqlite+aiosqlite://", "sqlite://", 1)


def _drop_everything(conn) -> None:
    """An external test database starts empty: every table (alembic_version included) is dropped."""
    metadata = sa.MetaData()
    metadata.reflect(conn)
    metadata.drop_all(conn)


def _seed(url: str, box: SecretBox) -> None:
    """Rows as an RMT 1.1.0 install holds them, written straight into the 0016 schema."""
    _run_sync(url, _seed_rows, box)


def _seed_rows(conn, box: SecretBox) -> None:
    # SQLite keeps the timestamp text a 1.1.0 install wrote; the other engines take a datetime (MySQL a naive one).
    now: Any = NOW if conn.dialect.name == "sqlite" else datetime(2026, 12, 1, 10, 0, tzinfo=None if conn.dialect.name == "mysql" else timezone.utc)
    x = conn.execute
    x(sa.text(
        "INSERT INTO users (id, username, password_hash, created_at, updated_at, role) VALUES (1, :u, :p, :t, :t, 'admin')"
    ), {"u": ADMIN_USER, "p": hash_password(ADMIN_PASSWORD), "t": now})
    for key_id, raw, name, models, backends in (
        (1, KEY_MAIN, "main", ["*"], ["*"]),
        (2, KEY_LIMITED, "limited", ["tuned", "model-a"], ["*"]),
        (3, KEY_BACKEND, "backend-limited", ["*"], [str(BACKEND_ID["delta"])]),
    ):
        x(sa.text(
            "INSERT INTO api_keys (id, name, key_prefix, key_hash, is_active, created_at, user_id, allowed_models, allowed_backends) "
            "VALUES (:id, :name, :prefix, :hash, :active, :t, 1, :models, :backends)"
        ), {"id": key_id, "name": name, "prefix": raw[7:13], "hash": hash_api_key(raw), "active": True, "t": now, "models": json.dumps(models), "backends": json.dumps(backends)})
    for backend_id, (name, provider, base_url, models, latency, extra) in enumerate(BACKENDS, start=1):
        api_key = extra.get("api_key")
        x(sa.text(
            "INSERT INTO backend_servers (id, name, provider_type, base_url, encrypted_api_key, health_check_path, status, last_latency_ms, "
            "last_checked_at, wol_enabled, mac_address, broadcast_ip, wol_port, wol_timeout_seconds, created_at, updated_at, is_enabled, "
            "discovered_models, models_synced_at, max_concurrent_requests) VALUES (:id, :name, :provider, :url, :key, '/v1/models', 'ONLINE', "
            ":latency, :t, :wol, :mac, '255.255.255.255', 9, 60, :t, :t, :enabled, :models, :t, :limit)"
        ), {
            "id": backend_id, "name": name, "provider": provider, "url": base_url, "key": box.encrypt(api_key) if api_key else None,
            "latency": latency, "t": now, "wol": bool(extra.get("wol_enabled", 0)), "mac": extra.get("mac_address"),
            "enabled": bool(extra.get("is_enabled", 1)), "models": json.dumps(models), "limit": extra.get("max_concurrent_requests"),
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
            "timeout": timeout, "enabled": bool(enabled), "ws": workspace, "pp": pparams, "fp": fparams, "t": now})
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
        "INSERT INTO gateway_settings (id, name, created_at, updated_at, allow_v1_on_admin_port, require_api_keys) VALUES (1, 'Upgrade Lab', :t, :t, :on, :on)"
    ), {"t": now, "on": True})
    if conn.dialect.name == "postgresql":
        # rows written with their ids: the sequences go on after them, as they would have on that install
        for table in ("users", "api_keys", "backend_servers", "model_routes", "gateway_settings"):
            x(sa.text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT MAX(id) FROM {table}))"))


def _alembic(url: str) -> Config:
    """The project's migrations against `url` (no alembic.ini: its logging setup would reconfigure pytest's)."""
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def database_at_0016(tmp_path, monkeypatch) -> str:
    """The database a 1.1.0 install leaves behind: real Alembic revisions up to 0016, then that install's rows. It is
    the database the `app` fixture opens: the SQLite file in RMT_DATA_DIR (tmp_path/data), or RMT_TEST_DATABASE_URL
    (conftest's `settings` points DATABASE_URL at it), with the data directory's own secret. Returns its async URL."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    url = EXTERNAL or f"sqlite+aiosqlite:///{data_dir / 'rmt.db'}"
    if EXTERNAL:
        _run_sync(url, _drop_everything)
    command.upgrade(_alembic(url), "0016")
    box = SecretBox(load_or_create_secret_key(data_dir / ".secret_key"))
    _seed(url, box)
    return url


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

    await set_sql("UPDATE model_routes SET is_enabled = TRUE WHERE public_model_name = '*'")
    await step("25 catch-all", "POST", "/v1/chat/completions", json_body=_chat("unknown-x"))
    await step("26 catch-all does not take a hosted model's rule", "POST", "/v1/chat/completions", json_body=_chat("tuned", stream=False))
    await step("27 models with a catch-all", "GET", "/v1/models", endpoint=None)
    await set_sql("UPDATE gateway_settings SET smart_auto_routing_enabled = FALSE")
    await step("28 strict mode with catch-all", "POST", "/v1/chat/completions", json_body=_chat("shared-m", stream=False))
    await set_sql("UPDATE model_routes SET is_enabled = FALSE WHERE public_model_name = '*'")
    await step("29 strict mode", "POST", "/v1/chat/completions", json_body=_chat("shared-m"))
    await step("30 strict models", "GET", "/v1/models", endpoint=None)
    await set_sql("UPDATE gateway_settings SET smart_auto_routing_enabled = TRUE")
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
    if EXTERNAL:
        actual, baseline = _rounded(actual), _rounded(baseline)
    assert sorted(actual) == sorted(baseline)
    for name in baseline:
        assert actual[name] == baseline[name], name


def _rounded(value: Any) -> Any:
    """Floats to 6 decimals, everywhere in a recorded result (MySQL keeps FLOAT columns in single precision)."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_rounded(v) for v in value]
    return value


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _has_table(conn, table: str) -> bool:
    return sa.inspect(conn).has_table(table)


def _indexes(conn) -> dict[str, tuple[tuple[str, ...], bool]]:
    return {i["name"]: (tuple(i["column_names"]), bool(i["unique"])) for i in sa.inspect(conn).get_indexes("model_routes")}


def test_alembic_upgrades_a_0016_database_to_head_and_back(database_at_0016):
    config = _alembic(database_at_0016)
    url = database_at_0016

    command.upgrade(config, "head")
    assert {"capabilities", "manual_models", "health_check_path_custom"} <= _run_sync(url, _columns, "backend_servers")
    assert {"applies_to", "scope_key"} <= _run_sync(url, _columns, "model_routes")
    rows = _run_sync(url, lambda c: c.execute(sa.text("SELECT capabilities, manual_models, health_check_path_custom FROM backend_servers")).all())
    assert len(rows) == len(BACKENDS) and set(rows) == {(None, None, None)}
    assert set(_run_sync(url, lambda c: c.execute(sa.text("SELECT scope_key FROM model_routes")).scalars().all())) == {""}
    # 0021: the name alone is no longer unique (found by inspecting the database, whatever it was called), the
    # name and the scope together are
    assert _run_sync(url, unique_on_public_model_name) == ([], [])
    indexes = _run_sync(url, _indexes)
    assert indexes["uq_model_routes_name_scope"] == (("public_model_name", "scope_key"), True)
    assert any(columns == ("public_model_name",) and not unique for columns, unique in indexes.values())
    # 0022: the emulation settings (no row: every emulation off) and the request log's source / session detail
    assert {"source", "detail"} <= _run_sync(url, _columns, "request_logs")
    assert _run_sync(url, _has_table, "emulation_settings")
    assert _run_sync(url, lambda c: c.execute(sa.text("SELECT COUNT(*) FROM emulation_settings")).scalar_one()) == 0
    command.downgrade(config, "0016")
    assert not {"source", "detail"} & _run_sync(url, _columns, "request_logs")
    assert not _run_sync(url, _has_table, "emulation_settings")
    assert not {"capabilities", "manual_models", "health_check_path_custom"} & _run_sync(url, _columns, "backend_servers")
    assert not {"applies_to", "scope_key"} & _run_sync(url, _columns, "model_routes")
    assert len(_run_sync(url, unique_on_public_model_name)[0] + _run_sync(url, unique_on_public_model_name)[1]) == 1  # unique again
    assert _run_sync(url, lambda c: c.execute(sa.text("SELECT COUNT(*) FROM backend_servers")).scalar_one()) == len(BACKENDS)


def test_the_startup_upgrade_is_idempotent_and_keeps_one_rule_per_name_and_scope(database_at_0016):
    """What every start of RMT does (schema_sync, every apply_* step), twice over on the upgraded 1.1.0 database: the
    second run changes nothing; then the new rules of a name may share it per request type, never twice per scope."""
    url = database_at_0016
    _run_sync(url, sync_schema)

    def schema(conn):
        return (_columns(conn, "model_routes"), _columns(conn, "backend_servers"), _indexes(conn), _columns(conn, "request_logs"), _columns(conn, "emulation_settings"))

    snapshot = _run_sync(url, schema)
    assert {"source", "detail"} <= snapshot[3] and "kind" in snapshot[4]
    _run_sync(url, sync_schema)
    assert _run_sync(url, schema) == snapshot
    assert _run_sync(url, unique_on_public_model_name) == ([], [])

    def add(conn, scope: str, applies_to: str | None) -> None:
        conn.execute(sa.text(
            "INSERT INTO model_routes (public_model_name, routing_mode, offline_policy, fallback_wake_primary, fallback_wake_if_sleeping, race_strategy, "
            "balanced_models, is_enabled, workspace, applies_to, scope_key, created_at, updated_at) VALUES ('tuned', 'PRIMARY_FALLBACK', 'FAIL_IMMEDIATELY', "
            ":off, :off, 'complete', '[]', :on, 'Default', :applies, :scope, :t, :t)"
        ), {"off": False, "on": True, "applies": applies_to, "scope": scope, "t": datetime(2026, 12, 15, tzinfo=None if conn.dialect.name == "mysql" else timezone.utc)})

    _run_sync(url, add, "tts", '["tts"]')  # "tuned" (scope "") gets a text to speech rule of its own
    with pytest.raises(sa.exc.IntegrityError):
        _run_sync(url, add, "", None)  # a second rule of the name for every other request type
    with pytest.raises(sa.exc.IntegrityError):
        _run_sync(url, add, "tts", '["tts"]')
    assert _run_sync(url, lambda c: c.execute(sa.text("SELECT COUNT(*) FROM model_routes WHERE public_model_name = 'tuned'")).scalar_one()) == 2


# ------------------------------------------------------------------ ids of deleted rows (references.prune_dangling)
CLEANUP = Path(__file__).parent / "data" / "dangling_ids_cleanup.json"


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _seed_dangling(conn, before: dict[str, Any]) -> None:
    now: Any = NOW if conn.dialect.name == "sqlite" else datetime(2026, 12, 1, 10, 0, tzinfo=None if conn.dialect.name == "mysql" else timezone.utc)
    for user in before["users"]:
        conn.execute(sa.text(
            "INSERT INTO users (id, username, password_hash, created_at, updated_at, role, allowed_backends) VALUES (:id, :u, 'x', :t, :t, 'user', :b)"
        ), {"id": user["id"], "u": user["username"], "t": now, "b": json.dumps(user["allowed_backends"])})
    for key in before["api_keys"]:
        raw = f"rmt-sk-dangling-{key['id']}-0000000000000000"
        conn.execute(sa.text(
            "INSERT INTO api_keys (id, name, key_prefix, key_hash, is_active, created_at, user_id, allowed_models, allowed_backends, admin_limits) "
            "VALUES (:id, :name, :prefix, :hash, :active, :t, :owner, '[\"*\"]', :backends, :limits)"
        ), {"id": key["id"], "name": key["name"], "prefix": raw[7:13], "hash": hash_api_key(raw), "active": True, "t": now, "owner": key["user_id"],
            "backends": json.dumps(key["allowed_backends"]), "limits": json.dumps(key["admin_limits"])})
    kiosk = before["gateway_settings"]
    conn.execute(sa.text("UPDATE gateway_settings SET kiosk_shown_users = :shown, kiosk_hidden_keys = :hidden WHERE id = 1"),
                 {"shown": json.dumps(kiosk["kiosk_shown_users"]), "hidden": json.dumps(kiosk["kiosk_hidden_keys"])})
    if conn.dialect.name == "postgresql":
        for table in ("users", "api_keys"):
            conn.execute(sa.text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT MAX(id) FROM {table}))"))


def _id_lists(conn) -> dict[str, Any]:
    """Every registered id list as stored, plus each user's updated_at (a row with nothing to drop is not written)."""
    users = conn.execute(sa.text("SELECT id, allowed_backends, updated_at FROM users ORDER BY id")).all()
    keys = conn.execute(sa.text("SELECT id, allowed_backends, admin_limits FROM api_keys ORDER BY id")).all()
    shown, hidden = conn.execute(sa.text("SELECT kiosk_shown_users, kiosk_hidden_keys FROM gateway_settings WHERE id = 1")).one()
    return {
        "users": {str(i): _json(acl) for i, acl, _ in users},
        "api_keys": {str(i): {"allowed_backends": _json(acl), "admin_limits": _json(limits)} for i, acl, limits in keys},
        "gateway_settings": {"kiosk_shown_users": _json(shown), "kiosk_hidden_keys": _json(hidden)},
        "updated_at": {str(i): str(stamp) for i, _, stamp in users},
    }


@pytest.fixture
def database_with_dangling_ids(database_at_0016, caplog) -> dict[str, Any]:
    """The 1.1.0 database plus rows whose id lists also name rows that do not exist (`before` in CLEANUP), as an install
    that deleted users, keys and servers holds them. Returns the stored lists before the first start."""
    caplog.set_level(logging.INFO, logger="rmt.db")
    _run_sync(database_at_0016, _seed_dangling, json.loads(CLEANUP.read_text(encoding="utf-8"))["before"])
    return _run_sync(database_at_0016, _id_lists)


async def test_the_startup_upgrade_drops_dangling_ids_and_nothing_else(database_with_dangling_ids, app, caplog):
    """Every start of RMT removes ids whose rows are gone from every registered list and keeps every other entry
    ("*", junk, valid ids), in order; a row with nothing to remove is not written; the next start changes nothing."""
    expected = json.loads(CLEANUP.read_text(encoding="utf-8"))["after"]
    async with app.state.db.engine.connect() as conn:
        started = await conn.run_sync(_id_lists)
    assert {k: started[k] for k in ("users", "api_keys", "gateway_settings")} == {k: expected[k] for k in ("users", "api_keys", "gateway_settings")}
    assert started["updated_at"]["1"] == database_with_dangling_ids["updated_at"]["1"]  # the admin's list had nothing to drop
    logged = "removed the ids of deleted rows from " + ", ".join(f"{name} ({n} row(s))" for name, n in expected["rows_changed"].items())
    assert logged in [r.getMessage() for r in caplog.get_records("setup")]

    await app.state.db.init_schema()  # what the next start runs
    async with app.state.db.engine.connect() as conn:
        assert await conn.run_sync(_id_lists) == started


def test_the_upgrade_baseline_holds_no_dangling_id(database_at_0016):
    """The recorded 1.1.0 install (upgrade_baseline.json) only names rows that exist: the startup cleanup leaves it
    exactly as it was, so the no-regression baseline needs no change."""
    _run_sync(database_at_0016, sync_schema)
    before = _run_sync(database_at_0016, _id_lists)

    async def prune() -> dict[str, int]:
        engine = create_async_engine(database_at_0016)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await prune_dangling(session)
        finally:
            await engine.dispose()

    assert set(asyncio.run(prune()).values()) == {0}
    assert _run_sync(database_at_0016, _id_lists) == before


# model_routes at head, for the downgrade tests
ROUTES = sa.table("model_routes", sa.column("id", sa.Integer), sa.column("public_model_name", sa.String), sa.column("applies_to", sa.JSON), sa.column("scope_key", sa.String))


def _rules(conn) -> list:
    return conn.execute(sa.select(ROUTES).order_by(ROUTES.c.id)).all()


def _version(conn) -> str:
    return conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()


def _head(config: Config) -> str:
    """Alembic's head revision, read from the migrations: where a refused downgrade leaves PostgreSQL, whichever
    revision is the newest."""
    return ScriptDirectory.from_config(config).get_current_head()


def test_downgrading_below_0021_is_refused_while_two_rules_share_a_name(database_at_0016):
    """Refused by 0021's step of the downgrade, before it changed a rule: every rule stays as it was. PostgreSQL rolls
    the whole downgrade back and stays at head; SQLite and MySQL / MariaDB stop at 0021, the newer revisions' steps
    already undone (see the next test)."""
    url = database_at_0016
    config = _alembic(url)
    command.upgrade(config, "head")
    _run_sync(url, lambda c: c.execute(
        sa.update(ROUTES).where(ROUTES.c.public_model_name == "group").values(public_model_name="tuned", applies_to=["tts"], scope_key="tts")
    ))
    at_head = _run_sync(url, _rules)
    with pytest.raises(RuntimeError, match=r"Cannot downgrade below 0021: several rules share the model name 'tuned'"):
        command.downgrade(config, "0016")
    assert _run_sync(url, _version) == (_head(config) if url.startswith("postgresql") else "0021")
    assert _run_sync(url, _rules) == at_head


def test_downgrading_below_0019_is_refused_while_a_rule_has_a_scope(database_at_0016):
    """Dropping applies_to would make a scoped rule take every request type: refused (like 0021's shared names), with
    nothing lost; once the scope is cleared the downgrade goes through.

    Where the refused downgrade stops depends on the engine. PostgreSQL has transactional DDL, so Alembic runs the
    whole downgrade in one transaction and the refusal at 0019 rolls back every newer revision's step too: the
    database stays at head, untouched. On SQLite and MySQL / MariaDB Alembic commits after every step, so they stop at 0019."""
    url = database_at_0016
    config = _alembic(url)
    command.upgrade(config, "head")

    def scope(conn):
        conn.execute(sa.update(ROUTES).where(ROUTES.c.public_model_name == "tuned").values(applies_to=["chat"], scope_key="chat"))
        return conn.execute(sa.select(ROUTES.c.id).where(ROUTES.c.public_model_name == "tuned")).scalar_one()

    rid = _run_sync(url, scope)
    at_head = _run_sync(url, _rules)
    with pytest.raises(RuntimeError, match=rf"Cannot downgrade below 0019: 1 rule\(s\) apply to some request types only: #{rid} \('tuned'\)\."):
        command.downgrade(config, "0016")
    assert _run_sync(url, lambda c: c.execute(sa.select(ROUTES.c.applies_to).where(ROUTES.c.id == rid)).scalar_one()) == ["chat"]  # nothing lost
    if url.startswith("postgresql"):
        assert _run_sync(url, _version) == _head(config)
        assert {"applies_to", "scope_key"} <= _run_sync(url, _columns, "model_routes")
        assert "health_check_path_custom" in _run_sync(url, _columns, "backend_servers")
        assert _run_sync(url, _indexes)["uq_model_routes_name_scope"] == (("public_model_name", "scope_key"), True)
        assert _run_sync(url, unique_on_public_model_name) == ([], [])
        assert _run_sync(url, _rules) == at_head
    else:
        assert _run_sync(url, _version) == "0019"
        assert "scope_key" not in _run_sync(url, _columns, "model_routes")
        assert "health_check_path_custom" not in _run_sync(url, _columns, "backend_servers")
    # the admin clears the scope (PostgreSQL keeps scope_key "chat": 0021's downgrade drops it)
    _run_sync(url, lambda c: c.execute(sa.text("UPDATE model_routes SET applies_to = NULL")))
    command.downgrade(config, "0016")
    assert "applies_to" not in _run_sync(url, _columns, "model_routes")


def test_the_startup_upgrade_leaves_every_logged_request_as_it_was_and_every_emulation_off(database_at_0016):
    """0022 on a database with request history: the old rows get NULL `source` / `detail` (they came through /v1),
    and there is no emulation row, so an upgraded install opens no new port."""
    url = database_at_0016

    def log_row(conn) -> None:
        conn.execute(sa.text(
            "INSERT INTO request_logs (timestamp, public_model_name, routing_mode, fallback_used, race_candidates_count, wol_triggered, "
            "status_code, prompt_tokens, completion_tokens, total_tokens, tokens_estimated, endpoint, streamed) VALUES "
            "(:t, 'model-a', 'PRIMARY_FALLBACK', :off, 0, :off, 200, 3, 4, 7, :off, 'chat', :off)"
        ), {"off": False, "t": datetime(2026, 12, 1, 10, 0, tzinfo=None if conn.dialect.name == "mysql" else timezone.utc)})

    _run_sync(url, log_row)
    _run_sync(url, sync_schema)
    rows = _run_sync(url, lambda c: c.execute(sa.text("SELECT public_model_name, total_tokens, source, detail FROM request_logs")).all())
    assert [tuple(r) for r in rows] == [("model-a", 7, None, None)]
    assert _run_sync(url, lambda c: c.execute(sa.text("SELECT COUNT(*) FROM emulation_settings")).scalar_one()) == 0
