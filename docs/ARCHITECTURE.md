# 🏗️ Route Me There: Architecture Deep-Dive

> **Audience:** senior DevOps, SRE and platform engineers who deploy, operate, harden or extend RMT.
> **Scope:** RMT V1 (`version = "1.0.0"` in `backend/pyproject.toml`). Everything described here is implemented in the
> code; file and symbol names are given so every statement can be checked against the source.
>
> **Related:** [README](../README.md) · [Development guide](DEVELOPMENT.md) · [Deployment notes](../deploy/README.md) ·
> [Contributing](../CONTRIBUTING.md) · [`AGENT.md`](../AGENT.md) (the most detailed map of the code, written for coding agents)

## Contents

1. [System Overview](#1-system-overview)
   1. [The big picture](#11-the-big-picture)
   2. [Process model: one event loop, two listeners](#12-process-model-one-event-loop-two-listeners)
   3. [The ASGI stack](#13-the-asgi-stack)
   4. [Startup, application state and background services](#14-startup-application-state-and-background-services)
   5. [Life of a `/v1` request](#15-life-of-a-v1-request)
   6. [Routing resolution and routing modes](#16-routing-resolution-and-routing-modes)
   7. [Upstream transport](#17-upstream-transport)
   8. [Health checks, model discovery and Wake-on-LAN](#18-health-checks-model-discovery-and-wake-on-lan)
   9. [Frontend architecture](#19-frontend-architecture)
   10. [Observability endpoints and metrics](#110-observability-endpoints-and-metrics)
   11. [Per-target Advanced Settings](#111-per-target-advanced-settings)
   12. [Media endpoints: speech, images and video jobs](#112-media-endpoints-speech-images-and-video-jobs)
   13. [Classification: `POST /v1/classify`](#113-classification-post-v1classify)
   14. [The live test for every kind of request](#114-the-live-test-for-every-kind-of-request)
   15. [Emulated providers: Ollama API and Wyoming](#115-emulated-providers-ollama-api-and-wyoming)
2. [Concurrency & Queuing](#2-concurrency--queuing)
   1. [Design goals](#21-design-goals)
   2. [Why not `asyncio.Semaphore`?](#22-why-not-asynciosemaphore)
   3. [Data structures](#23-data-structures)
   4. [Taking a slot: `acquire_slot`](#24-taking-a-slot-acquire_slot)
   5. [Handing slots over: `_drain`](#25-handing-slots-over-_drain)
   6. [Cancellation safety](#26-cancellation-safety)
   7. [How streams are held](#27-how-streams-are-held)
   8. [Clients that hang up](#28-clients-that-hang-up)
   9. [Overflow before queuing](#29-overflow-before-queuing)
   10. [Timeouts and the queue](#210-timeouts-and-the-queue)
   11. [Changing a limit at runtime](#211-changing-a-limit-at-runtime)
   12. [How RMT prevents backend overload: defence in depth](#212-how-rmt-prevents-backend-overload-defence-in-depth)
   13. [Sizing limits for real inference engines](#213-sizing-limits-for-real-inference-engines)
   14. [Event fan-out and back-pressure](#214-event-fan-out-and-back-pressure)
3. [Data Layer](#3-data-layer)
   1. [Supported engines](#31-supported-engines)
   2. [The SQLite implementation](#32-the-sqlite-implementation)
   3. [Schema management](#33-schema-management)
   4. [Data model](#34-data-model)
   5. [The data directory](#35-the-data-directory)
   6. [Path-traversal protections](#36-path-traversal-protections)
   7. [Secrets at rest](#37-secrets-at-rest)
   8. [Why the SQLite deployment is single-replica](#38-why-the-sqlite-deployment-is-single-replica)
   9. [Running several replicas](#39-running-several-replicas)
   10. [Backup and restore](#310-backup-and-restore)
4. [Security & Privacy](#4-security--privacy)
   1. [Security posture at a glance](#41-security-posture-at-a-glance)
   2. [Offline-first and air-gapped operation](#42-offline-first-and-air-gapped-operation)
   3. [Vendored Swagger UI](#43-vendored-swagger-ui)
   4. [Network segmentation: the dual-port contract](#44-network-segmentation-the-dual-port-contract)
   5. [Client identity and X-Forwarded-For spoofing](#45-client-identity-and-x-forwarded-for-spoofing)
   6. [Authentication, sessions and API keys](#46-authentication-sessions-and-api-keys)
   7. [Privacy of prompts and responses](#47-privacy-of-prompts-and-responses)
   8. [Application security rules](#48-application-security-rules)
   9. [TLS](#49-tls)
   10. [Container and Kubernetes hardening](#410-container-and-kubernetes-hardening)
   11. [Supply chain](#411-supply-chain)
   12. [Production hardening checklist](#412-production-hardening-checklist)
5. [Frontend Scaling](#5-frontend-scaling)
   1. [Real-time data flow](#51-real-time-data-flow)
   2. [WebSocket endpoints and frames](#52-websocket-endpoints-and-frames)
   3. [Late joiners, heartbeats and ghost requests](#53-late-joiners-heartbeats-and-ghost-requests)
   4. [The browser side: socket lifecycle and the pure reducer](#54-the-browser-side-socket-lifecycle-and-the-pure-reducer)
   5. [Several replicas behind one topology](#55-several-replicas-behind-one-topology)
   6. [Rendering at scale](#56-rendering-at-scale)
   7. [Layout engine: from a laptop to a 32:9 ultrawide](#57-layout-engine-from-a-laptop-to-a-329-ultrawide)
   8. [Kiosk auto-fit: the camera](#58-kiosk-auto-fit-the-camera)
   9. [Kiosk security model](#59-kiosk-security-model)
   10. [Running a wall display](#510-running-a-wall-display)
- [Appendix A: Event catalogue](#appendix-a-event-catalogue)
- [Appendix B: Operational configuration reference](#appendix-b-operational-configuration-reference)
- [Appendix C: Source map](#appendix-c-source-map)

---

## 1. System Overview

RMT is **one Python process** running **one asyncio event loop** that serves **one FastAPI application** on **two
sockets**. The FastAPI app (an ASGI application) is the gateway: it authenticates OpenAI-compatible requests, picks an
upstream server, holds the request if that server is full or asleep, streams the answer back and publishes every
step to an event bus. A **React + Vite** single-page application, compiled at build time and served by the same
process, draws that event stream as a live topology.

### 1.1 The big picture

```mermaid
flowchart LR
    subgraph clients["Clients on your network"]
        C1["Open WebUI · Cline · Continue<br/>OpenAI SDKs · curl"]
        B1["Admin browser"]
        K1["Wall display / TV<br/>kiosk mode"]
    end
    subgraph rmt["RMT: one process, one event loop, one FastAPI app"]
        direction TB
        L8000["Port 8000: inference listener<br/>InferenceApp allows /v1 and /healthz only"]
        L8443["Port 8443: admin listener, HTTPS<br/>Web UI, /api, WebSockets, /metrics"]
        MW["ASGI middleware<br/>ProxyHeaders, EndpointAlias, optional CORS"]
        AUTH["v1_proxy<br/>API keys, quotas, ACLs"]
        ENG["RouterEngine<br/>rules, fallback, race, balancer"]
        LOAD["BackendLoad<br/>FIFO slots per server"]
        UP["proxy_stream + translators<br/>shared httpx.AsyncClient"]
        HW["HealthWorker<br/>HTTP and TCP probes"]
        WOL["WolService<br/>magic packet, webhook"]
        BUS["Event bus<br/>in-memory or Redis"]
        DB[("SQLite, PostgreSQL or MySQL")]
    end
    subgraph servers["Inference servers"]
        S1["llama.cpp"]
        S2["vLLM, asleep, WoL"]
        S3["Ollama"]
        S4["Anthropic / Gemini, optional"]
    end
    C1 -->|"Bearer rmt-sk-..."| L8000
    B1 --> L8443
    K1 --> L8443
    L8000 --> MW
    L8443 --> MW
    MW --> AUTH --> ENG
    ENG <--> LOAD
    ENG --> UP --> S1 & S2 & S3 & S4
    ENG --> WOL
    WOL -.->|wake| S2
    HW --> DB
    ENG --> DB
    ENG --> BUS --> L8443
```

| Layer | Technology | Where |
|---|---|---|
| Process entrypoint | `python -m app`: two `uvicorn.Server`s in one loop | `backend/app/__main__.py` |
| Web framework | FastAPI on Starlette (ASGI), `FastAPI(debug=False)` | `backend/app/main.py` |
| Upstream HTTP | one shared `httpx.AsyncClient` (connection pool, streaming) | `backend/app/services/bootstrap.py`, `proxy_stream.py` |
| Persistence | SQLAlchemy 2.0 async: `aiosqlite`, `asyncpg`, `aiomysql`; Alembic | `backend/app/db/` |
| Real-time | in-memory pub/sub, optional Redis pub/sub; WebSockets | `services/event_bus.py`, `api/ws.py`, `api/kiosk.py` |
| Web UI | React 18, TypeScript (strict), Vite 6, Tailwind CSS 3, React Flow 12 | `frontend/src/` |
| Packaging | multi-stage Dockerfile, every image pinned by digest; Kustomize `standard` (SQLite) and `ha` (PostgreSQL) paths | `deploy/` |

### 1.2 Process model: one event loop, two listeners

`app/__main__.py` builds one `uvicorn.Config` per listener and runs both servers with
`asyncio.gather(server._serve() for server in servers)`:

| Listener | Setting | Default | TLS | Lifespan | Serves |
|---|---|---|---|---|---|
| **Admin** | `PORT` | `8443` (`8080` when `TLS_ENABLED=false`) | self-signed certificate, generated on first start | **runs** startup and shutdown | everything: Web UI, `/api/*`, WebSockets, `/metrics`, `/healthz`, `/readyz`, `/api/docs` and (if allowed) `/v1` |
| **Inference** | `API_PORT` | `8000` | off unless `API_TLS_ENABLED=true` | `lifespan="off"`; `InferenceApp` answers lifespan messages itself | **only** `/v1/*`, `/api/<slug>/v1/*` and `/healthz` |

The inference listener is disabled (`Settings.effective_api_port is None`) when `API_PORT=0`, `API_ENABLED=false` or
`API_PORT` equals the admin port; the admin listener then always serves `/v1`.

What sharing one process and one loop means in practice:

- **One set of shared state.** Both listeners reach the same database pool, the same `httpx` pool, the same
  `RouterEngine` and the same `BackendLoad`. A concurrency limit is enforced across both ports, not per port.
- **Cooperative scheduling.** A blocking call in any handler stalls both listeners. The request path is therefore
  asynchronous end to end (async SQLAlchemy engines, `httpx.AsyncClient`, `redis.asyncio`), and the topology's CPU /
  memory reading is cached for one second (`HardwareMonitor.SAMPLE_TTL_SECONDS`), so any number of open screens cost
  one reading per second.
- **One shutdown.** `SIGTERM` / `SIGINT` set `should_exit` on both servers. The Kubernetes Deployment allows
  `terminationGracePeriodSeconds: 60` before the pod is killed.
- **Forwarded headers are not Uvicorn's job.** Both `uvicorn.Config`s use `proxy_headers=False`; the application
  resolves `X-Forwarded-*` itself (see [4.5](#45-client-identity-and-x-forwarded-for-spoofing)).
- **Emulation listeners join the same loop.** An emulated provider an admin turns on (Ollama API, Wyoming speech; all
  off by default) is a further listener started and stopped at runtime by `EmulationManager`, inside the admin
  listener's lifespan (see [1.15](#115-emulated-providers-ollama-api-and-wyoming)).

### 1.3 The ASGI stack

Starlette wraps middleware in reverse order of `add_middleware`, so the layer added last in `create_app()` runs first.
The inference socket adds one more wrapper in front of everything:

```text
 inference socket (API_PORT)                     admin socket (PORT)
          │                                              │
   InferenceApp ─── 404 JSON / WebSocket close 1008      │
          │         for anything but /v1, /api/<slug>/v1,│
          │         /healthz; tags scope["rmt_inference_port"]
          └──────────────────────┬───────────────────────┘
                                 ▼
             ProxyHeadersMiddleware     uvicorn's; trusted_hosts = FORWARDED_ALLOW_IPS
                                 ▼
             EndpointAliasMiddleware    /api/<slug>/v1/* → /v1/*; refuses /v1 on the admin
                                 │      port while a dedicated inference listener exists
                                 ▼      and "Allow /v1 on the admin port" is off
             CORSMiddleware             only when CORS_ORIGINS is set
                                 ▼
             FastAPI routers            auth, admin_*, kiosk, v1_proxy, ws, observability,
                                        /api/docs (vendored), SPA fallback
```

### 1.4 Startup, application state and background services

The lifespan runs on the admin listener only (`main.create_app` → `lifespan`):

1. `ensure_data_dir` creates `RMT_DATA_DIR` (default `/data`).
2. The application secret is loaded from `RMT_SECRET_KEY`, else from `$RMT_DATA_DIR/.secret_key`, else generated
   (`secrets.token_urlsafe(48)`) and written with mode `0600`.
3. `SecretBox` derives a Fernet key from that secret (HKDF-SHA256, `info=b"rmt-fernet-v1"`).
4. The login and kiosk rate limiters are created.
5. `db_config.json` (the setup wizard's database choice, URL encrypted) is applied unless `DATABASE_URL` is set.
6. `Database(...).init_schema()` runs `create_all` and `schema_sync` (see [3.3](#33-schema-management)).
7. An admin account is created from `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD` if both are set and no user exists.
8. While no account exists, `announce_setup_code` logs the setup code the wizard asks for (see [4.6](#46-authentication-sessions-and-api-keys)).
9. `bootstrap.start_services` wires the services below and starts the health loop.

| `app.state` attribute | Type | Purpose |
|---|---|---|
| `settings` | `core.config.Settings` | environment configuration (pydantic-settings, `.env` in the working directory) |
| `secret_box` | `core.security.SecretBox` | Fernet encryption of upstream API keys and `db_config.json` |
| `db` | `db.session.Database` | async engine + session factory; hot-swapped by the setup wizard (`swap_database`) |
| `http_client` | `httpx.AsyncClient` | the one upstream connection pool (timeouts in [1.7](#17-upstream-transport)) |
| `event_bus` | `InMemoryEventBus` / `RedisEventBus` | pub/sub feeding the topology WebSockets |
| `metrics` | `services.metrics.Metrics` | Prometheus registry |
| `wol_service` | `services.wol_service.WolService` | magic packets, webhook relays, MAC detection |
| `health_worker` | `services.health_worker.HealthWorker` | background probes and status transitions |
| `router_engine` | `services.router_engine.RouterEngine` | routing; owns `load` (`BackendLoad`) and `in_flight` (`InFlightRequests`) |
| `api_key_limiter` | `api.v1_proxy.ApiKeyRateLimiter` | per-key requests-per-minute window (in memory) |
| `hardware` | `services.hardware.HardwareMonitor` | CPU / memory of the gateway host (psutil, on demand) |
| `gateway`, `gateway_slug` | `GatewayRuntime`, `str` | in-memory mirror of the single `gateway_settings` row |
| `login_limiter`, `kiosk_limiter` | `api.auth.LoginRateLimiter` | attempt windows per client IP (every attempt counts until a success) |

### 1.5 Life of a `/v1` request

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant I as InferenceApp
    participant P as v1_proxy
    participant E as RouterEngine
    participant L as BackendLoad
    participant U as Upstream server
    participant B as Event bus
    C->>I: POST /v1/chat/completions, stream true
    I->>P: path allowed, scope tagged as inference port
    P->>P: authenticate_api_key: expiry, max uses, rpm,<br/>daily and token quotas, user quotas, model ACL
    P->>E: handle(ProxyRequest), watched by _route_while_connected
    E->>B: REQUEST_STARTED
    E->>E: resolve: exact rule, then "*" rule, then Smart Auto-Routing, else 404
    E->>L: acquire_slot(server)
    alt every slot of the server is taken
        L-->>B: REQUEST_QUEUED with position, active, limit
        L-->>E: resumes when a slot is handed over, first come first served
    end
    E->>B: ROUTE_DECISION with server and upstream model
    E->>U: start_upstream: passthrough or translated request
    U-->>E: status and first chunk
    E-->>C: 200 text/event-stream and X-RMT-* headers
    E->>B: STREAM_STARTED
    loop every chunk
        U-->>E: SSE or NDJSON chunk
        E-->>C: SSE line, model name rewritten when emulation is on
    end
    E->>B: STREAM_FINISHED as soon as data [DONE] is sent
    E->>L: release the slot in _record
    E->>B: REQUEST_COMPLETED with tokens and duration, RequestLog row written
```

Authorisation (`api/v1_proxy.py`) happens before any routing: a missing (when keys are required), unknown, paused or
expired key, or one whose owner is disabled, is `401`; a used-up `max_uses` or an exhausted rate or token quota is
`429` (time-window quotas add `Retry-After`); a model or server outside the key's or user's ACL is `403`. With
*Require API keys* off (the default) requests without a key are accepted as `anonymous`; keys that are sent are still
validated.

### 1.6 Routing resolution and routing modes

`RouterEngine.handle` resolves the requested `model` in a fixed order:

1. an enabled **rule** whose public name equals the requested model: of a name's rules, the one whose `applies_to`
   names the request's type, else the one without `applies_to` (see *Handles* below);
2. otherwise the **`*` catch-all rule** (chosen the same way), if one exists (the requested name is passed through
   upstream);
3. otherwise **Smart Auto-Routing** (`GatewaySettings.smart_auto_routing_enabled`, on by default): every enabled server
   whose `discovered_models` contains the name, free servers first, then lowest probe latency, with failover; a
   sleeping Wake-on-LAN candidate is woken when none is online;
4. nothing matches: `404 model_not_found` (`404 model_not_routed` when Smart Auto-Routing is switched off).

**Handles: several rules per name, one per request type.** A rule may handle some request types only
(`model_routes.applies_to`, migration 0019: capability names such as `["tts"]` or `["chat", "completions"]`; NULL =
every request type, which every rule created before keeps). One name may have several rules (migration 0021) as long
as their `applies_to` do not overlap and at most one of them has none: a request follows the rule that names its
type, else the one without `applies_to` ("every other request type"), else the `*` rule / Smart Auto-Routing (the
engine's `pick_rule`). One rule without `applies_to` routes exactly as before. When nothing routes a request of a type
its name's rules leave out, the answer is `400 capability_not_supported` naming them (instead of `404`).

Storage: `model_routes.scope_key` is `applies_to` as one canonical string (`""` = NULL, kept in step by a validator)
and the database keeps (`public_model_name`, `scope_key`) unique (`uq_model_routes_name_scope`) instead of the name
alone, so a second "every request type" rule of a name is refused as it always was. Overlaps between different scopes
are refused by the API (409 naming the rule), which serialises rule writes: a process lock, and the gateway settings
row `SELECT … FOR UPDATE` across replicas. `PUT /api/admin/routes/group` saves every rule of a name in one
transaction (deletions first; the rules being changed let go of their scopes, then take the new ones; the name's
final state is checked before the commit), so a request type can move from one rule to another in one save.
`GET /api/admin/routes` stays a flat list (a name may appear several times, each with its own `applies_to`); the API
returns `applies_to` only while it is set, an update that leaves it out keeps it, and a list of every capability is
stored as NULL.

In the visual builder each rule is a **card**: the first block after an Incoming Model Request (a Route to Server,
Race, Load Balancer, Group or a Timeout block in front). The cards of one name hang off one trigger block, and wiring
a trigger that already has a card into another block adds a card (never a race or a merge). The trigger's *Request
types* chips show only what its wired cards' servers can serve (Chat & completions, Embeddings, Classification, Speech
to text, Text to speech, Images, Video: the union of their capabilities); without a server wired, a hint says to wire
one. Every type shown is on until it is switched off, and then requests of that type for the name follow the `*` rule
or Smart Auto-Routing. Nothing stores them: they are derived from the cards' `applies_to` and their servers, so saved
rules come back exactly as stored. A card handles what its servers serve of what is on, minus what another card has;
its `applies_to` never names a type its servers cannot serve. A single card with every type of its servers on is saved
exactly as before, without the field. Wiring a server switches what it serves on; a type two cards can serve goes to
the more specialised one (whose servers serve fewer types: Piper, not Ollama, gets text to speech), and only for such
types do the cards show *Handles* chips that move it between them. Removing a card drops the types no other card
serves. Switching off a type a saved card's own list names, when that leaves the card handling nothing, asks first;
everything else applies at once (undo takes it back). A stored scope naming a type its server cannot serve is shown
apart, in amber, with *Remove*, and routes as stored until saved. The cables from the trigger and the readout say
what goes down each one ("Text to speech for en_US-lessac → piper"). The model pickers suggest only names of servers
that serve the types the trigger routes, grouped by type and labelled model / voice / classifier. Blocks grey out
servers in their pickers that serve none of what their card handles and warn about servers that would be skipped.

| Routing mode | Visual block | Behaviour |
|---|---|---|
| `PRIMARY_FALLBACK` | Route to Server → If Offline / Fails | primary, then a fallback server or model; offline policies (error, wake and wait, route elsewhere); optional **timeout switch** (`timeout_seconds`) |
| `RACE_FASTEST` | Race Servers | concurrent attempts; the win condition `race_strategy` is `complete` (first full answer, default), `token` (first generated text) or `ping` (first 2xx status); losers are cancelled |
| `LOAD_BALANCE` | Group (Backup Servers) | members ranked by load and responsiveness (`BackendLoad.rank_key`), member-by-member failover, then the rule's fallback |
| `BALANCER` | Load Balancer | the same ranking over the servers wired to the block's `BACKENDS ➔` port |

Before giving up on a server whose stored status is `OFFLINE` or `WAKING` and older than `RECHECK_AFTER_SECONDS`
(5 s), the engine re-probes it (`_confirm_available`), so a server that came back since the last health round is used.

**Capabilities.** A server is only ever sent the endpoints it serves (`BackendServer.capabilities`, see
[1.12](#112-media-endpoints-speech-images-and-video-jobs)). A server without stored capabilities serves chat,
completions and embeddings, which is every server an older RMT knew about, so for those endpoints every filter below
keeps every server:

- an explicit rule leaves out an incapable fallback and incapable members, and skips an incapable primary for its
  fallback; a rule with no capable server at all answers `400 capability_not_supported` naming the capability;
- a `*` rule with no capable server gives way to Smart Auto-Routing (in strict mode it answers that `400` instead);
- Smart Auto-Routing only takes capable servers, and answers the same `400` when the model is hosted only by
  incapable ones.

### 1.7 Upstream transport

- **One connection pool.** `bootstrap.build_http_client` creates a single `httpx.AsyncClient` with explicit
  timeouts: connect **10 s**, read **300 s**, write **30 s**, pool **10 s** (`UPSTREAM_CONNECT_TIMEOUT`,
  `UPSTREAM_READ_TIMEOUT`, `UPSTREAM_WRITE_TIMEOUT`, `UPSTREAM_POOL_TIMEOUT`). The read timeout is long on purpose:
  a local model processing a long prompt can take minutes before its first token.
- **OpenAI-compatible servers** (llama.cpp, vLLM, Ollama `/v1`, OpenAI itself, anything compatible) are proxied
  byte for byte, or line by line when the model name is rewritten or a usage chunk RMT asked for is withheld.
- **Anthropic and Gemini** go through small, auditable translators (`services/translators.py`) to `/v1/messages` and
  `:generateContent` and back, streaming included. No vendor SDK is installed (LiteLLM was removed deliberately).
- **Ollama** starts with its OpenAI endpoint and falls back to the native `/api/*` translator on `404`, `405` or `501`.
- **Model name emulation** (`emulate_requested_model`, on by default) rewrites `"model"` in the JSON body and every
  SSE `data:` line to the name the client asked for. `X-RMT-Requested-Model` and `X-RMT-Upstream-Model` are always
  sent, next to `X-RMT-Routing-Mode`, `X-RMT-Routed-Backend`, `X-RMT-Fallback-Used` and `X-RMT-TTFT-Ms`.
- **Token accounting.** For streams RMT adds `stream_options.include_usage` on the client's behalf (retrying without
  it if a strict server rejects the field), reads OpenAI, Ollama and llama.cpp usage formats, and withholds the
  usage-only chunk the client did not ask for. Without upstream usage, completion tokens are estimated at
  `max(1, characters // 4)`. Counts are always stored as prompt, completion and total.

### 1.8 Health checks, model discovery and Wake-on-LAN

- `HealthWorker` probes every enabled server every `HEALTH_CHECK_INTERVAL_SECONDS` (15 s) with a
  `HEALTH_PROBE_TIMEOUT_SECONDS` (5 s) timeout. A response slower than `HEALTH_DEGRADED_LATENCY_MS` (2000 ms), or an
  upstream that rejects RMT's credentials, marks the server `DEGRADED`. Status changes are published as
  `BACKEND_STATUS` / `BACKEND_LATENCY`; discovered model lists as `MODELS_SYNCED`.
- **Energy safety:** a Wake-on-LAN server is only ever probed with a bare TCP connect (`tcp_probe`) at its own relaxed
  interval, never with an HTTP request. Idle-shutdown timers on the server are not reset, and the health worker never
  imports the WoL service, so a health check can never wake anything.
- **Waking:** when a request needs a sleeping server, `WolService` sends a UDP magic packet (default
  `255.255.255.255:9`) when the server has a MAC address and calls its webhook relay when one is configured,
  `WOL_TRIGGERED` and `WAKING` are published, and the engine holds the request while polling every
  `WOL_POLL_INTERVAL_SECONDS` (2 s) until the server answers or its wake timeout expires. Layer-2 broadcast needs host
  networking, which is why `deploy/docker-compose.yml` uses `network_mode: host`; Kubernetes pods use the webhook
  relay.

### 1.9 Frontend architecture

| Concern | Implementation |
|---|---|
| Build | Vite 6 compiles `frontend/src` into `frontend/dist`: `react`, `flow` (`@xyflow/react`) and `motion` (`framer-motion`) are split into their own chunks (`vite.config.ts`, `manualChunks`) |
| Serving | FastAPI serves `dist` itself: `/assets` as static files and every other non-reserved path as `index.html` (`bootstrap.mount_frontend`, see [3.6](#36-path-traversal-protections)). In the image `dist` lives at `/app/static` (`FRONTEND_DIST`) |
| Routing | React Router 7; `RequireAuth` / `RequireAdmin` wrappers; `/kioskTopology` sits outside `RequireAuth` and has its own passcode screen |
| Auth | `AuthProvider` asks `/api/auth/me` who is signed in; the session JWT lives in an HttpOnly cookie that JavaScript never reads |
| API client | `lib/api.ts`: typed fetch wrappers; `fetch` and the WebSocket only ever talk to the page's own origin |
| Real-time | `hooks/useRealtimeEvents.ts` owns the WebSocket; `lib/events.ts` is a pure reducer over the event stream |
| Canvas | React Flow 12 for the live topology (`components/TopologyGraph.tsx`) and the visual routing builder (`components/FlowCanvas.tsx`, model in `lib/flow.ts`) |
| Styling | Tailwind CSS 3 with locally installed font stacks and bundled `lucide-react` icons; dark and light themes (`lib/theme.ts`) |
| Responsive shell | The navigation measures what fits (full labels → short labels → icons with tooltips → a menu button) instead of fixed breakpoints, since label widths follow the system font and the zoom; the builder's palette stays beside the canvas as a rail of icons on narrower windows, and the canvas refits its view when its width changes |
| Development | `npm run dev` on port 5173 proxies `/api` (WebSockets included), `/v1`, `/metrics`, `/healthz` and `/readyz` to `RMT_DEV_BACKEND` (default `http://127.0.0.1:8080`) |

### 1.10 Observability endpoints and metrics

| Endpoint | Port | Auth | Use |
|---|---|---|---|
| `GET /healthz` | admin and inference | none | liveness: `{"status": "alive"}`, touches nothing else (container `HEALTHCHECK`, Kubernetes `livenessProbe`) |
| `GET /readyz` | admin | none | readiness: pings the database, `503` with the exception class when it is unreachable (Kubernetes `readinessProbe`) |
| `GET /metrics` | admin | **none** | Prometheus text format. Keep the admin port private or restrict this path at your proxy |
| `GET /api/v1/status/summary` | admin | session, a client API key that `/v1` would accept (enabled, not expired, owner not disabled), or public with `STATUS_SUMMARY_PUBLIC=true` | Zabbix-friendly JSON summary |

| Prometheus metric | Type | Labels | Meaning |
|---|---|---|---|
| `rmt_requests_total` | counter | `model`, `backend`, `routing_mode`, `status_code`, `fallback_used` | proxied requests |
| `rmt_active_connections` | gauge | `model`, `backend` | in-flight proxied requests |
| `rmt_request_duration_seconds` | histogram | `model`, `backend` | end-to-end duration |
| `rmt_time_to_first_token_seconds` | histogram | `model`, `backend` | time to the first token / payload |
| `rmt_race_wins_total` | counter | `model`, `backend` | race winners |
| `rmt_race_cancelled_total` | counter | `model`, `backend` | cancelled race losers |
| `rmt_tokens_processed_total` | counter | `model`, `backend`, `direction` | tokens processed |
| `rmt_backend_up` | gauge | `backend`, `provider_type` | `1` online, `0` offline, `2` waking |
| `rmt_wol_triggers_total` | counter | `backend`, `result` | Wake-on-LAN triggers |
| `rmt_emulation_listener_up` | gauge | `kind` | `1` while an emulation listens on this replica |
| `rmt_emulation_connections_active` | gauge | `kind` | open emulation connections (updated every 30 s) |
| `rmt_emulation_rejected_total` | counter | `kind`, `reason` | connections refused at accept (allow-list, connection cap) |

The `model` label is the matched rule's name (`*` for the catch-all rule) or a model a server reported
(`RequestContext.metric_model`), never the free-form name a client sent, so clients cannot add series. A requested
model name longer than 255 characters (the request log's column) is refused with `400` before routing.

### 1.11 Per-target Advanced Settings

Every target that can answer a request (the primary, the fallback, and every race, group and load balancer member)
can carry **Advanced Settings**: things RMT adds to the requests it sends to *that* target, without touching the
client. The typical case is "always switch thinking off for the model Home Assistant uses".

**What a target can set** (`services/target_settings.py`, validated by `TargetSettingsIn` in `api/schemas.py`):

| Setting | Rules |
|---|---|
| Parameters | `temperature` (0–2), `top_p` (0–1), `top_k` (integer ≥ 0), `min_p` (0–1), `max_tokens` (integer ≥ 1), `presence_penalty` and `frequency_penalty` (-2 to 2), `repetition_penalty` (> 0), `seed` (integer), `stop` (a string or up to 4). Each has a mode: `override` always replaces what the client sent, `default` only fills it in when the client sent nothing. |
| Thinking | `off`, `low`, `medium` or `high`, with the same two modes. Chat requests only. |
| Extra body | A JSON object (16 KB at most) merged into the final upstream body **after** translation, with RFC 7386 semantics (`null` removes a key). It may not set `model`, `messages`, `prompt`, `stream` or `stream_options`. Stored in plain text. |
| Custom headers | Up to 20. Names are HTTP tokens and may not be `Authorization`, `Proxy-Authorization`, `X-Api-Key`, `X-Goog-Api-Key`, `Anthropic-Version`, `Cookie`, `Host`, `Content-Length`, `Content-Type`, `Transfer-Encoding`, a hop-by-hop header or anything starting with `X-RMT-`. Values are printable ASCII (no CR / LF), at most 4 KB, and stored encrypted. |

**Storage.** `model_routes.primary_params`, `model_routes.fallback_params` and `model_route_race_targets.params`
(migration 0016) hold a versioned object: `{"v": 1, "params": [...], "thinking": {...}, "extra_body": {...},
"headers": [{"name", "value_encrypted"}]}`. NULL means no settings, and the request goes exactly as it did before.
Header values are encrypted with the application's `SecretBox`, like upstream API keys. The API returns each one as
`"••••••••"` plus a `ref` (`<rule id>:primary|fallback|b<server id>`) saying where it is stored; sending the mask back
(with its `ref`, or on the same target) keeps the stored value, which is how *Copy to all members* and shared blocks
move a value without anyone seeing it. On an update a settings field that is left out is kept and `null` clears it,
so clients that do not know about the feature never wipe it. A rejected header value is never echoed in the `422`.

**Applying them.** `RouterEngine._attempt` receives the settings of the target it is about to try and calls
`target_settings.resolve`, which works on a **deep copy** of the client's payload: one attempt's settings never reach
a fallback, another race candidate or the next group member, and the request log and quotas still see what the
client sent. Embeddings are never touched, and media endpoints get only the custom headers and, for JSON bodies, the
extra body (see [1.12](#112-media-endpoints-speech-images-and-video-jobs)). Parameters a provider
cannot take are not sent: OpenAI answers HTTP 400 to unknown fields (`top_k`, `min_p`, `repetition_penalty`), and the
Anthropic and Gemini translators have nothing to map some of them to. `max_tokens` goes to OpenAI chat as
`max_completion_tokens`. In `override` mode the client's own thinking controls (`reasoning_effort`, `reasoning`,
`think`, `thinking`, `chat_template_kwargs.enable_thinking`) are removed first. The transport then adds the thinking
switch, merges the extra body and sends the custom headers after RMT's own (`proxy_stream.UpstreamOverrides`).

**Thinking, per provider type.** Nothing is ever written into the messages (no `/no_think`). Each mapping was checked
against the server's documentation or source; a model can still ignore it, and the extra body can send whatever a
particular model needs instead.

| Provider type | Off | Low / Medium / High |
|---|---|---|
| `vllm` | `chat_template_kwargs.enable_thinking: false` | `enable_thinking: true` and `reasoning_effort: <level>` |
| `llamacpp` | `enable_thinking: false` and `reasoning_effort: "none"` (honoured since llama.cpp PR #26045) | `enable_thinking: true` (llama.cpp ignores other effort values) |
| `strata`, `openai_compat` | `enable_thinking: false` | `enable_thinking: true` |
| `ollama` (`/v1`) | `reasoning_effort: "none"` | `reasoning_effort: <level>` |
| `ollama` (native `/api/chat` fallback) | `think: false` | `think: "<level>"` |
| `openai` | `reasoning_effort: "none"` (refused with 400 by models that cannot switch reasoning off) | `reasoning_effort: <level>` |
| `anthropic` | `thinking: {"type": "disabled"}` (refused by always-on models) | `thinking: {"type": "adaptive"}` and `output_config: {"effort": <level>}`; Claude 4.5 and older get `{"type": "enabled", "budget_tokens": 2048 / 8192 / 16384}` instead. `temperature` and `top_k` are dropped while thinking. |
| `gemini` | 2.5: `thinkingConfig.thinkingBudget: 0` (2.5 Pro cannot switch off); 3 and later: `thinkingLevel: "MINIMAL"` | 2.5: budget 1024 / 8192 / 24576; 3 and later: `LOW` / `MEDIUM` / `HIGH` |

**Visibility.** `ROUTE_DECISION` carries `applied_params` (the names of what was applied) and `applied_headers` (a
count); header names and values never appear in events, logs, request logs or errors. The topology marks such a leg
`⚙ tuned`, and the kiosk drops both fields, and the mark, whenever it hides model names. Only accounts with
*Manage Model Routes* can change settings; the live test request applies them, for saved rules and unsaved drafts.

### 1.12 Media endpoints: speech, images and video jobs

RMT routes OpenAI-shaped media requests with the same machinery as chat: authorisation, rules, fallbacks, groups,
Wake-on-LAN, the gateway queue, the timeout switch, client-disconnect handling and the topology.

| Endpoint | Body | Capability |
|---|---|---|
| `POST /v1/audio/transcriptions`, `POST /v1/audio/translations` | multipart (`file`, `model`, ...) | `stt` |
| `POST /v1/audio/speech` | JSON (`model`, `input`, `voice`, `speed`, `response_format`, ...) → audio | `tts` |
| `POST /v1/images/generations` | JSON | `image` |
| `POST /v1/images/edits` | multipart (`image`, `image[]`, `mask`, ...) | `image` |
| `POST /v1/videos`, `GET /v1/videos/{id}`, `GET /v1/videos/{id}/content` (**experimental**) | JSON or multipart (`input_reference`) | `video` |

`services/endpoints.py` holds this table; `api/v1_media.py` the handlers (on the inference port and the
`/api/<slug>/v1` alias like every `/v1` route).

**Capabilities.** `BackendServer.capabilities` (migration 0017) lists what a server may be sent: `chat`,
`completions`, `embeddings`, `stt`, `tts`, `image`, `video`. NULL means the provider's default: chat, completions and
embeddings, except for the media providers (`piper`: tts, `whispercpp`: stt, `voicebox`: stt and tts); that meaning
never changes for an existing provider type. What a provider may be given at all is the **capability matrix**
(`app/db/provider_matrix.py`, served read-only at `GET /api/admin/backends/providers`): per provider type the
capabilities its software really serves and RMT can transport (`allowed`), what a new server starts with (`default`),
what NULL means (`implicit`) and why the rest is not offered. Only new saves are checked against it: a new server, a
capability an update adds, or a provider change. Within 1.x the API refuses (422) only what neither the matrix nor
1.2.0 accepted (`ACCEPTED_IN_1_2_0`: media for Anthropic / Gemini, anything a media server does not do; classification
and the `tei` / `infinity` types follow the matrix only); anything else the matrix does not offer is saved with a
`capability_warnings` entry in the response and a log warning (deprecated: RMT 2.0 refuses it). The form only offers
what the matrix allows. A capability stored earlier that the matrix no longer offers stays and is routed as before;
the UI marks it. `BackendServer.manual_models`
lists model or voice names by hand, for servers without a model list (whisper.cpp) or names a list misses. They are
routed and listed on `/v1/models` like discovered ones.

**Routing semantics.** PRIMARY_FALLBACK, LOAD_BALANCE and BALANCER work as for chat. A RACE_FASTEST rule **balances**
media requests over its members instead of racing them (`_route_group(..., race=True)`, `GROUP_SELECTED` with
`race_as_balance: true`), because a race would upload the file to every server and render it several times. The timeout
switch measures time to the first byte of the answer.

**Transport** (`services/multipart.py`, `media_adapters.py`, `media_transport.py`):

- An upload is streamed into a `SpooledTemporaryFile` (in memory up to 1 MiB, then on disk) and refused with `413`
  above `MAX_UPLOAD_MB` (default 25; the declared `Content-Length` is checked first, then the bytes as they arrive).
  The parts are located by their boundary, in a worker thread (`asyncio.to_thread`) so a large upload read back from
  disk never holds up the event loop, and only small text fields are read. Every attempt re-emits the upload from
  the spool, part by part, with `model` set to the upstream name, so a fallback or the next group member gets a fresh
  body and file contents go upstream byte for byte. Part headers are rebuilt, never forwarded: each part gets a
  `Content-Disposition` made from the name and filename RMT parsed, plus its own `Content-Type`, so the server reads
  the same fields RMT checked the model ACL and routed on. Headers that parsers read differently (a repeated
  `Content-Disposition` header or parameter, an RFC 2231 `name*=` / `filename*=`, a control character, a quote or
  backslash in a name or filename, so the rebuilt headers never contain a quoted-pair escape) and a second
  `model` field are a `400 invalid_upload` before anything is routed. The client's boundary is never sent either:
  every attempt's body gets a random boundary of RMT's own (`rmt-` + 32 hex), checked against every part (headers,
  values, file contents, in a worker thread) before the request is built and drawn again if any part contains it.
  Whatever a part carries, a line starting with the client's `--boundary` included, is then content to the server,
  whichever delimiters its parser accepts. An upload that cannot be re-sent (three drawn boundaries all found in it)
  is a `400 invalid_upload`, finished like any routing error: `REQUEST_FAILED` and a request log row. The spool is
  closed when routing ends.
- JSON media bodies (speech, image generation, a JSON video job) are parsed in memory, so they have their own cap,
  `MAX_JSON_BODY_KB` (default 1024), checked like the upload cap (`413 body_too_large`). A body that does not parse,
  nested too deep included, is a `400 invalid_json`.
- The answer streams back with the upstream status and `Content-Type`, with `X-Content-Type-Options: nosniff` so a
  browser takes that type as declared; nothing is buffered, parsed or rewritten (no model emulation for media). A
  server that breaks off mid-file ends the response without its last chunk, so the client sees a truncated download,
  never a complete-looking one; RMT logs one warning (`MediaStreamAborted`, whose Uvicorn traceback
  `bootstrap.quiet_aborted_media_streams` filters out) and the request log row says `502`. `X-RMT-*` headers are sent as for chat. Video job objects are the exception: they are
  read whole so RMT can hand out its own job id.
- A `MediaAdapter` per provider type builds each attempt. The default passes OpenAI-shaped requests through, which
  covers Speaches, faster-whisper-server, openedai-speech, Kokoro-FastAPI, LocalAI and OpenAI (`openai_compat` /
  `openai`). Three provider types speak their server's own API, each checked against its source:

| Provider type | Server | Mapping |
|---|---|---|
| `piper` | piper1-gpl HTTP server (port 5000) | speech → `POST /synthesize` (`input` → `text`, the routed upstream model → `voice`, `speed` → `length_scale = 1/speed`). A Piper voice is a model, so the request's own `voice` is ignored and the model ACL and the rules decide which voice speaks; WAV only, any other `response_format` is a `400` before anything is sent; voices from `GET /voices` |
| `voicebox` | Voicebox (port 17493) | its OpenAI routes `/v1/audio/speech` and `/v1/audio/transcriptions`; on `404` / `405` / `501` (older builds) the native `/generate/stream` (`voice` → `profile_id`, WAV only) and `/transcribe` (`response_format` → `format`; a `202` while its model downloads fails over) |
| `whispercpp` | whisper.cpp server (port 8080) | transcriptions and translations → `POST /inference` (`model` dropped, `translate=true|false`, `language=auto` unless given, since its own default is English); no model list, so names go in the manual list |

`speed` on `/v1/audio/speech` must be a number from 0.25 to 4.0 (OpenAI's range) and is checked before routing, so no
adapter ever sees another value.

**Advanced Settings on media.** Parameters and thinking stay chat / completions only. A target's **custom headers**
apply to every media request and its **extra body** to JSON media bodies (never to an upload's fields), on the same
per-attempt copy, after the adapter's mapping; it never replaces the text being spoken. Typical use:
`{"response_format": "b64_json"}` on an image target, so image answers are inline and clients never receive URLs that
point at an internal server.

**In the builder**, the drawer of a target shows only what its requests get (`lib/advanced.PARTS_BY_TYPE`, a copy of
the rules above): the request types are what the target's card handles (its own list, or for a card for every other
type what no other card of its trigger handles) that its server serves (`lib/flow.targetRequestTypes`). Parameters
and Thinking show when that includes chat or completions; custom headers for anything but embeddings; the extra body
for anything with a JSON body (not speech to text, always an upload). The subtitle names the request types and what
each gets, and settings stored in a section that is not shown are listed with *Clear them* rather than dropped.

**Video jobs (experimental).** OpenAI shut its own Videos API down in September 2026. RMT follows that API's job shape
without assuming a standard exists:

- `POST /v1/videos` is routed like any media request. The job object comes back with RMT's own id (`video_` + 128
  random bits), stored in `media_jobs` (migration 0018) with the server, the server's job id, the key, a reference
  to the rule target that answered (rule id and slot: primary, fallback or a member) and an expiry (24 h). No copy of
  the target's custom headers is kept: every read sends the headers that target has at that moment, so a rotated or
  removed value applies at once, and once the target is gone (the rule deleted, or the slot now sending to another
  server) a read carries no custom headers.
- `GET /v1/videos/{id}` and `GET /v1/videos/{id}/content` (only `variant` is passed on) always go to that server with
  that id. An upstream redirect is never followed or passed on: the read answers `502`. A read checks the key like
  `/v1/models` does (`identify_client`: active, not expired) but is never a use
  of it: polling does not spend `max_uses` or the rpm / rpd quotas.
- Only the key that started the job, or a key owned by an admin, may read it. A job started without a key belongs to
  anonymous callers, and a deleted key's jobs are left to admins. Anyone else gets the same `404` as for a missing job.
- An anonymous job is guarded by its id alone, and the id is part of the URL, so an anonymous job's id appears in
  access logs: Uvicorn's (on by default, `LOG_LEVEL=info`), a reverse proxy's or an ingress controller's. Whoever can
  read those logs can read such a job for its 24 hours. Treat them as secret while *Require API keys* is off, or keep
  it on: a keyed job needs its key as well.
- Expired jobs answer `404` and are purged every 10 minutes (`media_jobs.MediaJobJanitor`). Jobs go with their server.

**Accounting and privacy.** Media requests write a request log row (`endpoint` names them) with **zero tokens**, so
token quotas never limit them while rpm / rpd quotas do. Nothing of their content is ever stored, even with *Log chat
prompts & responses* on: no audio, transcript, image, prompt or video. Every request event carries `endpoint`. The
topology marks a media leg with an icon (🎤 🔊 🖼️ 🎬); the kiosk drops a media `endpoint` whenever it hides model
names, like `⚙ tuned`.

### 1.13 Classification: `POST /v1/classify`

Sequence classifiers (models trained to answer one of their labels: `yes` / `no`, `positive` / `negative`,
`safe` / `unsafe`, ...) are routed like everything else: keys, ACLs, quotas, rules, fallbacks, groups, load balancers,
Wake-on-LAN, the gateway queue, the timeout switch and the topology. A server needs the `classify` capability, which is
never part of what NULL means for any provider type: an existing server is never sent a classification until an admin
ticks it.

RMT's public contract is vLLM's classification API:

```http
POST /v1/classify
{"model": "sentiment", "input": ["Loved the new café.", "This update broke everything."]}
```

```json
{"id": "classify-…", "object": "list", "created": 1765700000, "model": "sentiment",
 "data": [{"index": 0, "label": "positive", "probs": [0.06, 0.94], "num_classes": 2},
          {"index": 1, "label": "negative", "probs": [0.91, 0.09], "num_classes": 2}],
 "usage": {"prompt_tokens": 17, "total_tokens": 17, "completion_tokens": 0}}
```

`input` is one text or a list of 1 to 2048 texts (no token ids, no chat messages: anything else is a `400` before
routing). `probs` are in the model's class order; `usage` is there when the server reports it. vLLM extensions such as
`use_activation` and `truncate_prompt_tokens` pass through. The answer is JSON, emulated like chat (`model` is the
requested name).

| Provider type | Server | Mapping |
|---|---|---|
| `vllm` | vLLM's pooling API | `POST /classify` on the server root (a base URL ending in `/v1` loses that suffix), request and answer as they are |
| `tei` | Hugging Face text-embeddings-inference | `POST /predict` with `inputs` as a batch of single texts (`[["a"], ["b"]]`; two bare strings would be one *pair*), `use_activation: false` → `raw_scores`, `truncate_prompt_tokens` → `truncate`. Its answer (per input every class as `{label, score}`, sorted by score; tokens in `x-compute-tokens`) is mapped to the shape above: `probs` in class-id order from `GET /info` (`model_type.classifier.id2label`, cached 5 minutes), with the class names alongside in `labels` (an RMT addition; without `/info` they keep TEI's order). The model name comes from `/info` too |
| `infinity` | Infinity v3 | `POST /v1/classify`, request and answer as they are |
| `openai_compat` | any server speaking vLLM's shape at `/v1/classify` | passed through |

llama.cpp (its `/reranking` and `/v1/systemone` are something else), Ollama, OpenAI, Anthropic and Gemini serve no
classification endpoint, so the capability matrix does not offer it to them.

Classification goes through the media transport (`media_adapters`, `uses_adapter`), so a race rule balances it like
media (one JSON answer, nothing to race), and a target's Advanced Settings send their custom headers and extra body
(never replacing `input` / `inputs`); parameters and thinking do not apply. Unlike media it counts tokens: from the
server's usage, else estimated from the input (~4 characters per token). The input and the returned labels are user
content: they are stored only while *Log chat prompts & responses* is on, exactly like chat prompts
(`request_content` = the input, `response_content` = the labels). The topology marks a classification leg 🏷️.

### 1.14 The live test for every kind of request

The visual builder's Test Request block sends one real request through `RouterEngine.handle`, with the same rules,
ACLs and events as a client's. `POST /api/admin/routes/test` takes a `mode`: `chat` (default, streamed as before),
`classify`, `tts` or `image`, each built as the real `/v1` endpoint's request (`audio.speech` with a `voice`, `alloy`
when none is given; `images.generations` with `n: 1` and, unless switched off, `response_format: "b64_json"`).
Speech to text is `POST /api/admin/routes/test/transcribe`: a multipart upload (`file`, `model`, optional `language`
and an unsaved draft as JSON in `route`), spooled under `MAX_UPLOAD_MB` like `/v1` uploads; the `route` field is
dropped from the upload before it is sent upstream. Both answer the same SSE stream (`route` events, then a `result`):
classification labels and probabilities, the audio as base64, the image as base64 (its type checked by its first
bytes; an image the server hands out as a URL is never fetched or passed on) or the transcript. The permissions are the
chat test's: the account's model ACL, and a draft needs *Manage Model Routes*. Only a chat test may leave content in
the request log: every other mode sets `ProxyRequest.store_content = False`.

### 1.15 Emulated providers: Ollama API and Wyoming

Some clients speak only another provider's protocol: Home Assistant's Ollama integration and Ollama apps speak
Ollama's REST API, Home Assistant's voice pipeline speaks Wyoming. RMT can answer as those servers on ports of its own
(Settings → *Emulate other providers*), so those clients get RMT's routing, fallback, Wake-on-LAN, ACLs, quotas and
logging. **Every emulation is off until an admin turns it on**: an install without an `emulation_settings` row (every
upgraded one) opens no port.

**Listeners** (`app/services/emulation/`). `EmulationManager` (`app.state.emulations`, created by
`bootstrap.start_services` after the router engine) reconciles the table with what runs: a disabled kind is stopped,
an enabled one is bound when it is not running or its address changed (the new socket first, then the old listener
stops, 10 s grace), and anything else (allow-list, authentication, acting identity, options) is handed to the running
listener. RMT binds every socket itself (`listeners.bind_socket`): a taken port (`EADDRINUSE`, e.g. a real Ollama or
another replica on the host), a port below 1024 or a foreign address becomes a status with a reason, retried by the
30 s poll, never an exception (uvicorn left to bind would `sys.exit(1)`). RMT's own ports are checked on every apply,
start-up included, not only when saving: an emulation saved on 8443 before TLS was switched on (which moves the admin
port there) stays off with that reason instead of taking the port before the admin listener binds it, and a failure
of the emulation manager at start-up is logged, never a reason for RMT not to start. The Ollama API is a Starlette app served by
a uvicorn server of its own on that socket (`Server._serve(sockets=[sock])`, lifespan off, a 16 KiB request head, no
`server` header). Its connections are capped at accept, per address and in total, idle ones included (a fixed 503,
nothing read; uvicorn's `limit_concurrency` is not used, as it counted idle sockets and then refused every request), a
connection that has not sent a whole request head within 10 s is closed, and the key in the headers is checked
before a request body is read or parsed. Removing an address from the allow-list closes its connections at once, a
running stream included; on Wyoming the client gets an `error` event (`forbidden`, or `unavailable` when the listener
stops) and a streamed reply is logged 403 / 503 with `stopped` `access_removed` / `shutting_down`. Wyoming is an `asyncio.start_server` with a connection cap. Reconcile runs at
start-up, after a save on this replica, when another replica announces one (`EMULATIONS_CHANGED` on the event bus,
which Redis fans out) and every 30 s. Each replica opens its own sockets and reports its own state (`EMULATION_STATUS`,
with `changed: true` on a change and as a 30 s heartbeat without it); every manager keeps the reports of the others
for 90 s, so Settings shows "listening on 1 of 2 replicas" with each replica's error.

**Access.** The allow-list is matched against the **TCP peer** when the connection is accepted, before a byte of it is
read: the HTTP listener's uvicorn protocol (`listeners.gated_protocol`) answers a refused peer with a fixed 403 and
closes, the Wyoming listener writes one `error` event and closes; the Ollama app checks again per request (a keep-alive
connection outliving a change of the list). Emulation ports never honour `X-Forwarded-For` (the k8s ConfigMap trusts
`*`, and a forged header would bypass the list). With Docker's userland proxy or rootless Docker every client can
appear as the bridge gateway; Settings shows the last refused address to diagnose it. On Kubernetes, a NodePort or
LoadBalancer Service with `externalTrafficPolicy: Cluster` (the default) has kube-proxy rewrite every client to a node
IP: `externalTrafficPolicy: Local` keeps the client's address (or use the Ollama emulation with an API key). Authentication: Ollama `api_key`
(a Bearer RMT key through `v1_proxy.check_key`, exactly /v1's checks) or `none`; Wyoming `none` only (the protocol has
none). In `none` mode an allow-list and an **acting identity** (a user or an API key) are required, and the list taken
as a whole must not admit every IPv4 or every IPv6 address (`0.0.0.0/1` plus `128.0.0.0/1` is refused like
`0.0.0.0/0`; the backend and the Settings card check the same cases); every request runs
as it, reloaded each time (`access.identity_for`): a key through `check_key` (found by id, not by its secret), a user
through `enforce_user_quotas`. The row found must also carry the reference stored when it was chosen
(`acting_ref` = kind, id and creation time, `access.identity_ref`): SQLite gives a deleted row's id to the next one, and
that newcomer never inherits the role. A deleted identity (its id NULL, or a reference that no longer matches) and a
paused, expired or disabled one are refused on the next request (fail closed); a paused, expired or owner-disabled key
cannot be chosen. Replicas notice a save by `revision`, raised by one in SQL on every save (never `updated_at`, which
MySQL keeps to the second). Listings (`/api/tags`, `describe`) count no use, like `/v1/models`.

**Routing.** Every request is a normal `ProxyRequest` through `RouterEngine.handle` (rules per request type, Advanced
Settings, races, fallback, WoL), tagged `source` ("ollama" / "wyoming") on its events and log row. Fields the engine
gained for this, all unset for /v1: `thinking` (Ollama's `think`, mapped per provider like a target's thinking setting,
which wins over it in either mode; `target_settings.resolve(client_thinking=)`; an "off" goes only to a model known to
take it, `UpstreamOverrides.client_thinking`: Claude `disabled` (3.7, 4.x, Opus 5, Sonnet 5, Haiku 5.5) or
`between_tools` (Sonnet 5.5), OpenAI `none` (gpt-5.1 and later 5.x), Gemini 2.5 Flash budget 0 / 3.x Flash before 3.7
`MINIMAL`, template servers and Ollama always; elsewhere, unknown models included, the field is left out), `soft_params` (body fields left out for
providers in `UNSUPPORTED_PARAMS`: Ollama's `top_k`, `min_p`, `repeat_penalty`), `affinity` and `session` (below).
`list_public_models(capabilities=)` lists the models a caller may use for the request types asked for.

**Ollama** (`ollama_api.py`, `ollama_codec.py`; Ollama v0.40.24's API, ollama-python 0.6.2). `/api/tags` lists names as
Ollama does (an untagged name as `name:latest`, which Home Assistant's exact model check needs); one resolver maps
`name:latest` ⇄ `name` for every endpoint. `/api/chat` and `/api/generate` (raw or with a suffix: completions) become
chat requests; NDJSON streams as Ollama sends them (complete tool calls in a `done: false` line, a final `done: true`
line with the metrics, an error mid-stream as one `{"error": ...}` line); `stream: false` gives one object. A pull of a
model the caller may use answers like Ollama for a model it already has; anything else, and push / create / copy /
delete / blobs, is a 501. The full mapping table is in `ollama_codec.py`'s docstring.

**Wyoming** (`wyoming_server.py`, `wyoming_codec.py`, `pcm.py`; Wyoming 1.12.0, Home Assistant pins 1.11.0). In-house,
not the `wyoming` library, whose reads are unbounded: one header line of at most 16 KiB, `data_length` up to 64 KiB,
`payload_length` up to 1 MiB, events read ahead of a busy handler capped at 2 MiB (then RMT stops reading and TCP holds
the peer back; event types RMT does not handle are dropped as read), idle and total deadlines, malformed input ending
only its connection. `describe` lists
the speech to text models and voices the acting identity may use (languages from Piper-style names or the configured
lists; speakers from `voice_speakers`). Speech to text: the recorded PCM (capped) as a WAV upload
(`multipart.upload_from_bytes`) to `audio.transcriptions`. Text to speech: `audio.speech` asking for WAV, read as it
arrives (`WavReader`; MP3 / Ogg / FLAC / AAC are refused with a reason, never decoded) and sent as audio events. A
streamed reply (`synthesize-start` ... `synthesize-stop`) is a **session**: the identity is counted once at its start
(rpm, rpd, max uses) and re-checked before each sentence without spending anything (`access.recheck`); sentences are
routed one by one with `ProxyRequest.session` collecting their log rows, and one row is written for the reply (`detail`:
the per-sentence calls); sentences 2..n carry `ProxyRequest.affinity` (sentence 1's rule, slot and server, tried first,
like a video job's target), and a sentence that still comes back in another format is converted to the reply's
(`pcm.PcmConverter`: width, channels, linear-interpolation resampling, off the event loop). Between events of a
session the wait is `session_idle_timeout_s` (120 s), for a local LLM pausing mid-answer.

| Emulation | Default port | Auth modes | Settings beyond the common ones |
|---|---|---|---|
| Ollama API | 11434 | `api_key` (the first-enable default), `none` | max connections, max body (MB) |
| Wyoming speech | 10300 | `none` | speech to text model and languages, voice languages, default speaker, speakers per voice, streaming, audio / text / sentence / session caps, idle and session idle timeouts, max connection time, max connections |

---

## 2. Concurrency & Queuing

Local inference engines degrade badly when they are handed more parallel requests than they have slots for: Ollama
and llama.cpp batch everything they accept, so ten parallel prompts can make every one of them slow instead of
answering a few quickly. RMT therefore lets an administrator give each server a **Max Concurrent Requests** limit
(`BackendServer.max_concurrent_requests`) and guarantees that the limit is **never exceeded upstream**. Whatever does
not fit is first steered elsewhere and, when there is nowhere else to go, **held at the gateway** in a first-come,
first-served line.

The mechanism lives in `backend/app/services/backend_load.py` (`BackendLoad`, about 130 lines) and is used by
`RouterEngine._attempt`.

### 2.1 Design goals

| Goal | How it is met |
|---|---|
| Hard limit | a request reaches a server only after it owns one of that server's slots |
| Fairness | waiting requests are served strictly in arrival order; a newcomer can never overtake the line |
| No polling | a waiting request sleeps on an `asyncio.Future`; it costs nothing until it is woken |
| Live limits | editing a server's limit takes effect at once, including for requests already waiting |
| Cancellation safety | a request that is cancelled while waiting (client gone, timeout switch) leaves the line without leaking a slot |
| Observability | the waiting request learns its place in line, which is published as `REQUEST_QUEUED` and drawn on the topology |
| Zero configuration | NULL or `0` means unlimited; nothing is held for servers without a limit |

### 2.2 Why not `asyncio.Semaphore`?

The gateway queue is often described as "a semaphore", and it behaves like one, but it is a **purpose-built FIFO
semaphore made of `asyncio.Future`s**, not `asyncio.Semaphore`. On Python 3.12 the standard primitive is fair too (it
wakes waiters in order and counts the slot at wake-up), so fairness alone would not justify a custom class. What it
cannot do is follow an editable limit and explain itself:

| Requirement | `asyncio.Semaphore` | `BackendLoad` |
|---|---|---|
| Capacity follows a value an administrator edits while requests are waiting | the value is fixed at construction; there is no public way to resize it (raising it means extra `release()` calls, lowering it is impossible) | `_limits[backend_id]` is re-read on every acquire, and `set_limit` re-applies it at once |
| Report a waiter's place in line | the waiters are private (`_waiters`) | `queued(backend_id)`; `on_queued(position)` is awaited when a request starts waiting |
| Unlimited servers on the same code path | needs a separate branch | `limit is None` means "always room" |
| Load figures for routing decisions | `locked()` only | `active`, `queued`, `is_busy`, `utilisation`, `rank_key`, `snapshot` |
| One line per upstream server, created on demand | one object per server to create, store and resize | dictionaries keyed by `BackendServer.id` |
| FIFO hand-over, slot counted for the waiter before it resumes | yes (Python 3.12) | yes, explicitly in `_drain` |

### 2.3 Data structures

All state is in memory, per process, keyed by `BackendServer.id`:

```python
_active:  dict[int, int]                          # requests currently holding a slot (reaching the server)
_waiters: dict[int, deque[asyncio.Future[None]]]  # requests held at the gateway, oldest first
_limits:  dict[int, int | None]                   # last known max_concurrent_requests (None = unlimited)
_ttft_ms: dict[int, float]                        # moving average of time to first token (alpha = 0.3)
```

Because everything runs on one event loop and none of these methods awaits between reading and writing the state,
no lock is needed: each method body is atomic with respect to other coroutines.

### 2.4 Taking a slot: `acquire_slot`

```python
async def acquire_slot(self, backend, on_queued=None) -> None:
    self._limits[backend.id] = _limit_of(backend)  # NULL and 0 both mean unlimited
    self._drain(backend.id)                        # a raised limit frees slots for those already waiting
    if self._has_room(backend.id) and not self.queued(backend.id):
        self._active[backend.id] += 1              # fast path: free slot and nobody waiting
        return
    waiter = loop.create_future()
    self._waiters[backend.id].append(waiter)       # join the back of the line
    try:
        if on_queued is not None:
            await on_queued(self.queued(backend.id))  # -> REQUEST_QUEUED (position, active, limit)
        await waiter                               # sleeps until _drain hands over a slot
    except BaseException:
        ...                                        # see 2.6
        raise
```

Two details make it fair:

- The fast path requires **both** a free slot **and** an empty line. A request that arrives while others wait queues
  behind them even if a slot happens to be free at that instant.
- `_drain` runs before the fast-path check, so a limit that was raised since the last request is applied first, to the
  requests that were already waiting.

### 2.5 Handing slots over: `_drain`

```python
def _drain(self, backend_id: int) -> None:
    line = self._waiters.get(backend_id)
    while line and self._has_room(backend_id):
        waiter = line.popleft()
        if waiter.done():
            continue                   # cancelled while waiting: skip it
        self._active[backend_id] += 1  # the slot is counted for the waiter...
        waiter.set_result(None)        # ...before it resumes
```

`_drain` is called from `release` (a request finished), `set_limit` (an administrator edited the limit) and
`acquire_slot`. Because the slot is counted at the moment it is handed over, the "room" a newcomer sees already
includes every waiter that has been woken but has not run yet.

### 2.6 Cancellation safety

A waiting request can be cancelled at any time: the client disconnects (see [2.8](#28-clients-that-hang-up)), a
timeout switch fires (see [2.10](#210-timeouts-and-the-queue)) or the server shuts down. Two cases are handled:

| Situation when the cancellation arrives | What `acquire_slot` does |
|---|---|
| Still waiting (future pending) | cancels its future and removes it from the line (`_forget`); nothing was counted |
| A slot was handed over in the same loop iteration (future done, not cancelled) | calls `release`, which passes the slot straight on to the next waiter |

Either way the counters stay exact, and the exception is re-raised so routing stops.

### 2.7 How streams are held

A slot is held for the **whole generation**, not only until the first byte. `RouterEngine` tracks the slots a request
occupies in `RequestContext.held`:

```mermaid
stateDiagram-v2
    [*] --> Waiting: acquire_slot, all slots taken
    [*] --> Holding: acquire_slot, free slot and empty line
    Waiting --> Holding: _drain hands over a slot (FIFO)
    Waiting --> [*]: cancelled (client gone, timeout switch)
    Holding --> Streaming: ROUTE_DECISION, start_upstream, first chunk
    Holding --> Released: upstream error before the first chunk
    Streaming --> Released: last chunk sent, _record runs
    Streaming --> Released: client gone, upstream closed, 499 recorded
    Released --> [*]: release() and _drain() wake the next waiter
```

| Where the slot is taken or released | Code |
|---|---|
| Taken before anything is sent upstream; the `ROUTE_DECISION` event is published only once the slot is owned, so a queued request stays drawn at the gateway | `RouterEngine._attempt` → `BackendLoad.acquire_slot` |
| Released at once if the attempt fails before an upstream response exists | `_attempt` (`except BaseException: self.load.release(...)`) |
| Recorded as held once the upstream answered (`ctx.held.append(backend.id)`) | `_attempt` |
| Released when a race loser is cancelled or an answer is discarded | `_release_one` (`_cancel_losers`, race and group paths) |
| Released when the request is over: after the last streamed chunk (in the stream generator's `finally`), or after a non-streamed JSON body was received | `_record` → `_release_all` |
| Released when routing is cancelled or crashes | `handle` → `_release_all` |
| Released when the client left before the streamed body was ever read: the generator never started, so its `finally` would never run | `TrackedBody.close` → `abandoned()` → `_record`, called by `TrackedStreamingResponse` once the response is over |

The upstream server therefore sees exactly as many concurrent requests as it has slots, for the full time it spends
generating them. `is_busy` and `utilisation` count waiting requests as load as well, so a server with a line is never
ranked as free.

### 2.8 Clients that hang up

`v1_proxy._route_while_connected` runs `RouterEngine.handle` next to a watcher on `request.receive()`. If the client
disconnects before the response starts (while it is queued, while a server is waking, or while a slow model
processes the prompt), the routing task is cancelled:

- a queued request leaves the line and **never reaches the server**;
- an upstream request already opened is closed;
- `handle` records the request as `499` (`REQUEST_COMPLETED` and a `RequestLog` row) so no topology keeps a ghost.

The watcher is always stopped before the response starts, so it never races Starlette's own disconnect handling
during streaming. A client that disappears mid-stream ends the generator with `CancelledError`, which is recorded as
`499` as well.

### 2.9 Overflow before queuing

Queuing is the last resort. While a server is busy (`active >= limit` or anything waiting), each routing mode first
tries to avoid it:

| Mode | Behaviour with a busy server |
|---|---|
| Primary + fallback | a busy primary with a free, available fallback overflows to the fallback and publishes `BACKEND_BUSY` with `overflow_backend` |
| Race | busy candidates are left out of the race while at least one free candidate exists |
| Group / Load Balancer | members are ranked by `rank_key` = (busy, utilisation + 1 if `DEGRADED`, recent TTFT, probe latency, id); failover walks that ranking |
| Smart Auto-Routing | online candidates are sorted with busy servers last |

Only when the busy server is the only choice left does the request wait in its line.

### 2.10 Timeouts and the queue

- **Timeout switch** (`ModelRoute.timeout_seconds`): the primary attempt, *including* its time in the line, runs
  inside `asyncio.wait_for`. When it expires, the waiter is cancelled (and leaves the line cleanly, see
  [2.6](#26-cancellation-safety)), `TIMEOUT` is published and the fallback answers; without a fallback the client gets
  `504 upstream_timeout`.
- **Upstream timeouts** (connect 10 s, read 300 s, write 30 s, pool 10 s) bound every attempt that reached the
  server. The 300 s read timeout covers prompt processing before the first token.
- **No timeout of its own.** Without a timeout switch a request waits in the line until a slot frees or the client
  gives up. Most OpenAI clients have their own request timeout, and a client that gives up leaves the line
  ([2.8](#28-clients-that-hang-up)).

### 2.11 Changing a limit at runtime

`PUT /api/admin/backends/{id}` stores the new `max_concurrent_requests` and calls `BackendLoad.set_limit`, which
re-runs `_drain`. Raising or clearing a limit releases waiting requests **immediately**; lowering it never cancels
anything already running, it only delays the next hand-over until the active count is below the new limit. `0` is
accepted and stored as NULL (unlimited).

### 2.12 How RMT prevents backend overload: defence in depth

| Layer | Mechanism | Scope |
|---|---|---|
| Admission | per-key and per-user requests per minute (in-memory window), requests per day and token quotas (SQL aggregates over `request_logs`), `max_uses` | per key / per user |
| Steering | busy-aware routing, overflow to fallbacks, ranking of groups and load balancers | per request |
| Hard limit | `acquire_slot`: never more than `max_concurrent_requests` in flight on a server | per server, per replica |
| Waiting | FIFO line at the gateway with position reporting | per server, per replica |
| Abandonment | queued requests whose client left never reach the server; unread bodies close their upstream | per request |
| Time bounds | timeout switch (fails over), upstream connect / read / write / pool timeouts | per attempt |
| Health | `OFFLINE` servers are skipped; stale statuses are re-probed before a failover | per server |
| Energy | sleeping servers are only probed with TCP and woken only by a request that needs them | per server |

### 2.13 Sizing limits for real inference engines

Set the RMT limit to what the server can run **in parallel without slowing every request down**, and never higher
than the engine's own parallel capacity:

| Engine | Engine-side setting | Suggested RMT limit |
|---|---|---|
| Ollama | `OLLAMA_NUM_PARALLEL` (parallel requests per loaded model) | equal to `OLLAMA_NUM_PARALLEL`, or lower on small GPUs |
| llama.cpp `llama-server` | `--parallel` / `-np` (number of slots) | equal to the slot count |
| vLLM | `--max-num-seqs` (batch size) | below `--max-num-seqs`, tuned to your latency target |
| Cloud APIs | the provider's rate limits | usually unlimited in RMT; use per-key quotas instead |

Watch `rmt_time_to_first_token_seconds` per server and the yellow **queued** badges on the topology: a permanently
long line means the limit is right but the hardware is too small, or another server should join the group.

> **Replicas multiply limits.** `BackendLoad` lives in each process. With N replicas behind a load balancer the
> upstream can receive up to N × the limit. If a capacity-limited server sits behind several replicas, divide its
> limit by the replica count or keep a single replica. See [3.9](#39-running-several-replicas).

### 2.14 Event fan-out and back-pressure

Every routing step is published (`RouterEngine._publish`) to the event bus and to `InFlightRequests`. The bus is
built so that a slow viewer can never slow down a request:

- **In memory** (default): `publish` calls `_deliver`, which pushes the event into every subscriber's own
  `asyncio.Queue(maxsize=1000)`. A full queue drops its **oldest** event (`Subscription.dropped` counts them), so
  publishing never blocks. Each WebSocket's writer task drains its own queue.
- **Redis** (`REDIS_URL` set): `publish` sends JSON to the `rmt:events` channel; a listener task in every replica
  delivers what it receives to local subscribers and reconnects every 2 s after an error. If a publish to Redis fails,
  the event is delivered locally so that replica's viewers still see it.

---

## 3. Data Layer

RMT keeps its configuration (servers, routing rules, users, API keys, gateway settings) and its request log in one
relational database, accessed only through SQLAlchemy 2.0's async engine. Everything else that changes per request
(queues, in-flight requests, rate-limit windows) is deliberately kept in memory, see [3.8](#38-why-the-sqlite-deployment-is-single-replica).

### 3.1 Supported engines

| Engine | Driver (pinned in `pyproject.toml`) | Versions | Chosen by | Typical deployment |
|---|---|---|---|---|
| **SQLite** (default) | `aiosqlite` | the one Python ships (3.35+) | nothing to configure: `$RMT_DATA_DIR/rmt.db` | single host, Docker Compose, homelab |
| **PostgreSQL** | `asyncpg` | tested: 17 | `DATABASE_URL=postgresql+asyncpg://…` or the setup wizard | Kubernetes, several replicas |
| **MySQL** | `aiomysql` | **8.0.13+** (JSON column defaults are written as expressions); tested: 8.4 | `DATABASE_URL=mysql+aiomysql://…` or the setup wizard | existing MySQL estates |
| **MariaDB** | `aiomysql` | tested: 11.4 | `DATABASE_URL=mysql+aiomysql://…` (or `mariadb://…`) or the setup wizard | existing MariaDB estates |

CI upgrades a 1.1.0 database to the current schema and back on PostgreSQL 17, MySQL 8.4 and MariaDB 11.4 (service
containers, `ci-tests.yml` jobs "Migrations"), runs the startup upgrade twice and routes the no-regression script
through it (`tests/test_upgrade_no_regression.py` with `RMT_TEST_DATABASE_URL`). MySQL refuses a literal default on a
JSON column, so `db/mysql_ddl.py` makes SQLAlchemy write those defaults as expressions (`DEFAULT ('[]')`, MySQL
8.0.13+) for MySQL and MariaDB; SQLite and PostgreSQL DDL is unchanged.

`db/urls.normalize_database_url` accepts the usual synchronous or alias schemes (`postgres://`,
`postgresql+psycopg2://`, `mysql://`, `mariadb://`, `sqlite://` …) and rewrites them to the async driver RMT ships.
Precedence: `DATABASE_URL` from the environment (which also hides the wizard's database step) → the wizard's
encrypted choice in `db_config.json` → the default SQLite file.

### 3.2 The SQLite implementation

`db/session.Database` configures every SQLite connection the same way:

| Setting | Value | Why |
|---|---|---|
| URL | `sqlite+aiosqlite:///$RMT_DATA_DIR/rmt.db` | one file in the data directory (the container's `/data` volume) |
| `PRAGMA journal_mode` | `WAL` | readers (dashboards, the request log page) never block the writer that records requests |
| `PRAGMA synchronous` | `NORMAL` | the usual pairing with WAL: durable at checkpoints, far fewer fsyncs per request log row |
| `PRAGMA foreign_keys` | `ON` | SQLite does not enforce foreign keys unless asked |
| `connect_args.timeout` | `30` seconds | a writer waits for the lock instead of failing at once with `database is locked` |
| `check_same_thread` | `False` | `aiosqlite` runs each connection on its own worker thread |
| `pool_pre_ping` | `True` | stale connections are replaced transparently (all engines) |

WAL mode adds two companion files next to the database, `rmt.db-wal` and `rmt.db-shm`. They are part of the
database: copy all three or use an online backup ([3.10](#310-backup-and-restore)). The repository's `.gitignore`
excludes every SQLite file and companion at any depth (`*.db`, `*.db-wal`, `*.db-shm`, …) because they contain user
accounts and password hashes.

### 3.3 Schema management

Schema changes are **additive only** (RMT is at V1, see [CONTRIBUTING.md](../CONTRIBUTING.md)), and they reach
existing databases two ways:

1. **At startup**, `Database.init_schema` runs `Base.metadata.create_all` (creates missing tables) and then
   `schema_sync.sync_schema`, a sequence of idempotent `apply_NNNN(conn)` steps (`apply_0005` … `apply_0022`) that add
   missing columns and flip defaults. A database created by any older RMT version is brought up to date without
   Alembic.
2. **With Alembic** (`backend/alembic/versions/0001` … `0022`), for operators who manage migrations explicitly:
   `uv run alembic upgrade head`. Each revision calls the same `apply_NNNN` step, so both paths produce the same schema.

The one step that is not purely additive is `apply_0021`: it replaces the unique index on
`model_routes.public_model_name` with a unique index on (`public_model_name`, `scope_key`). Every existing row stays
valid (unique names, scope `""`). The old index or constraint is found by inspecting the database, never by name
(SQLite: `PRAGMA index_list`, which also sees a column's own `UNIQUE`; that one needs a batch table rebuild, run
with foreign keys off: `schema_sync.sqlite_foreign_keys_off`, which Alembic's env uses for every SQLite migration too),
and its Alembic downgrade refuses while two rules share a name; 0019's refuses while any rule has an `applies_to`
(dropping it would make that rule take every request type). 0020 adds `backend_servers.health_check_path_custom`.
0022 creates `emulation_settings` (no rows: every emulation off) and adds `request_logs.source` and
`request_logs.detail` (NULL for every existing row); its downgrade drops them without refusing (emulations are then
simply off).

**Ids of deleted rows.** RMT's tables have no `AUTOINCREMENT`, so SQLite gives the highest deleted id of a table to
its next row. No id may therefore outlive its row: the JSON lists that name rows without a foreign key (the server
access lists of users and keys, an admin's server limit on a key, the kiosk's shown users and hidden keys) are
registered in `app/db/references.py`, deleting a user (with the keys that cascade), a key or a server removes its id
from them in the delete's own transaction, and saves drop ids that name nothing. Every start also runs
`references.prune_dangling` after `schema_sync`, in a transaction of its own and in turn with the API's writes, for
ids an older version left behind. It is data, not schema, so it has no Alembic revision and nothing to downgrade,
and it writes only a row that loses an entry: a database without such ids is left exactly as it was. Switching the
tables to `AUTOINCREMENT` was rejected: it means rebuilding `users`, `api_keys` and `backend_servers` (and every
table pointing at them) on each existing SQLite install, new installs would differ from upgraded ones, and it would
not clean what is already stored. A test fails on any JSON column not classified in `references.py` and on any
`*_id` column without a foreign key, so new tables are held to the same rule.

Where a refused downgrade stops depends on the engine. PostgreSQL has transactional DDL, so Alembic runs the whole
downgrade in one transaction and a refusal rolls back every step before it too: `alembic downgrade 0016` refused at
0019 leaves the database at 0021, untouched. On SQLite and MySQL / MariaDB Alembic commits after every step, so the
steps before the refusal stay done and the same command stops at 0019. No data is lost either way; run
`alembic current` to see where it stopped before downgrading again.

Retired columns stay in place and are stored empty (for example `model_routes.balanced_models`, retired by
revision 0008): dropping a column would break a rollback to an older RMT.

### 3.4 Data model

| Table (`app/db/models.py`) | Holds | Notes |
|---|---|---|
| `users` | accounts, role (admin / user), feature permissions, allowed servers and models, quotas, avatar file name | passwords as Argon2 hashes |
| `api_keys` | client keys: owner, ACL, limits (rpm, rpd, tokens per day / month, max uses), expiry, last and recent client IPs | only the SHA-256 of the key and an 8-character display prefix are stored |
| `backend_servers` | upstream servers: provider type, base URL, encrypted upstream API key, health status and latency, discovered and hand-listed models, capabilities, Wake-on-LAN settings, `max_concurrent_requests`, avatar file name | upstream keys are Fernet-encrypted; NULL capabilities = the provider's default |
| `model_routes` | routing rules: public model name, routing mode, primary / fallback, offline policy, timeout switch, race strategy, workspace, Advanced Settings of the primary and the fallback, "Handles" (`applies_to`, migration 0019) and its `scope_key` (0021) | `*` is the catch-all rule; custom header values encrypted; NULL `applies_to` = every (other) request type; unique per (`public_model_name`, `scope_key`) |
| `model_route_race_targets` | members of race, group and load-balancer rules, each with its own Advanced Settings | unique per (`route_id`, `backend_id`) |
| `gateway_settings` | one row: API access mode, model emulation, chat-content logging, endpoint alias slug, Smart Auto-Routing, kiosk options, topology lane cap | mirrored in memory by `GatewayRuntime` |
| `request_logs` | one row per request: endpoint, requested and upstream model, server, status, timings, prompt / completion / total tokens, key, user, client IP, the emulation it came through (`source`, 0022) and a streamed-speech session's per-sentence calls (`detail`) | prompt and response text only when *Log chat prompts & responses* is on, for chat and completions only; `detail` holds counts, timings and formats, never text |
| `media_jobs` | video jobs started through RMT: RMT's public id, server, the server's job id, models, key, user, the target's encrypted custom headers, expiry | purged once expired |
| `emulation_settings` | one row per emulated provider (migration 0022): enabled, bind address, port, allow-list, auth mode, acting user or key, the kind's options | no row = the kind's defaults (off); a deleted acting identity keeps `acting_kind` with a NULL id, and `acting_ref` tells a reused id from the identity chosen (fail closed); `revision` counts saves |

Id lists in JSON columns (`allowed_backends` of users and keys, `admin_limits.allowed_backends`, the kiosk's
`kiosk_shown_users` / `kiosk_hidden_keys`) have no foreign key: `app/db/references.py` keeps them free of deleted
rows ([3.3](#33-schema-management)).

### 3.5 The data directory

`RMT_DATA_DIR` (default `/data`; `./.data` in the root `.env.example` for source checkouts) must be writable by the
RMT process. It holds everything that is not in an external database:

| Path | Created | Mode | Contents |
|---|---|---|---|
| `rmt.db`, `rmt.db-wal`, `rmt.db-shm` | first start with SQLite | default | the SQLite database |
| `.secret_key` | first start, unless `RMT_SECRET_KEY` is set | `0600` | the application secret (JWT signing, Fernet key derivation) |
| `certs/cert.pem`, `certs/key.pem` | first start with TLS (unless `TLS_CERT_DIR` points elsewhere) | default, `0600` for `key.pem` | the self-signed certificate and its private key |
| `db_config.json` | when the setup wizard picks PostgreSQL / MySQL | `0600` | `database_url_encrypted` (Fernet) plus engine, host, port, database and user in clear for display |
| `avatars/` | first start | default | uploaded user and server pictures, `user-<32 hex>.png` / `backend-<32 hex>.webp` …, served at `/api/avatars/` (see [3.6](#36-path-traversal-protections)) |

The `0600` files are created with that mode (`security.write_private_file`), so a secret is never on disk with the
umask's wider mode, not even briefly. In the container the directory is the `VOLUME ["/data"]`, owned by the unprivileged `rmt` user (uid/gid 999). Both
Kubernetes paths mount a PersistentVolumeClaim there: `deploy/k8s/standard` a `ReadWriteOnce` one holding the SQLite
database, the generated secret and the avatars; `deploy/k8s/ha` a `ReadWriteMany` one that every replica shares for
the avatars (PostgreSQL and `RMT_SECRET_KEY` come from the Secret).

### 3.6 Path-traversal protections

Three places turn user-influenced input into a filesystem path. The first two resolve the path first (`Path.resolve()`
follows `..` and symbolic links) and then require **strict containment** in a fixed root; the third never lets a
client name a file at all:

**1. The setup wizard's SQLite URL** (`db/urls.ensure_sqlite_inside`, called by `api/auth._database_url_for`)

The first-run wizard is reachable **before any account exists**, that is, without a login; it does need the setup code
from the log (see [4.6](#46-authentication-sessions-and-api-keys)). Even so, nothing the wizard is sent may point the
SQLite engine at an arbitrary file the process can write. The guard refuses:

| Input | Result |
|---|---|
| `sqlite+aiosqlite:////etc/passwd`, `sqlite:///../../elsewhere.db` | `422`: the file must be inside the data directory |
| `sqlite://` (no file), `sqlite:///:memory:` | `422`: an in-memory database would lose everything on restart |
| `sqlite:///file:x.db?mode=rwc&uri=true`, any `file:` name or `uri` query flag | `422`: SQLite URI filenames could re-open arbitrary paths |
| a path inside `RMT_DATA_DIR` | accepted |

The check is `root in target.parents` with both sides resolved, so a symbolic link inside the data directory that
points elsewhere is refused as well, and the data directory itself is not a valid database file.

**2. The SPA fallback** (`services/bootstrap.mount_frontend`)

Every non-API path returns `index.html` unless it names a real file of the built UI:

```python
candidate = (dist / full_path).resolve()
if candidate.is_file() and dist in candidate.parents:
    return FileResponse(candidate)
return FileResponse(index, headers={"Cache-Control": "no-cache"})
```

`GET /..%2F..%2Fetc%2Fpasswd` and friends resolve outside `dist` and get `index.html`. Paths under the reserved prefixes
(`/api`, `/v1`, `/metrics`, `/healthz`, `/readyz`, `/openapi.json`) never fall through to the UI: they answer with a
JSON `404`, so an API typo is never mistaken for a page.

**3. Avatars** (`services/avatars.py`)

`PUT /api/auth/me/avatar`, `/api/admin/users/{id}/avatar` and `/api/admin/backends/{id}/avatar` take the raw image as
the body (no multipart parser, no client file name). The declared `Content-Type` must be PNG, JPEG, WebP or GIF and
match the file's magic bytes (`415` otherwise; SVG is never accepted, it can carry script), the body is capped at 2 MB
while it is read (`413`), and the file is written under a server-generated name, `<user|backend>-<32 hex>.<ext>`. The
row stores only that name; replacing or removing an avatar, or deleting the user / server, deletes the file.
`AvatarFiles` (Starlette `StaticFiles`, mounted at `/api/avatars` before the SPA fallback) serves only names matching
that pattern, with the `Content-Type` of its extension (never the host's MIME table: `python:3.12-slim` has no
`/etc/mime.types` and does not know `.webp`), `X-Content-Type-Options: nosniff` and
`Content-Security-Policy: default-src 'none'`, so
`/api/avatars/..%2frmt.db` and any stray file are a `404`; deleting goes through `avatar_file`, which checks the
pattern and `root in path.parents`. The files are served without a session (the kiosk shows server avatars) as
capability URLs: 128 random bits per name, listed only to accounts that may see the user or server, and only on the
admin listener (the inference port serves `/v1` alone; `avatars` is a reserved endpoint slug). The UI uses an
`avatar_url` as an image source only through `lib/api.avatarSrc`, which passes nothing but that same-origin pattern.

Other paths (`RMT_DATA_DIR`, `TLS_CERT_DIR`, `FRONTEND_DIST`) come only from the operator's environment, never from a
request. `backend/tests/test_security_hardening.py` guards these rules.

### 3.7 Secrets at rest

| Secret | Stored as | Where |
|---|---|---|
| User and admin passwords | Argon2 hash (`argon2-cffi`) | `users.password_hash` |
| Kiosk passcode (10 digits) | Argon2 hash; the plain passcode is shown once | `gateway_settings` |
| Client API keys (`rmt-sk-` + 40 random characters) | SHA-256 hex digest plus an 8-character display prefix | `api_keys` |
| Upstream provider API keys | Fernet ciphertext; key derived from the application secret with HKDF-SHA256 | `backend_servers` |
| Custom header values (Advanced Settings) | Fernet ciphertext, returned only as a mask | `model_routes`, `model_route_race_targets` |
| Database URL chosen in the wizard | Fernet ciphertext | `db_config.json` |
| Session tokens | not stored: HS256 JWTs signed with the application secret, carried in an HttpOnly cookie; revoked by moving the account's `session_epoch`; valid only for the account named by their `ref` | browser; epoch in `users` |

**Rotating `RMT_SECRET_KEY`** signs everyone out (old JWTs no longer verify) **and makes every stored upstream API key,
custom header value and `db_config.json` undecryptable** (a header that cannot be decrypted is left out of the request) (`unable to decrypt stored secret (RMT_SECRET_KEY changed?)`). Plan a rotation as
"rotate, then re-enter upstream keys and re-run the database step", and back the secret up with the database.
RMT refuses to start with an `RMT_SECRET_KEY` shorter than 32 characters or an `RMT_ADMIN_PASSWORD` shorter than 8,
and with the example values of the shipped templates; the error names the variable, never its value.

### 3.8 Why the SQLite deployment is single-replica

The default deployment (Docker Compose, one container, SQLite in a volume) runs **exactly one RMT process**, and that
is a design decision, not an omission:

1. **SQLite is a local file with a single-writer lock.** Several processes on one host can share it, but WAL mode
   coordinates them through the shared-memory file `rmt.db-shm`, which only works for processes on the **same host**.
2. **Network filesystems break SQLite's locking.** Putting `rmt.db` on NFS, SMB or a network-backed persistent volume
   so that pods on different nodes can open it risks silent corruption, because POSIX advisory locks are unreliable
   there. SQLite's own documentation warns against it.
3. **Per-request state is in memory, per process.** Even with a shared database, several processes would each have
   their own copy of:

   | In-memory state | Effect with N processes |
   |---|---|
   | `BackendLoad` (concurrency slots, the gateway queue, TTFT averages) | each process admits up to the limit: N × `max_concurrent_requests` upstream |
   | `ApiKeyRateLimiter` (per-key and per-user requests per minute) | each process counts its own minute: up to N × the rpm limit |
   | `LoginRateLimiter` (login and kiosk failures per IP) | N × the allowed failures per minute |
   | `InFlightRequests` (late-joiner snapshots, heartbeat ids) | a topology sees only the in-flight requests of the process it is connected to |
   | `HardwareMonitor` | each process reports its own host |
   | `HealthWorker` | every process probes every server: N × the probe traffic |
   | `InMemoryEventBus` | without Redis, viewers only see the traffic of their own process |

Requests per day and token quotas are SQL aggregates over `request_logs`, so they stay exact with any number of
processes.

**Operational rule:** with SQLite, run one replica. In Kubernetes that means `replicas: 1`, a `ReadWriteOnce`
PersistentVolumeClaim for `/data` on local or block storage (not NFS), and `strategy: Recreate` so the old pod releases
the file before the new one opens it. `deploy/k8s/standard` ships exactly that.

### 3.9 Running several replicas

The Kustomize path `deploy/k8s/ha` runs **two** replicas, which is supported with:

| Requirement | Why | Shipped in |
|---|---|---|
| PostgreSQL (or MySQL) via `DATABASE_URL` | every replica sees the same servers, rules, users and keys | `ha/secret.yaml` |
| `REDIS_URL` | events fan out to every replica's WebSockets, so any topology shows all traffic | `ha/secret.yaml` |
| A fixed `RMT_SECRET_KEY` | **required**: each pod would otherwise generate its own secret, so a session cookie from one pod is rejected by the other and upstream keys encrypted by one pod cannot be decrypted by the other | `ha/secret.yaml` |
| A `ReadWriteMany` volume for `/data` | an avatar uploaded through one replica is served by every replica; needs a shared StorageClass (NFS, CephFS, Longhorn RWX, EFS, Azure Files), otherwise the claim stays `Pending` | `ha/pvc.yaml` |
| Readiness on `/readyz` | a pod that cannot reach the database receives no traffic | `ha/deployment.yaml` |

Keep the per-process caveats of [3.8](#38-why-the-sqlite-deployment-is-single-replica) in mind: divide
`max_concurrent_requests` and rpm limits by the replica count (or route capacity-limited servers through one replica),
and expect each replica to probe every server.

### 3.10 Backup and restore

**SQLite, online** (consistent while RMT is running, uses SQLite's backup API from Python's standard library):

```bash
docker exec rmt python -c "import sqlite3; src = sqlite3.connect('/data/rmt.db'); dst = sqlite3.connect('/data/rmt-backup.db'); src.backup(dst); dst.close(); src.close()"
docker cp rmt:/data/rmt-backup.db ./rmt-backup.db
docker cp rmt:/data/.secret_key ./rmt-secret_key   # without it, stored upstream API keys cannot be decrypted
```

**SQLite, offline:** stop the container (`docker compose -f deploy/docker-compose.yml stop`) and copy `rmt.db`, plus
`rmt.db-wal` / `rmt.db-shm` if present, `.secret_key` and `db_config.json` from the `rmt_data` volume.

**Restore:** stop RMT, put `rmt.db` (remove stale `-wal` / `-shm` files) and the matching `.secret_key` back into the
data directory, start RMT. `schema_sync` upgrades an older backup on start.

**PostgreSQL / MySQL:** use the engine's own tools (`pg_dump`, `mysqldump`) and back up `RMT_SECRET_KEY` with them.

**Avatars** are plain files in `avatars/` inside the data directory: copy that folder along with the database (an
avatar whose file is missing falls back to the default icon in the UI).

---

## 4. Security & Privacy

RMT is built for isolated homelabs and air-gapped VLANs: it has to keep working with no internet access at all, it
must never send anything anywhere the operator did not point it, and it sits in front of machines that hold private
prompts. This section documents how the code enforces that.

### 4.1 Security posture at a glance

| Property | Default | Enforced by |
|---|---|---|
| No outbound traffic except configured backends | always | code review rule + `test_offline_assets.py`, `src/test/offline-assets.test.ts` |
| No telemetry, analytics, crash reporting or update checks | always | no such dependency exists; [CONTRIBUTING.md](../CONTRIBUTING.md) forbids adding one |
| Web UI and API docs fully self-hosted | always | Vite bundle; vendored Swagger UI |
| Admin surface separated from inference | inference port serves `/v1` only; `/v1` off on the admin port | `InferenceApp`, `EndpointAliasMiddleware` |
| Prompts and responses not stored | *Log chat prompts & responses* **off** | `GatewaySettings.log_chat_content` |
| Forged client IPs ignored | trust only `127.0.0.1,::1` | `ProxyHeadersMiddleware` + `FORWARDED_ALLOW_IPS` |
| Passwords and passcodes | Argon2 | `core/security.py` |
| Sessions | HttpOnly, `SameSite=Strict`, `Secure` with TLS; end on logout, password change / reset and deactivation | `api/auth.set_session_cookie`, `User.end_sessions` |
| Brute force | 5 login (and kiosk) attempts per client IP per minute, concurrent bursts included | `api/auth.LoginRateLimiter` |
| First run | the setup wizard needs the setup code from the log | `api/auth._require_setup_code` |
| Framing (clickjacking) | web UI pages refuse every frame (`frame-ancestors 'none'`, `X-Frame-Options: DENY`) except the kiosk display, which a dashboard may embed; inside a frame the app shows only the kiosk | `services/bootstrap.FRAME_HEADERS`, `App.tsx` `KioskOnlyInFrames` |
| Admin UI over TLS | self-signed RSA-4096 certificate on first start | `core/tls.py` |
| Kiosk wall display | **off**; 10-digit passcode; read-only token | `api/kiosk.py` |
| Supply chain | exact pins, hashed lockfiles, digest-pinned images, SHA-pinned actions | `uv.lock`, `package-lock.json`, `deploy/Dockerfile`, CI |

Two defaults favour friction-free single-user setups and **should be revisited before exposing the inference port
beyond a trusted network**: *Require API keys for /v1 requests* is **off**, and the admin certificate is self-signed.

### 4.2 Offline-first and air-gapped operation

**Outbound traffic inventory.** At runtime RMT opens connections only to:

| Destination | When | Configured by |
|---|---|---|
| Each `BackendServer` base URL | proxying, health probes, model discovery | an admin, per server |
| `https://api.anthropic.com`, `https://generativelanguage.googleapis.com`, `https://api.openai.com` (`proxy_stream.DEFAULT_CLOUD_BASES`) | **only** for an Anthropic, Gemini or OpenAI backend an admin added with an empty base URL | an admin, per server |
| UDP broadcast (default `255.255.255.255:9`) | Wake-on-LAN magic packets | an admin, per server |
| A backend's webhook relay URL | Wake-on-LAN through a relay | an admin, per server |
| A backend host, bare TCP connect | Wake-on-LAN probes; MAC detection on save (`detect_mac`, which then reads `/proc/net/arp`) | an admin, per server |
| `DATABASE_URL` | PostgreSQL / MySQL | operator environment or setup wizard |
| `REDIS_URL` | multi-replica event fan-out | operator environment |

Nothing else: no update checks, no crash reporting, no analytics, no remote configuration, no font or script CDNs.
`tls.detect_local_ip` (used to put the LAN address into the self-signed certificate) calls `connect()` on a UDP
socket, which selects a route but **sends no packet**.

**The browser side is self-contained too.** Every font, icon, script and stylesheet ships in the Vite bundle: font
stacks in `tailwind.config.js` name locally installed fonts with system fallbacks, icons are `lucide-react`
components, React Flow runs with `proOptions={{ hideAttribution: true }}` (no outbound attribution link), and `fetch`
and the WebSocket only talk to the page's own origin. `frontend/src/test/offline-assets.test.ts` fails on any remote
host in `index.html`, `src/index.css` or `tailwind.config.js`.

**Installing on an air-gapped network.** Building the image needs the internet (base images, npm registry, PyPI);
running it does not:

```bash
# on a connected machine: the published image the Compose file names (or build it: deploy/README.md)
docker pull --platform linux/amd64 ejo2001/route-me-there:1   # linux/arm64 for a Raspberry Pi
docker save ejo2001/route-me-there:1 | gzip > rmt-image.tar.gz

# copy rmt-image.tar.gz and the repository's deploy/ folder across, then on the isolated host
docker load < rmt-image.tar.gz
docker compose -f deploy/docker-compose.yml up -d --pull never
```

On an air-gapped Kubernetes cluster, push the image to the internal registry (pinned by digest) and replace the
sample Ingress's `cert-manager.io/cluster-issuer: letsencrypt-prod` annotation with an issuer for your internal CA:
Let's Encrypt cannot reach an isolated cluster.

### 4.3 Vendored Swagger UI

FastAPI's built-in documentation page (`docs_url`) loads its JavaScript and CSS from `cdn.jsdelivr.net` and its favicon
from `fastapi.tiangolo.com`; on an isolated network it renders blank, and on a connected one it tells a third party
that someone opened your API docs. RMT therefore:

- creates the app with `docs_url=None` and `redoc_url=None` (ReDoc has no bundled copy, so it is off entirely);
- serves its own page at **`/api/docs`** (`main._mount_api_docs`) with `swagger-ui-bundle.js`, `swagger-ui.css` and
  `favicon-32x32.png` from `backend/app/vendor/swagger-ui/`, mounted at `/api/docs/static/`;
- sets Swagger UI's `validatorUrl` to `"none"`, so the spec URL is never sent to `validator.swagger.io`;
- keeps FastAPI's OAuth2 redirect route, also self-hosted.

The vendored files are **byte-identical** to `swagger-ui-dist@5.34.1` from npm (Apache-2.0; `LICENSE`, `NOTICE` and
the bundle's licence file ship alongside), and the tarball's `sha512` integrity is recorded in
`backend/app/vendor/swagger-ui/README.md` together with the update procedure. `backend/tests/test_offline_assets.py`
fails if the page references anything outside the app. The docs are reachable on the admin port only.

### 4.4 Network segmentation: the dual-port contract

| | Admin listener (`PORT`, 8443) | Inference listener (`API_PORT`, 8000) |
|---|---|---|
| Intended audience | administrators, on a management network | every client that calls models, on the LAN |
| Web UI, `/api/*`, WebSockets, `/metrics`, `/api/docs` | yes | **404** (WebSockets closed with code 1008) |
| `/v1/*`, `/api/<slug>/v1/*` | only with *Allow /v1 on the admin port*, or when no inference listener exists | yes |
| `/healthz` | yes | yes |

The rule "anything that is not inference must stay unreachable on the inference port" is a project invariant
(AGENT.md §5.4) and is covered by `backend/tests/test_dual_port.py`; the Docker CI workflow re-checks it against the
built image. Expose `8000` to clients and keep `8443` on a management network or behind an authenticating proxy.

Emulated providers (Ollama API on 11434, Wyoming on 10300 by default) are further ports, opened only once an admin
turns one on, serving only their protocol (never `/api/admin`, never `/v1`) behind an allow-list checked at accept and,
for Ollama, optionally an RMT API key; see [1.15](#115-emulated-providers-ollama-api-and-wyoming). Docker publishes
none of them by default (`deploy/docker-compose.yml` lists them as commented lines; the image does not `EXPOSE` them),
but with `network_mode: host` an enabled emulation is reachable on the host at once.

### 4.5 Client identity and X-Forwarded-For spoofing

RMT uses the client's IP address for security decisions: the login and kiosk brute-force limits are keyed on it
(`auth.client_ip`), and it is stored in request logs and on API keys (`ApiKey.last_ip`, `recent_ips`). A client that
could choose its own IP could reset its brute-force bucket with every attempt, or plant a false address in the logs.

**The attack.** `X-Forwarded-For` is an ordinary request header, so anyone can send:

```http
POST /api/auth/login HTTP/1.1
X-Forwarded-For: 203.0.113.77
```

An application that reads that header directly believes it, and a fresh value per request means a fresh rate-limit
bucket per guess.

**The defence.**

1. Uvicorn runs with `proxy_headers=False` on both listeners, so the server itself never rewrites the client address.
2. `create_app()` adds Uvicorn's `ProxyHeadersMiddleware` **last**, which makes it the **outermost** layer of the app
   on both listeners, with `trusted_hosts = FORWARDED_ALLOW_IPS` (default `127.0.0.1,::1`).
3. The middleware applies `X-Forwarded-For` / `X-Forwarded-Proto` **only when the TCP peer is trusted**. It then
   walks the header from the right and takes the **right-most address that is not itself a trusted proxy**: entries
   a client prepended to the left are never reached.
4. Application code never reads the header by hand. `auth.client_ip` and `v1_proxy.client_ip_of` both use
   `request.client`, the address the middleware settled on.

| Peer | `X-Forwarded-For` sent | `request.client.host` |
|---|---|---|
| `192.168.1.50` (direct client) | `203.0.113.77` (forged) | `192.168.1.50`: the header is ignored |
| `127.0.0.1` (nginx on the same host) | `192.168.1.50` (added by nginx) | `192.168.1.50` |
| `127.0.0.1` (nginx) | `203.0.113.77, 192.168.1.50` (forged entry + nginx's) | `192.168.1.50`: the right-most untrusted hop |

**Configuring it.** Behind a reverse proxy on another host, add that proxy's address (IPs or CIDRs) to
`FORWARDED_ALLOW_IPS`, for example `127.0.0.1,::1,192.168.1.10`, and make the proxy append the real peer
(`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` in nginx). The Kubernetes ConfigMap sets `*` because
the pods are reachable only through the ClusterIP Service and ingress-nginx; narrow it to the ingress controller's pod
CIDR when other workloads share the cluster, and **never keep `*` once a Service exposes the pods directly**
(LoadBalancer, NodePort): any client could then forge its address.

### 4.6 Authentication, sessions and API keys

- **Accounts.** Passwords are hashed with Argon2 (`argon2-cffi`'s `PasswordHasher`, Argon2id). The first account is
  created in the setup wizard or from `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD`.
- **First-run setup code.** Until that first account exists, `/api/auth/setup` and `/api/auth/setup/test-db` answer
  `403` without the `X-RMT-Setup-Code` header holding the code logged at start-up (`security.setup_code`: 80 bits,
  HMAC of the application secret, so every replica and restart prints the same code). Only someone who can read the
  log claims a fresh instance or makes it probe database hosts. The sample admin Ingress additionally answers
  private networks only (`whitelist-source-range`).
- **Brute force.** `LOGIN_MAX_FAILURES_PER_MINUTE` (5) attempts per client IP in a sliding one-minute window, then
  `429` with `Retry-After: 60`; a successful login clears the window. `LoginRateLimiter.acquire` counts an attempt
  and checks the budget in one synchronous step *before* the password is verified, so 30 concurrent guesses get 5
  answers and 25 `429`s rather than slipping through while the first ones are still hashing. The kiosk passcode
  endpoint has its own limiter with the same budget. Argon2 runs on two dedicated threads (`security.ARGON2_WORKERS`),
  never on the event loop that also serves `/v1`, so a login flood cannot stall inference. An unknown username is
  verified against a decoy hash: it takes as long as a wrong password, so the response time does not reveal which
  accounts exist.
- **Sessions.** An HS256 JWT signed with the application secret, expiring after `JWT_EXPIRE_MINUTES` (720), in a cookie
  that is `HttpOnly`, `SameSite=Strict`, `Path=/` and `Secure` whenever TLS is on (`COOKIE_SECURE` overrides it for TLS
  terminated at a proxy). `SameSite=Strict` keeps the cookie off cross-site requests, which is RMT's CSRF defence.
- **Ending sessions.** Every token carries the account's session epoch (`sep` claim, `users.session_epoch`, migration
  0014), and `deps._user_from_token` accepts it only while the epoch matches. `User.end_sessions` moves the epoch on,
  which ends every session of the account on every device, copies of the cookie included:
  - **signing out** ends them all, not only this browser's;
  - **changing your password** ends every other session; this browser gets a fresh cookie and stays signed in;
  - **an admin resetting a password** ends all of that account's sessions (an admin resetting their own keeps this
    browser signed in);
  - **deactivating an account** ends them, and re-enabling it later does not bring them back.

  Tokens issued before migration 0014 carry no epoch and count as 0, so an upgrade signs nobody out. An open topology
  WebSocket checks its cookie again at every heartbeat (20 s): a deleted, deactivated or signed-out account's stream
  closes (1008), and a changed role or server list applies from then on.
- **One account per token.** SQLite gives a deleted user's id to the next account created, so the id in a token
  (`sub`) is not enough. Every token carries `ref`, the account's `identity_ref` (id and the moment it was created, to
  the microsecond the database keeps), and is accepted only for that account. A token from before `ref` existed is
  accepted only when it was issued (`iat`, which every release set) in or after the second its account was created:
  an account that got a deleted one's id was created after every token of the deleted one. Such tokens run out
  within `JWT_EXPIRE_MINUTES`, so nobody is signed out by the upgrade. `users.created_at` is NOT NULL on every
  database RMT has made since 1.0.0 (Alembic 0001, `create_all`, users are only ever inserted through the ORM with
  its default), which `tests/test_session_identity.py` pins.
- **Authorisation.** `require_user`, `require_admin` and `require_permission("can_manage_routes" | "can_manage_backends")`
  guard the admin API. Standard users see only their own keys, logs and statistics, only their permitted servers,
  and only their own traffic on the topology socket (`ws.event_visible`).
- **API keys.** `rmt-sk-` followed by 40 random URL-safe characters; only the SHA-256 digest and an 8-character prefix
  are stored. Each key can carry an ACL (servers, models), rpm / rpd limits, daily and monthly token quotas, a maximum
  number of uses and an expiry date, on top of its owner's quotas. *Enabled* pauses a key; deleting it is permanent.
  What an admin sets on a key owned by another account is recorded in `ApiKey.admin_limits` and binds the owner: their
  edits may lower limits, bring the expiry forward and drop models or servers, never raise, clear or extend them
  (`403`), and only an admin enables a key an admin paused. Keys no admin touched stay entirely the owner's.
- **Stored upstream secrets.** A server's API key is sent only to the address and provider it was stored for, its
  wake-webhook token only to its webhook URL: an edit that moves either drops the stored secret unless it brings a new
  one, and the connection test reuses a stored key only for an unchanged server the caller may use.

### 4.7 Privacy of prompts and responses

- **Metadata-only logging by default.** A request log row records model names, server, status, timings, token
  counts, key, user and client IP. Prompt and response text are captured only while an admin has switched on
  *Log chat prompts & responses* (`log_chat_content`), and never written to the application log. Media requests
  (audio, transcripts, images, video) are never captured at all.
- **Kiosk privacy is enforced server-side.** The kiosk receives users only if they are ticked in *Show Specific Users
  on Kiosk* (new accounts stay hidden), keys are hidden by default, model names can be hidden (and with them the
  `applied_params` / `applied_headers` of tuned requests), and MAC addresses are always removed
  (`kiosk.KioskPrivacy`), so hiding something never depends on the browser.
- **Hardware metrics stay local.** CPU and memory readings go only to the gateway's own topology sockets (see
  [5.2](#52-websocket-endpoints-and-frames)); they are never sent off the machine. "No telemetry" means nothing about
  RMT or its users leaves your network.

### 4.8 Application security rules

These are project rules (AGENT.md §6.3), guarded by `backend/tests/test_security_hardening.py` and
`frontend/src/test/redirect.test.tsx`:

| Class | Rule |
|---|---|
| SQL injection | ORM expressions or `sa.text()` with bound parameters only; the one f-string (`schema_sync._add_columns`) splices hard-coded table names and SQLAlchemy-compiled DDL |
| XSS | React escaping only: no `dangerouslySetInnerHTML`, `innerHTML` or `href` / `src` built from user data |
| Open redirects | post-login redirects go through `lib/utils.safeRedirectPath` (same-origin paths only) |
| Path traversal | resolve, then require containment ([3.6](#36-path-traversal-protections)) |
| Information leaks | `FastAPI(debug=False)`; unexpected exceptions are logged with `log.exception` and answered with a generic message, never `str(exc)` or a traceback; upstream messages a user can act on are shown, first line only |
| Clickjacking | the web UI's pages are sent with `Content-Security-Policy: frame-ancestors 'none'` and `X-Frame-Options: DENY` (plus `Referrer-Policy: same-origin`, `X-Content-Type-Options: nosniff`), so no other page can frame them. The one exception is `/kioskTopology` (exactly that path), so a dashboard can embed the wall display. In-app navigation loads no new page, so inside a frame every other route leads back to the kiosk (`KioskOnlyInFrames`, `lib/utils.isFramed`) and the admin UI is never drawn there |
| Secret files | created owner-only (`security.write_private_file`, mode `0600` from the first byte): `.secret_key`, `certs/key.pem`, `db_config.json` |

### 4.9 TLS

On first start with `TLS_ENABLED=true` (the default), `core/tls.ensure_self_signed_cert` creates an **RSA-4096**
certificate valid for **10 years** in `$RMT_DATA_DIR/certs` (or `TLS_CERT_DIR`), with subject alternative names for
`localhost`, `127.0.0.1`, the host name, its FQDN and the detected LAN address. To use your own certificate, put
`cert.pem` and `key.pem` into `TLS_CERT_DIR`, or terminate TLS at a reverse proxy and run RMT with
`TLS_ENABLED=false` and `COOKIE_SECURE=true`. The inference listener speaks plain HTTP unless `API_TLS_ENABLED=true`,
in which case it uses the same certificate.

### 4.10 Container and Kubernetes hardening

| Control | Docker image (`deploy/Dockerfile`) | Kubernetes (`deploy/k8s/{standard,ha}/deployment.yaml`) |
|---|---|---|
| Architectures | `linux/amd64` and `linux/arm64` (Raspberry Pi 4 / 5 with a 64-bit OS): every base image is pinned by its multi-arch index digest; CI builds and boots both | the same image on amd64 and arm64 nodes |
| Non-root | `USER rmt` (system user 999:999, no login shell) | `runAsNonRoot: true`, `runAsUser` / `runAsGroup` 999 (a numeric id: kubelet cannot verify a user name), `fsGroup: 999` |
| Privilege escalation | n/a | `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]` |
| Kubernetes API | n/a | `automountServiceAccountToken: false`: RMT never calls it, so no token is mounted |
| Seccomp | runtime default | `seccompProfile: RuntimeDefault` |
| Filesystem | writable `/data` volume only needed | `readOnlyRootFilesystem: true`; PersistentVolumeClaim for `/data` (RWO `standard`, RWX `ha`), `emptyDir` for `/tmp` |
| Health | `HEALTHCHECK` → `deploy/healthcheck.py` → `/healthz` | `livenessProbe` `/healthz`, `readinessProbe` `/readyz` |
| Resources | n/a | requests 250m CPU / 384Mi, limits 2 CPU / 1Gi |
| Image | multi-stage; no build tools in the runtime stage; dependencies from `uv.lock` with `--frozen`; `.dockerignore` keeps host installs (`node_modules`, `.venv`), build output, `.env` files and data out of the build context | pin your published image by digest |

Docker Compose uses `network_mode: host` so magic packets can reach the LAN. That shares the host's network
namespace with the container; if you do not need Wake-on-LAN broadcasts, use the commented `ports:` block instead and
wake servers through webhook relays.

### 4.11 Supply chain

| Ecosystem | Pinning | Verification |
|---|---|---|
| Python | every direct dependency `==` in `backend/pyproject.toml`; `uv.lock` pins the full tree with hashes; the image runs `uv sync --frozen` | `pip-audit` against the hashed export (weekly and per pull request) |
| npm | exact versions in `frontend/package.json` (`.npmrc`: `save-exact=true`); `package-lock.json` committed; installs with `npm ci` | `npm audit` (0 vulnerabilities at V1), `npm audit signatures` |
| Docker | the `# syntax=` frontend, both `FROM` images and the `COPY --from` uv binaries pinned as `name:tag@sha256:…`, the digest of the multi-arch index (it must keep an arm64 variant) | `tests/test_deploy_manifests.py`; the CI pin check; `docker-build.yml` builds and boots linux/amd64 and linux/arm64 |
| GitHub Actions | every `uses:` pinned to a full commit SHA, release tag in a comment | the CI pin check |
| Vendored Swagger UI | byte-identical copy of `swagger-ui-dist@5.34.1`, `sha512` recorded | README in `backend/app/vendor/swagger-ui/` |

The CI pipelines that enforce this are described in [DEVELOPMENT.md](DEVELOPMENT.md#10-continuous-integration).

**The build toolchain is pinned as well.** `uv.lock` pins the dependency tree but not the build backend, and uv
builds this project whenever it installs it (for example during the image's final `uv sync --frozen --no-dev`).
`backend/pyproject.toml` therefore pins the backend, `[build-system] requires = ["hatchling==1.33.0"]`, and every
package hatchling needs through `[tool.uv] build-constraint-dependencies` (`packaging`, `pathspec`, `pluggy`,
`tomlkit`, `trove-classifiers`, each `==`). uv records those constraints in the `[manifest]` section of `uv.lock`, so
`uv lock --check` fails if the two drift apart. Unlike the locked tree, build packages are pinned by version only,
not by hash. PyPI never lets a published file be replaced, so the files behind these versions cannot change, although
a maintainer could still add a new file to an existing version.

### 4.12 Production hardening checklist

| ✅ | Action | Why |
|---|---|---|
| ☐ | Turn **Require API keys for /v1 requests** on before the inference port is reachable by anything you do not fully trust | anonymous access is the friction-free default |
| ☐ | Create the admin account right after the first start (or set `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD`) | until then anyone who can read the log has the setup code |
| ☐ | Keep port `8443` on a management network, VPN or behind an authenticating proxy | it serves the admin UI, `/metrics` and the API docs |
| ☐ | Replace the self-signed certificate (or terminate TLS at a proxy with `COOKIE_SECURE=true`) | browsers warn about self-signed certificates and users learn to click through warnings |
| ☐ | Set `FORWARDED_ALLOW_IPS` to exactly your reverse proxies | otherwise rate limits and logs see the proxy's address, or trust too much |
| ☐ | Set a fixed `RMT_SECRET_KEY` from a secret store and back it up | required for several replicas; needed to decrypt stored upstream keys after a restore |
| ☐ | Give users and API keys the narrowest ACLs and quotas that work | limits the damage of a leaked key |
| ☐ | Leave *Log chat prompts & responses* off unless you are debugging | prompts often contain private data |
| ☐ | Restrict `/metrics` (and `STATUS_SUMMARY_PUBLIC=false`) to your monitoring hosts | operational data about your models and users |
| ☐ | Back up the database and the secret ([3.10](#310-backup-and-restore)) | recovery |
| ☐ | Watch the weekly **Security Scan** workflow | advisories published after a dependency was locked |

---

## 5. Frontend Scaling

The live topology must stay correct and smooth from a phone-sized browser to a 32:9 ultrawide on a wall, with
requests appearing, queuing, streaming and finishing many times a second, and with viewers that connect in the
middle of it all. It is built from three pieces: an event stream from the gateway, a **pure reducer** in the browser
that turns events into state, and a React Flow canvas with a single **camera** that keeps everything in frame.

### 5.1 Real-time data flow

```mermaid
flowchart LR
    ENG["RouterEngine._publish"] --> IF["InFlightRequests<br/>per process"]
    ENG --> BUS["Event bus<br/>in-memory or Redis"]
    HWK["HealthWorker / WolService"] --> BUS
    BUS --> Q1["Subscription queue<br/>max 1000, drop oldest"]
    BUS --> Q2["Subscription queue"]
    Q1 --> WS1["/api/ws/events<br/>filtered by event_visible"]
    Q2 --> WS2["/api/kiosk/topology/stream<br/>filtered by KioskPrivacy"]
    IF -. SNAPSHOT and HEARTBEAT .-> WS1
    IF -. SNAPSHOT and HEARTBEAT .-> WS2
    HWM["HardwareMonitor"] -. HARDWARE every 2 s .-> WS1
    HWM -. only with kiosk_show_hardware .-> WS2
    WS1 --> R1["useRealtimeEvents<br/>pure reducer lib/events.ts"]
    WS2 --> R2["KioskTopology<br/>same reducer"]
    R1 --> G1["TopologyGraph<br/>dashboard"]
    R2 --> G2["TopologyGraph<br/>kiosk"]
```

### 5.2 WebSocket endpoints and frames

| Endpoint | Credential | Who sees what |
|---|---|---|
| `/api/ws/events` | session cookie (any signed-in account) | admins see every event; standard users see events tagged with their own `user_id` plus status changes of the servers they may use (`ws.event_visible`) |
| `/api/kiosk/topology/stream` | kiosk token only | everything, passed through `KioskPrivacy` (users, keys, model names, MAC addresses) |

Neither socket exists on the inference port: `InferenceApp` closes every WebSocket there with code 1008.

| Frame | Sent | Contents |
|---|---|---|
| `SNAPSHOT` | on connect, and whenever the client sends the text `snapshot` | servers (status, latency, Wake-on-LAN), `active_connections`, `in_flight` (requests already running), `hardware`, the viewer's identity |
| engine and health events | as they happen | see [Appendix A](#appendix-a-event-catalogue) |
| `HEARTBEAT` | at least every 20 s (`HEARTBEAT_SECONDS`), also while other events flow | `active_connections`, `in_flight_ids` |
| `HARDWARE` | every 2 s (`HARDWARE_SECONDS`); on the kiosk only while *Show Hardware Metrics on Kiosk* is on | CPU %, core count, memory % and bytes of the gateway host |

Every event carries a `type` and a `ts`, and every engine event carries the request's identity tags (`request_id`,
key, user, `anonymous`), so the UI attributes traffic without another lookup. `HARDWARE` is read **per socket** from
the local host, never through the event bus: with several replicas each one reports its own machine.

### 5.3 Late joiners, heartbeats and ghost requests

Three mechanisms keep every open screen consistent with the gateway, whenever it connected:

- **Late joiners.** `InFlightRequests` follows every request from `REQUEST_STARTED` to `STREAM_FINISHED` /
  `REQUEST_COMPLETED` / `REQUEST_FAILED` and keeps its events. A new socket receives them in its `SNAPSHOT`
  (`in_flight`: `request_id`, `age_ms`, `events`), and `events.replayInFlight` replays them through the reducer, so a
  screen opened in the middle of a long generation draws it at once with the right elapsed time.
- **Silent requests.** A request waiting in a busy server's queue publishes nothing. Every `HEARTBEAT` lists the ids
  still open on the gateway (`in_flight_ids`), and `events.keepAlive` refreshes those entries so the UI never ages
  them out. The gateway itself only forgets an entry whose end it never saw (a crash) after 600 s of silence
  (`REQUEST_TTL_SECONDS` / `STREAM_TTL_SECONDS`); a request held at the gateway for a slot is never aged out, and each
  entry keeps at most 64 events (`MAX_EVENTS_PER_REQUEST`), so a snapshot stays bounded.
- **Ghosts.** An entry whose end the browser missed (a dropped socket, another replica) is pruned on the client:
  request-phase entries after `GHOST_MS` (90 s) of silence, streams after 10 minutes. `syncOpenStreams` additionally
  never shows more streaming entries than the gateway's `active_connections` (entries younger than 5 s excepted).

### 5.4 The browser side: socket lifecycle and the pure reducer

`hooks/useRealtimeEvents.ts` owns one WebSocket per view:

| Situation | Behaviour |
|---|---|
| Socket opens | dispatches `connected`; if no `SNAPSHOT` arrives within 1 s (a proxy held it back), it sends `snapshot` |
| Socket drops | reconnects after 500 ms (`RECONNECT_BASE_MS`), doubling per failure, never later than 5 s (`RECONNECT_MAX_MS`) |
| Socket closes before it ever opened | calls `onHandshakeFailed`: the browser hides a 403 handshake, so `RealtimeProvider` re-checks `/api/auth/me` and sends an expired session to `/login` instead of retrying forever |
| A replaced socket still delivers frames | ignored: a late `disconnected` from an old socket would wipe the state the new socket just replayed |
| Clock | a `tick` every 100 ms (`TICK_MS`) drives elapsed timers and decay; an idle state skips re-renders |

All interpretation happens in `lib/events.ts`, a **pure reducer** with no I/O, timers or DOM access: given the same
events it always produces the same state, which is why most of the topology's behaviour is unit-tested in jsdom
(`frontend/src/test/events.test.ts`, `arms.test.ts`, `topology-*.test.tsx`). In-flight requests are keyed by
`request_id`; they start at `REQUEST_STARTED` (`phase: "request"`), get their servers from `ROUTE_DECISION`, switch
to `phase: "response"` at `STREAM_STARTED`, and are released in the same step that handles their end. Release is
immediate and kind-agnostic: every glow on the request's path (stream, race, fallback, wake) goes dark at once unless
another in-flight request still uses that wire.

### 5.5 Several replicas behind one topology

With `REDIS_URL` set, every replica publishes to and listens on the `rmt:events` channel, so a topology connected to
any replica shows the traffic of all of them. The parts that stay per replica are listed in
[3.8](#38-why-the-sqlite-deployment-is-single-replica); for the topology that means the late-joiner snapshot and the
heartbeat ids cover only the replica the browser is connected to (unlisted entries are therefore never dropped by a
heartbeat), and hardware meters show that replica's host.

Long-lived connections need a proxy that does not buffer or time them out. The sample Ingress sets
`proxy-read-timeout` / `proxy-send-timeout` to 3600 s and `proxy-buffering: "off"` for SSE streams and WebSockets;
apply the same to any reverse proxy in front of RMT.

### 5.6 Rendering at scale

The browser tracks **every** in-flight request (the map itself is never capped), but what it draws is bounded:

| Bound | Default | Configurable |
|---|---|---|
| Request lanes drawn per hop (`events.capLanes`), the outermost tag reads `+N more` | 5 (`MAX_LANES_PER_HOP`) | *Max Connection Visuals*, 1–20 (Settings → Kiosk Display Mode), used by dashboard and kiosk |
| In-flight request lines per server card | 3 (`BACKEND_REQUESTS_SHOWN`), then `+N more` | no |
| Model chips per server card | 4 (`BACKEND_MODELS_SHOWN`), busy models first, then `+N more` | no |
| Key chips per user card before collapsing | 3 (`KEYS_COLLAPSED`) | no |

Other rules that keep the canvas cheap and stable:

- **Stable node objects.** React Flow hides a node until it has been measured. Both graphs keep nodes in
  `useNodesState` and fold each new layout in with `lib/graph.mergeNodes` (keeps `measured`, selection, positions of
  dragged nodes), so a poll or an event never makes cards flicker or vanish.
- **Arms are drawn inside the edges.** Each request lane ("arm") is an SVG path with its cable tag drawn on the same
  curve (`<textPath>`), so there is no HTML overlay to reposition on every frame.
- **Timers tick at 10 Hz,** with hundredths of a second below 10 s, tenths from 10 s and minutes from 60 s.

### 5.7 Layout engine: from a laptop to a 32:9 ultrawide

The topology has three columns: clients (or the **User & Keys** column), the gateway, and the servers.

| Parameter | Value | Effect |
|---|---|---|
| Resting columns (`COL`) | x = 40 / 1440 / 2890 | 1000 px of free space per hop, suits 16:9 to 32:9 walls at rest |
| Card widths | clients 400 px, gateway 450 px, servers 500 px | "jumbo TV" cards: titles `text-3xl`, stat values `text-4xl` |
| Column stretch per request beyond the first on a hop (`HOP_STRETCH_PER_LANE`) | 120 px | busy hops widen so parallel arcs stay apart |
| Maximum stretch per side (`MAX_HOP_STRETCH`) | 1500 px, reached at 14 requests | wide enough to fill a 32:9 canvas, bounded so the graph never runs away |
| Gateway vertical shift step (`GATEWAY_SHIFT_STEP`) | 20 px | the gateway moves to where columns and arcs are shortest, in steps so a 100 ms tick never jiggles it |
| Drag threshold (`DRAG_PIN_DISTANCE`) | 8 px | a real drag pins a card; a jittery click does not |

`balanceLayout` computes the stretch and the gateway shift from the arms of the current render; only the outer columns
move, so each hop widens on its own side, and the camera (below) frames the result instead of cropping it.

### 5.8 Kiosk auto-fit: the camera

`TopologyCanvas` has **one** owner of the viewport, a camera that calls React Flow's
`fitBounds(frame, { padding, duration, ease })`. Nothing else moves the view: there is no `fitView` prop and no
`fitView` call, because React Flow's own bounds skip unmeasured nodes and know nothing about the request arcs.

**What is framed.** `layoutFrame` → `frameBounds` computes the exact rectangle from **this render's layout**: every
card at the larger of its measured and its laid-out size (a card added a moment ago is never framed at height 0),
server cards at least to `x + BACKEND_CARD_WIDTH`, plus the extents of every arc and cable tag above and below the
baseline (`armExtents`). Rectangles with a NaN, infinite or negative field are ignored (`isValidRect`).

**Padding and safe zones.** The dashboard uses 18 % padding all round (`FIT_BOUNDS.padding = 0.18`). The kiosk keeps
18 % at the sides and reserves **screen-pixel safe zones** above and below for its overlays: 130 px at the top (clock,
toolbar) and 150 px at the bottom (live stats bar), each capped at 20 % of the canvas height (`KIOSK_SAFE_ZONE`,
`SAFE_ZONE_MAX_SHARE`). Safe zones are padding, not extra graph units, because graph units shrink with the zoom and a
tall graph on a 720p wall would slide back under the overlays.

**When the camera moves.**

| Trigger | Move |
|---|---|
| First fit | instant (`duration: 0`), so the page opens framed |
| The canvas changed size (window, fullscreen, rotation) | instant, from a `ResizeObserver` created once per mount, only when the size in whole pixels changed |
| What has to be framed changed (cards added or grown, gateway shift, column stretch, arcs drawn) | animated over 800 ms with an **ease-out cubic** curve (`CAMERA_EASE`), unless a person zoomed, panned or dragged within the last **20 s** (`KIOSK_REFIT_IDLE_MS`) |
| Kiosk **Auto-Fit to Screen** (on by default) | additionally a forced re-frame every **10 s** (`KIOSK_REFIT_EVERY_MS`), skipped within 20 s of a manual interaction |
| Dashboard **Fit view** button | forced re-frame; ends any hold |

Engineering details that make it robust:

- **Deduplicated targets.** The camera remembers the last target as the frame in whole pixels plus the canvas size
  (`frameKey@WIDTHxHEIGHT`). The 100 ms tick rebuilds identical nodes, and restarting the same move every tick would
  freeze the camera, so an identical target schedules nothing.
- **One frame later.** Each move runs in a `requestAnimationFrame`, after React Flow's own `ResizeObserver` has stored
  the canvas size `fitBounds` reads.
- **Ease-out, not ease-in-out.** React Flow's default curve starts at rest; a move retargeted before it ended crept
  along at under 1 % per frame and never arrived. Ease-out moves at once.
- **No re-renders.** All camera state lives in refs; the camera never triggers a React render.
- **Zoom range** 0.05 (`MIN_ZOOM`) to 2.5 on the kiosk and 2 on the dashboard, so every server always fits.

With Auto-Fit off, the kiosk frames itself on load and on resize only and otherwise keeps the zoom a person chose.

### 5.9 Kiosk security model

| Property | Implementation |
|---|---|
| Off by default | `GatewaySettings.kiosk_enabled`; while off, `/kioskTopology` shows a locked screen and the header's TV icon is hidden |
| Unlock | a 10-digit passcode generated by an admin (`POST /api/admin/gateway/kiosk-passcode` returns it once, only its Argon2 hash is stored); `POST /api/auth/kiosk-login` accepts exactly 10 digits and is rate limited per IP |
| Token | a JWT of type `kiosk` with an expiry and `pcv` (a hash of the passcode hash): generating a new passcode or switching the kiosk off ends every kiosk session |
| Least privilege | the kiosk token is accepted only by `app/api/kiosk.py` (`/api/kiosk/topology` and the kiosk stream); `decode_session_token` rejects it everywhere else |
| Isolation from admin sessions | a request that also carries the admin cookie is treated as locked; an admin login deletes the kiosk cookie and a kiosk login deletes the admin cookie, so a wall display never holds admin rights |
| Privacy | `KioskPrivacy` filters users, keys, model names and MAC addresses server-side ([4.7](#47-privacy-of-prompts-and-responses)) |
| Leaving | "Lock / Exit Kiosk" calls `/api/auth/kiosk-logout`; a dropped socket triggers an immediate status re-check |
| Embedding | `/kioskTopology` is the only page another page may frame; inside a frame the app is kiosk-only, so "Lock / Exit Kiosk" returns to the keypad ([4.8](#48-application-security-rules)) |

Display options in Settings → Kiosk Display Mode: **Auto-Fit to Screen** (on), **Show Cable Labels on Kiosk** (off;
bare wires suit dense walls), **Show Hardware Metrics on Kiosk** (off), *Show Specific Users on Kiosk*, key and model
visibility, and **Max Connection Visuals**. Controls and the cursor fade out 5 s after the last mouse movement
(`KIOSK_IDLE_MS`), and the kiosk re-fetches `/api/kiosk/topology` every 15 s next to its live socket.

### 5.10 Running a wall display

- Point a browser in kiosk mode at `https://<rmt-host>:8443/kioskTopology` (for example Chromium's `--kiosk` flag) and
  enter the passcode once; the kiosk cookie keeps the session until the passcode changes or the kiosk is switched off.
- **Embedding it in a dashboard** (a Home Assistant Webpage card or iframe panel): frame exactly
  `https://<rmt-host>:8443/kioskTopology`, the one RMT page another page may frame. Inside the frame, RMT shows only
  the kiosk; "Lock / Exit Kiosk" returns to the keypad. The kiosk cookie is `SameSite=Strict`, so the browser keeps
  and sends it inside a frame only when the dashboard and RMT are the **same site**: the same scheme and registrable
  domain, for example `https://ha.home.example.com` and `https://rmt.home.example.com` behind one reverse proxy. Across
  sites (`http://homeassistant.local:8123` framing `https://rmt.local:8443`) the frame keeps showing the keypad. The
  browser must also trust RMT's certificate: a frame cannot click through a certificate warning.
- Install your CA (or the self-signed certificate) on the display device, or the browser will stop at a warning page
  after every reboot.
- Disable screen blanking and power saving on the display device.
- For a 32:9 ultrawide, leave **Auto-Fit** on and **Show Cable Labels on Kiosk** off: the bounded column stretch fills
  the width, and bare lanes stay readable at a distance.
- If the wall shows a "+N more" tag often, raise **Max Connection Visuals**; the counts are always exact either way.

---

## Appendix A: Event catalogue

| Event | Published by | Meaning |
|---|---|---|
| `REQUEST_STARTED` | `RouterEngine.handle` | a request was accepted and is being routed (`model`, `routing_mode`, `endpoint`, `stream`). Every request event below carries `endpoint` too |
| `REQUEST_QUEUED` | `RouterEngine._queued_event` | the request waits at the gateway for a slot (`backend`, `position`, `active`, `limit`) |
| `BACKEND_BUSY` | `RouterEngine._busy_event` | a server was skipped because it is at its limit (`active`, `limit`, `overflow_backend`) |
| `ROUTE_DECISION` | `RouterEngine._attempt` | a slot is owned and the request is being sent (`backend`, `model`, `upstream_model`, `fallback_used`; with Advanced Settings also `applied_params` (names) and `applied_headers` (a count)) |
| `STREAM_STARTED` | `_tracked_stream`, `_media_stream` | the first chunk is on its way to the client |
| `STREAM_FINISHED` | `_tracked_stream`, `_media_stream` | `data: [DONE]` (or the end of the stream, or of a media answer) reached the client |
| `REQUEST_COMPLETED` | `_record` | the request is over and logged: status (`499` = client gone), tokens, duration |
| `REQUEST_FAILED` | `handle` | routing failed with an error status and message |
| `FALLBACK` | engine | the request moved to a fallback server or model |
| `TIMEOUT` | engine | a timeout switch expired; the fallback answers |
| `RACE_STARTED`, `RACE_WINNER`, `RACE_CANCELLED`, `RACE_FAILED` | engine | race lifecycle |
| `GROUP_SELECTED` | `_route_group` | a group or load-balancer member was chosen (`balancer: true` for the Load Balancer block; `race_as_balance: true` for a race rule serving a media request) |
| `WOL_TRIGGERED`, `WAKING` | `WolService`, engine | a wake-up was sent; a server is waking and the request is held |
| `BACKEND_STATUS`, `BACKEND_LATENCY` | `HealthWorker` | health transitions and probe latency |
| `MODELS_SYNCED` | `HealthWorker`, admin API | a server's discovered model list changed |
| `SNAPSHOT`, `HEARTBEAT`, `HARDWARE` | the WebSocket endpoints | see [5.2](#52-websocket-endpoints-and-frames) |
| `EMULATION_STATUS` | `EmulationManager` | an emulation listener's state on one replica (`kind`, `replica`, `state`, `address`, `port`, `error`, `active_connections`, `last_rejected`; `changed: true` on a change, none on the 30 s heartbeat). Admins only, never the kiosk |
| `EMULATIONS_CHANGED` | `EmulationManager` | an admin saved emulation settings on `replica`: the other replicas reconcile at once. Admins only, never the kiosk |

Request events of a request that came through an emulation also carry `source` (`ollama`, `wyoming`); /v1 events have
no such field.

## Appendix B: Operational configuration reference

The complete list with defaults is in [`.env.example`](../.env.example) (source checkouts) and
[`deploy/.env.example`](../deploy/.env.example) (Docker Compose). The settings that matter most for operations:

| Variable | Default | Section |
|---|---|---|
| `RMT_DATA_DIR` | `/data` | [3.5](#35-the-data-directory) |
| `DATABASE_URL` | SQLite in the data directory | [3.1](#31-supported-engines) |
| `REDIS_URL` | unset (in-memory bus) | [2.14](#214-event-fan-out-and-back-pressure), [5.5](#55-several-replicas-behind-one-topology) |
| `RMT_SECRET_KEY` | generated into `.secret_key` | [3.7](#37-secrets-at-rest) |
| `TLS_ENABLED`, `TLS_CERT_DIR`, `COOKIE_SECURE` | `true`, `$RMT_DATA_DIR/certs`, follows TLS | [4.9](#49-tls) |
| `PORT`, `API_PORT`, `API_ENABLED`, `API_TLS_ENABLED` | `8443`, `8000`, `true`, `false` | [1.2](#12-process-model-one-event-loop-two-listeners) |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` | [4.5](#45-client-identity-and-x-forwarded-for-spoofing) |
| `LOGIN_MAX_FAILURES_PER_MINUTE`, `JWT_EXPIRE_MINUTES` | `5`, `720` | [4.6](#46-authentication-sessions-and-api-keys) |
| `STATUS_SUMMARY_PUBLIC` | `false` | [1.10](#110-observability-endpoints-and-metrics) |
| `HEALTH_CHECK_INTERVAL_SECONDS`, `HEALTH_PROBE_TIMEOUT_SECONDS`, `HEALTH_DEGRADED_LATENCY_MS` | `15`, `5`, `2000` | [1.8](#18-health-checks-model-discovery-and-wake-on-lan) |
| `WOL_POLL_INTERVAL_SECONDS` | `2` | [1.8](#18-health-checks-model-discovery-and-wake-on-lan) |
| `UPSTREAM_CONNECT_TIMEOUT`, `UPSTREAM_READ_TIMEOUT`, `UPSTREAM_WRITE_TIMEOUT`, `UPSTREAM_POOL_TIMEOUT` | `10`, `300`, `30`, `10` | [1.7](#17-upstream-transport) |
| `MAX_UPLOAD_MB`, `MAX_JSON_BODY_KB` | `25`, `1024` | [1.12](#112-media-endpoints-speech-images-and-video-jobs) |
| `CORS_ORIGINS` | none | [1.3](#13-the-asgi-stack) |
| `FRONTEND_DIST` | auto (`/app/static` or `frontend/dist`) | [1.9](#19-frontend-architecture) |

## Appendix C: Source map

| Path | Responsibility |
|---|---|
| `backend/app/__main__.py` | entrypoint; builds and runs the two Uvicorn servers |
| `backend/app/main.py` | `create_app()`: lifespan, routers, vendored API docs, middleware order |
| `backend/app/core/config.py` | `Settings` (environment), data directory, wizard database config |
| `backend/app/core/security.py` | Argon2, JWT, Fernet (`SecretBox`), API key generation and hashing |
| `backend/app/core/tls.py` | self-signed certificate generation |
| `backend/app/db/` | models, async engine (`session.py`), URL handling and SQLite containment (`urls.py`), `schema_sync.py` |
| `backend/app/api/v1_proxy.py` | `/v1` endpoints, API key authentication, quotas, ACLs, client-disconnect watcher |
| `backend/app/api/v1_media.py` | `/v1/audio/*`, `/v1/images/*` and the experimental `/v1/videos` jobs |
| `backend/app/api/ws.py`, `kiosk.py` | topology WebSockets, kiosk API and privacy filter |
| `backend/app/api/auth.py` | login, setup wizard, kiosk login, rate limiting |
| `backend/app/api/admin_*.py` | management API (servers, routes, keys, users, gateway settings) |
| `backend/app/api/observability.py` | `/metrics`, `/healthz`, `/readyz`, status summary |
| `backend/app/services/router_engine.py` | routing, fallback, race, groups, timeout switch, stream tracking, request logging |
| `backend/app/services/backend_load.py` | concurrency slots, the gateway queue, load ranking |
| `backend/app/services/proxy_stream.py`, `translators.py` | upstream transport and protocol translation, the thinking switch per provider |
| `backend/app/services/target_settings.py` | per-target Advanced Settings: validation, encryption and masking, applying them to one attempt |
| `backend/app/services/endpoints.py` | every routed endpoint and the capability it needs |
| `backend/app/services/multipart.py` | upload spooling, the upload cap, multipart parsing and re-encoding |
| `backend/app/services/media_adapters.py`, `media_transport.py` | media requests per provider type (OpenAI passthrough, Piper, Voicebox, whisper.cpp) and their transport |
| `backend/app/services/media_jobs.py` | video job ids, ownership, expiry and purging |
| `backend/app/services/health_worker.py`, `wol_service.py`, `model_sync.py` | probes, wake-ups, model discovery |
| `backend/app/services/event_bus.py`, `in_flight.py`, `hardware.py` | event fan-out, late-joiner state, host metrics |
| `backend/app/services/ports.py`, `alias.py` | inference-port wrapper, endpoint alias and admin-port guard |
| `backend/app/services/bootstrap.py` | service wiring, SPA serving |
| `backend/app/services/emulation/` | emulated providers: settings and validation (`config.py`), listener lifecycle (`manager.py`, `listeners.py`), acting identity (`access.py`), Ollama (`ollama_api.py`, `ollama_codec.py`), Wyoming (`wyoming_server.py`, `wyoming_codec.py`, `pcm.py`) |
| `backend/app/api/admin_emulations.py` | `GET` / `PUT /api/admin/emulations`, `GET /api/admin/emulations/{kind}/visible` (what a user or key would be offered) (admin only) |
| `backend/app/vendor/swagger-ui/` | vendored Swagger UI |
| `frontend/src/hooks/useRealtimeEvents.ts` | WebSocket lifecycle |
| `frontend/src/lib/events.ts` | pure real-time reducer, lane capping, arm geometry helpers |
| `frontend/src/components/TopologyGraph.tsx` | topology layout, camera, cards and arms |
| `frontend/src/pages/KioskTopology.tsx` | kiosk page, passcode screen, overlays |
| `frontend/src/components/FlowCanvas.tsx`, `lib/flow.ts` | visual routing builder |
| `frontend/src/components/AdvancedSettingsDrawer.tsx`, `lib/advanced.ts` | the Advanced Settings drawer of a target |
| `frontend/src/lib/media.ts` | capabilities and endpoint icons |
| `frontend/src/components/EmulationSection.tsx`, `lib/emulation.ts` | Settings → Emulate other providers: cards, problems, effective exposure |
| `deploy/` | Dockerfile, Compose, Kubernetes manifests, container health check |
