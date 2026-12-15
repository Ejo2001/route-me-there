# Project Specification: RMT ("Route Me There")

## 1. Overview & Execution Instructions
RMT ("Route Me There") is a high-performance, self-hosted, enterprise-grade OpenAI API-compatible LLM router and gateway. It inspects incoming `/v1/*` requests, identifies the requested `model`, wakes up sleeping local GPU servers via Wake-on-LAN (WoL) if needed, routes traffic to the designated inference backend (`llama.cpp`, `vLLM`, `Ollama`, `Strata`, or cloud providers like `OpenAI`, `Anthropic Claude`, and `Google Gemini`), supports concurrent multi-server racing (returning the fastest responder), and falls back to backup models on failure. It features a modern, animated, dark-first Web UI with a live real-time topology graph and native Prometheus and Zabbix observability.

### Autonomous Agent Execution Rules
- Build this project end-to-end following the architecture, database schema, security rules, and phased implementation plan defined in this document.
- Do not use placeholder stubs for core features; implement complete working code for the backend, frontend, tests, and deployment manifests.
- Run verification tests after completing each phase before moving to the next.

---

## 2. Tech Stack & Architectural Guardrails

### Backend
- **Language & Runtime:** Python 3.12+
- **Web Framework:** FastAPI + Uvicorn (fully asynchronous).
- **HTTP Client / Streaming:** `httpx.AsyncClient` with connection pooling and zero-buffering Server-Sent Events (SSE) streaming passthrough.
- **Provider Translation & LiteLLM Security Guardrails:**
  - For OpenAI-compatible backends (`llama.cpp`, `vLLM`, `Ollama`, `Strata`, `OpenAI`): Use native `httpx` async streaming proxy for maximum throughput and minimal latency.
  - For non-OpenAI cloud providers (`Anthropic Claude`, `Google Gemini`): Use the `litellm` Python SDK strictly as an isolated, stateless request/response translator (`litellm.acompletion`).
  - **CRITICAL SECURITY CONSTRAINT:** Do NOT use the LiteLLM Proxy Server (`litellm --config`) or its built-in admin UI. Explicitly set `litellm.telemetry = False`, disable all remote config fetching, disable dynamic callback loading, and never pass user input into `eval` or dynamic module imports.
- **Database & ORM:** SQLAlchemy 2.0 (Async) + Alembic for migrations.
  - **Standalone Default:** SQLite (`aiosqlite`) stored in `/data/rmt.db`.
  - **Enterprise / Kubernetes:** PostgreSQL (`asyncpg`) configured via the `DATABASE_URL` environment variable.
- **State & Pub/Sub (Multi-Replica Kubernetes Support):** In-memory `asyncio` event bus by default; optional Redis (`REDIS_URL`) pub/sub support so real-time WebSocket topology events synchronize across multiple stateless Kubernetes pods.

### Frontend (Web UI)
- **Framework:** React 18+ (TypeScript) + Vite
- **Styling:** Tailwind CSS + shadcn/ui components + Lucide React icons
- **Theme:** Dark mode by default (`class="dark"` on root), with a seamless toggle for Light mode persisted in `localStorage`.
- **Real-Time Topology Graph:** `@xyflow/react` (React Flow) with custom animated SVG edges representing live token streams, concurrent race paths, Wake-on-LAN pulses, and fallback routes.
- **Animations:** Framer Motion for smooth view transitions, status badge pulses, and live throughput counters.

---

## 3. Core Functional Modules

### 3.1 OpenAI-Compatible API Gateway
Expose the following endpoints under `/v1`:
- `POST /v1/chat/completions` (Supports both `stream: true` via SSE and `stream: false`)
- `POST /v1/completions`
- `POST /v1/embeddings`
- `GET /v1/models` (Returns an aggregated, deduplicated list of all configured and enabled models across all routes)

### 3.2 Model Routing Engine, Race Mode & Fallback State Machine
When a request arrives at `/v1/*`:
1. **Authenticate Client:** Validate `Authorization: Bearer <RMT_API_KEY>` against SHA-256 hashed API keys in the database and enforce per-key RPM rate limits.
2. **Resolve Model:** Inspect the `model` field in the JSON request body and match it against configured `ModelRoute` entries.
3. **Evaluate Routing Mode (`routing_mode` configured by Administrator per route):**

#### Mode A: `PRIMARY_FALLBACK` (Default Sequential Routing)
- Check the health status of the primary `BackendServer` assigned to the route.
- **If Primary is `ONLINE`:** Proxy the request immediately. If it fails with a connection error or HTTP 5xx before streaming starts, automatically fail over to `fallback_backend_id`.
- **If Primary is `OFFLINE` and `wol_enabled == true`:**
  - **Policy 1 (`WAKE_AND_HOLD`):** Dispatch the WoL trigger (UDP Magic Packet and/or HTTP Webhook). Emit a `WAKING` event to the WebSocket graph. Hold the client request open while polling the server's health endpoint every 2 seconds up to `wol_timeout_seconds` (default 60s). Route once online; if timeout expires, route to `fallback_backend_id`.
  - **Policy 2 (`WAKE_AND_FALLBACK`):** Dispatch the WoL trigger asynchronously in the background so the server wakes for subsequent requests, and immediately route the current request to `fallback_backend_id` for zero waiting latency.
- **If Primary is `OFFLINE` and `wol_enabled == false` (or Policy is `FALLBACK_ONLY`):** Immediately route to `fallback_backend_id`.

#### Mode B: `RACE_FASTEST` (Concurrent Multi-Server Race Routing)
When an administrator enables `RACE_FASTEST` on a `ModelRoute` and selects 2 or more target backends in `race_targets`:
1. **Filter & Wake Candidates:** Identify all currently `ONLINE` backends in the route's `race_targets` pool. (If any target in the pool is `OFFLINE` with `wol_enabled == true`, asynchronously fire a background WoL trigger so it wakes for future requests, without blocking the race). If zero race targets are online, fall back to the route's `fallback_backend_id` or execute the configured WoL hold policy.
2. **Concurrent Dispatch:** Spawn concurrent `asyncio.Task` requests using `httpx.AsyncClient` to all online candidate servers simultaneously, rewriting the upstream `model` field to each candidate's mapped `upstream_model_name`. Emit a `RACE_STARTED` event over WebSocket so the UI illuminates all competing paths.
3. **Winner Determination:**
   - **For Streaming Requests (`stream: true`):** The winner is the **first backend to return HTTP 200 OK AND yield the first valid non-empty SSE chunk** (lowest Time-To-First-Token / TTFT).
   - **For Non-Streaming Requests (`stream: false`):** The winner is the **first backend to return a complete, valid HTTP 200 OK JSON response**.
4. **Immediate Cancellation of Losers (GPU Compute Preservation):**
   - The instant a winner is locked in, immediately cancel all losing `asyncio.Task` futures (`task.cancel()`) and explicitly close their `httpx` response streams (`await response.aclose()`). Closing the HTTP connection aborts in-flight generation on `llama.cpp`, `vLLM`, `Ollama`, and `Strata`, freeing VRAM/compute immediately.
   - Emit `RACE_WINNER` and `RACE_CANCELLED` events to the WebSocket bus and increment Prometheus metrics (`rmt_race_wins_total` and `rmt_race_cancelled_total`).
5. **Stream Passthrough:** Stream the winning backend's response cleanly to the client and attach response headers `X-RMT-Routing-Mode: race`, `X-RMT-Routed-Backend: <winner_name>`, and `X-RMT-Race-TTFT-Ms: <ms>`.

### 3.3 Wake-on-LAN (WoL) Engine
Support dual-mode wakeup methods per backend server so RMT works on both home LANs and isolated Kubernetes clusters:
1. **Layer 2 UDP Magic Packet:** Sends standard UDP broadcast packet (default port 9) using configured MAC address and broadcast IP (`255.255.255.255` or subnet broadcast).
2. **Webhook / Agent Relay (Kubernetes-Friendly):** Sends an authenticated HTTP POST request (`{"mac": "...", "backend_name": "..."}`) to an external LAN relay webhook, smart plug API, or IPMI/BMC endpoint when containers cannot broadcast Layer 2 packets across subnets.

### 3.4 Background Health & Auto-Discovery Worker
- Periodically poll registered backends (`GET /health`, `GET /v1/models`, or `GET /api/tags` for Ollama) at a configurable interval (default 15 seconds).
- Record `ONLINE`, `OFFLINE`, `WAKING`, or `DEGRADED` state and ping latency (`last_latency_ms`).
- Provide an admin endpoint `POST /api/admin/backends/{id}/discover` that queries the backend's model list and allows one-click route creation in the UI.
- Broadcast all state transitions via `/api/ws/events`.

---

## 4. Security & TLS Requirements

1. **Admin UI Authentication:**
   - Bootstrap initial admin credentials via environment variables (`RMT_ADMIN_USER`, `RMT_ADMIN_PASSWORD`) or a first-run setup screen if no users exist in the DB.
   - Hash admin passwords using Argon2 (`argon2-cffi`).
   - Issue `HttpOnly`, `Secure`, `SameSite=Strict` JWT session cookies.
   - Enforce login rate limiting (maximum 5 failed attempts per minute per IP) to prevent brute-force tampering.
2. **Client Proxy API Keys:**
   - Admins can create, label, revoke, and set RPM rate limits on client API keys (`rmt-sk-...`).
   - Store only the SHA-256 hash and a 8-character display prefix in the database; show the raw key only once upon creation.
3. **At-Rest Encryption for Upstream Credentials:**
   - Encrypt upstream cloud provider keys (OpenAI, Anthropic, Gemini) and webhook tokens in the database using Fernet symmetric encryption (`cryptography.fernet`) derived from `RMT_SECRET_KEY` (auto-generated and persisted to `/data/.secret_key` if not provided via env).
4. **Self-Signed TLS Certificate Auto-Generation:**
   - On startup, if `TLS_ENABLED=true` (default) and no certificate exists in `/data/certs/`, automatically generate a 4096-bit RSA self-signed X.509 certificate (`cert.pem`, `key.pem`) using Python's `cryptography.x509` with Subject Alternative Names (SAN) for `localhost`, `127.0.0.1`, and the detected hostname/IP.
   - Support `TLS_ENABLED=false` for Kubernetes deployments where TLS is terminated at an Ingress controller.

---

## 5. Observability (Prometheus, Zabbix & Real-Time UI)

### Prometheus Endpoint (`GET /metrics`)
Expose standard Prometheus metrics:
- `rmt_requests_total{model, backend, routing_mode, status_code, fallback_used}` (Counter)
- `rmt_active_connections{model, backend}` (Gauge)
- `rmt_request_duration_seconds{model, backend}` (Histogram)
- `rmt_time_to_first_token_seconds{model, backend}` (Histogram)
- `rmt_race_wins_total{model, backend}` (Counter)
- `rmt_race_cancelled_total{model, backend}` (Counter)
- `rmt_tokens_processed_total{model, backend, direction="prompt|completion"}` (Counter)
- `rmt_backend_up{backend, provider_type}` (Gauge: `1` = online, `0` = offline, `2` = waking)
- `rmt_wol_triggers_total{backend, result="success|timeout"}` (Counter)

### Zabbix & Kubernetes Health Endpoints
- `GET /healthz`: Liveness probe (`200 OK` with `{"status": "alive"}`).
- `GET /readyz`: Readiness probe (`200 OK` if database query succeeds, `503` otherwise).
- `GET /api/v1/status/summary`: Structured JSON payload tailored for Zabbix HTTP Agent polling (contains `backends_online`, `backends_offline`, `backends_waking`, `active_streams`, `requests_last_5m`, `db_latency_ms`, and an array of per-backend status objects).

---

## 6. Database Schema (SQLAlchemy 2.0 Async Models)

1. **`User`**
   - `id` (PK), `username` (unique), `password_hash`, `created_at`, `last_login_at`
2. **`ApiKey`**
   - `id` (PK), `name`, `key_prefix`, `key_hash` (unique, indexed), `rate_limit_rpm` (nullable), `is_active` (bool), `created_at`, `last_used_at`
3. **`BackendServer`**
   - `id` (PK), `name` (unique), `provider_type` (`llamacpp`, `vllm`, `ollama`, `strata`, `openai_compat`, `openai`, `anthropic`, `gemini`)
   - `base_url`, `encrypted_api_key` (nullable), `health_check_path` (default `/v1/models`)
   - `status` (`ONLINE`, `OFFLINE`, `WAKING`, `DEGRADED`), `last_latency_ms` (float, nullable), `last_checked_at`
   - `wol_enabled` (bool), `mac_address` (nullable), `broadcast_ip` (default `255.255.255.255`), `wol_port` (default `9`), `wol_webhook_url` (nullable), `wol_timeout_seconds` (default `60`)
4. **`ModelRoute`**
   - `id` (PK), `public_model_name` (indexed, e.g., `llama-3-70b`; unique per request-type scope: a name may have one rule per set of request types, `applies_to`, migration 0021)
   - `routing_mode` (`PRIMARY_FALLBACK` or `RACE_FASTEST`, default `PRIMARY_FALLBACK`)
   - `primary_backend_id` (FK -> `BackendServer.id`, nullable when in race mode)
   - `primary_upstream_model` (string, actual model identifier on the primary server)
   - `fallback_backend_id` (FK -> `BackendServer.id`, nullable)
   - `fallback_upstream_model` (string, nullable)
   - `wol_strategy` (`WAKE_AND_HOLD`, `WAKE_AND_FALLBACK`, `FALLBACK_ONLY`, default `WAKE_AND_HOLD`)
   - `is_enabled` (bool, default `True`)
5. **`ModelRouteRaceTarget`** (Join table for `RACE_FASTEST` candidate servers)
   - `id` (PK), `route_id` (FK -> `ModelRoute.id` ON DELETE CASCADE), `backend_id` (FK -> `BackendServer.id` ON DELETE CASCADE), `upstream_model_name` (string), `priority_weight` (int, default `1`)
6. **`RequestLog`**
   - `id` (PK), `timestamp` (indexed), `public_model_name`, `routing_mode`, `routed_backend_id`, `fallback_used` (bool), `race_candidates_count` (int), `wol_triggered` (bool), `status_code` (int), `ttft_ms` (float), `total_duration_ms` (float), `prompt_tokens` (int), `completion_tokens` (int)

---

## 7. Web UI & Real-Time Topology Graph Specification

### Aesthetic & Theme
- Sleek, high-craft developer UI with a dark default palette (`#09090b` background, `#18181b` cards, subtle `#27272a` borders, emerald/cyan/amber status accents) and a crisp high-contrast Light mode toggle in the header.
- Use Framer Motion for smooth card transitions, modal drawers, and status pulse rings.

### Core Pages
1. **Login Screen (`/login`)**
   - Clean centered card with RMT branding, username/password fields, subtle animated background gradient, and error shake animation on invalid credentials.
2. **Live Topology & Metrics Dashboard (`/`)**
   - **Top KPI Row:** Active Connections, Requests/Min, Avg TTFT (ms), Online Backends count, and Race Wins / Fallback counters.
   - **Interactive React Flow Graph (`@xyflow/react`):**
     - **Left Nodes:** Active API Key / Client Ingress node.
     - **Center Node:** RMT Router Engine node (shows live RPS badge and active routing mode).
     - **Right Nodes:** All configured `BackendServer` nodes displaying provider icon (`llama.cpp`, `vLLM`, `Ollama`, `Strata`, `Claude`, `Gemini`, `OpenAI`), live ping latency, MAC address badge (if WoL enabled), and animated status indicator (`ONLINE` green, `WAKING` pulsing amber radar, `OFFLINE` slate/red).
     - **Real-Time Edge Animations (driven by `/api/ws/events`):**
       - Standard request: Glowing cyan animated particle stream along the active edge.
       - **Race Mode (`RACE_FASTEST`):** All candidate backend edges pulse simultaneously in violet when a race starts; once the fastest backend responds, its edge turns bright emerald green while losing edges flash brief cancellation markers and fade out.
       - **Fallback Active:** Dashed orange animated edge illuminates toward the Backup LLM node.
       - **Wake-on-LAN Triggered:** Expanding amber pulse rings travel from RMT Core to the sleeping server node.
3. **Backend Servers & Wake-on-LAN (`/backends`)**
   - Add/Edit/Delete backend servers with provider presets (`llama.cpp`, `vLLM`, `Ollama`, `Strata`, `OpenAI`, `Anthropic`, `Gemini`).
   - Built-in buttons on each server card: **"Test Connection"**, **"Wake Now (WoL)"**, and **"Discover Models"**.
4. **Model Routes & Race Configuration (`/routes`)**
   - Create and edit routing rules for each `public_model_name`.
   - **Mode Toggle Switch:** Switch cleanly between **Primary + Fallback Mode** and **Multi-Server Race Mode ("Fastest Wins")**.
   - When **Primary + Fallback** is selected: Choose Primary Server, Primary Upstream Model, WoL Policy (`Wake & Hold`, `Wake & Immediate Fallback`, `Fallback Only`), and Backup Server/Model.
   - When **Multi-Server Race Mode** is selected: Multi-select checklist of 2+ Backend Servers with their respective upstream model names, plus an optional Backup Server if all race candidates fail.
5. **API Keys & Monitoring (`/security`)**
   - Generate and revoke client API keys (`rmt-sk-...`) with one-click copy.
   - Display copyable Prometheus scrape configuration and Zabbix HTTP Agent URL (`/api/v1/status/summary`).
   - Filterable live table of recent `RequestLog` entries showing model, winning backend, routing mode (`Primary`, `Fallback`, `Race Winner`), TTFT, and total latency.

---

## 8. Repository Layout

    rmt/
    ├── backend/
    │   ├── app/
    │   │   ├── api/
    │   │   │   ├── v1_proxy.py        # /v1/chat/completions, /v1/completions, /v1/embeddings, /v1/models
    │   │   │   ├── admin_backends.py  # CRUD + Test + Manual WoL + Model Discovery
    │   │   │   ├── admin_routes.py    # CRUD for ModelRoute & Race Targets
    │   │   │   ├── admin_keys.py      # Client API Key management & Logs
    │   │   │   ├── auth.py            # Admin login, logout, JWT cookie validation
    │   │   │   ├── observability.py   # /metrics (Prometheus), /healthz, /readyz, /api/v1/status/summary (Zabbix)
    │   │   │   └── ws.py              # /api/ws/events real-time topology WebSocket
    │   │   ├── core/
    │   │   │   ├── config.py          # Pydantic Settings (env vars for DB, Redis, TLS, Admin)
    │   │   │   ├── security.py        # Argon2 hashing, JWT tokens, Fernet encryption, SHA-256 key hashing
    │   │   │   └── tls.py             # Auto self-signed X.509 cert generator on startup
    │   │   ├── db/
    │   │   │   ├── session.py         # Async SQLAlchemy engine (SQLite aiosqlite / Postgres asyncpg)
    │   │   │   └── models.py          # User, ApiKey, BackendServer, ModelRoute, ModelRouteRaceTarget, RequestLog
    │   │   ├── services/
    │   │   │   ├── router_engine.py   # Primary/Fallback state machine & Concurrent Race engine
    │   │   │   ├── proxy_stream.py    # httpx SSE passthrough & LiteLLM isolated cloud translator
    │   │   │   ├── wol_service.py     # Layer 2 UDP Magic Packet sender & K8s Webhook relay
    │   │   │   ├── health_worker.py   # Background async polling loop
    │   │   │   └── event_bus.py       # In-memory / Redis pub-sub broadcaster for WebSocket UI
    │   │   └── main.py                # FastAPI app initialization, CORS, static UI mount, lifespan
    │   ├── tests/
    │   │   ├── conftest.py
    │   │   ├── test_auth_and_keys.py
    │   │   ├── test_routing_and_fallback.py
    │   │   ├── test_race_mode.py      # Verifies fastest server wins and slower streams are cancelled
    │   │   └── test_wol_and_metrics.py
    │   └── pyproject.toml
    ├── frontend/
    │   ├── src/
    │   │   ├── components/
    │   │   │   ├── Navbar.tsx
    │   │   │   ├── ThemeToggle.tsx
    │   │   │   ├── TopologyGraph.tsx  # React Flow real-time animated canvas
    │   │   │   ├── BackendModal.tsx
    │   │   │   └── RouteModal.tsx     # Includes toggle for Primary/Fallback vs Race Mode
    │   │   ├── pages/
    │   │   │   ├── Login.tsx
    │   │   │   ├── Dashboard.tsx
    │   │   │   ├── Backends.tsx
    │   │   │   ├── RoutesPage.tsx
    │   │   │   └── SecurityAndLogs.tsx
    │   │   ├── hooks/
    │   │   │   └── useRealtimeEvents.ts
    │   │   ├── lib/
    │   │   │   └── api.ts
    │   │   ├── App.tsx
    │   │   └── main.tsx
    │   ├── index.html
    │   ├── tailwind.config.js
    │   ├── package.json
    │   └── vite.config.ts
    ├── deploy/
    │   ├── Dockerfile                 # Multi-stage build (Node builds frontend -> Python serves API + static UI)
    │   ├── docker-compose.yml         # Standalone setup with auto-TLS and persistent volume
    │   └── k8s/                       # Kubernetes Deployment, Service, Ingress, ConfigMap, Secret manifests
    └── SPEC.md

---

## 9. Phased Execution Plan

Execute these phases in order, writing and running automated tests at each stage:

### Phase 1: Backend Foundation, Database & Security
1. Initialize `backend/` with `pyproject.toml` (`fastapi`, `uvicorn[standard]`, `sqlalchemy[asyncio]`, `aiosqlite`, `asyncpg`, `httpx`, `litellm`, `argon2-cffi`, `pyjwt`, `cryptography`, `prometheus-client`, `pydantic-settings`, `pytest`, `pytest-asyncio`).
2. Implement `app/core/config.py`, `app/core/security.py`, and `app/core/tls.py` (auto-generating `/data/certs/cert.pem` and `key.pem` when `TLS_ENABLED=true`).
3. Implement all SQLAlchemy 2.0 async models in `app/db/models.py` and automatic schema initialization on startup.
4. Implement admin authentication (`/api/auth/login`, `/api/auth/logout`, `/api/auth/me`) and CRUD endpoints for Backends, Model Routes (including `race_targets`), and Client API Keys.
5. Run `pytest` to verify auth, encryption, and CRUD operations.

### Phase 2: Routing Engine, Concurrent Race Mode, WoL & Streaming Proxy
1. Implement `app/services/wol_service.py` supporting both raw UDP port 9 Magic Packets and HTTP POST webhook triggers.
2. Implement `app/services/proxy_stream.py` with native `httpx` streaming for OpenAI-compatible servers and stateless `litellm.acompletion` translation (with `litellm.telemetry = False`) for Anthropic and Gemini.
3. Implement `app/services/router_engine.py`:
   - Build the `PRIMARY_FALLBACK` state machine with `WAKE_AND_HOLD`, `WAKE_AND_FALLBACK`, and `FALLBACK_ONLY` policies.
   - Build the `RACE_FASTEST` engine that dispatches concurrent tasks to all online `race_targets`, locks onto the first server to yield HTTP 200 + first chunk/payload, and immediately cancels and closes the losing HTTP streams.
4. Expose `/v1/chat/completions`, `/v1/completions`, `/v1/embeddings`, and `/v1/models`.
5. Write and run `tests/test_routing_and_fallback.py` and `tests/test_race_mode.py` using mocked slow/fast async upstream servers to prove that the fastest server wins and slower tasks are cancelled.

### Phase 3: Health Worker, WebSocket Event Bus & Observability
1. Implement `app/services/event_bus.py` (in-memory pub/sub with optional Redis backend) and `/api/ws/events`.
2. Implement `app/services/health_worker.py` to periodically check backend health and broadcast state updates.
3. Implement `/metrics` (Prometheus), `/healthz`, `/readyz`, and `/api/v1/status/summary` (Zabbix JSON).
4. Verify all metrics and health endpoints via `tests/test_wol_and_metrics.py`.

### Phase 4: Frontend Web UI & Real-Time React Flow Graph
1. Scaffold `frontend/` with Vite, React, TypeScript, Tailwind CSS, Lucide icons, Framer Motion, and `@xyflow/react`.
2. Implement dark-default theme with Light mode toggle, JWT auth state, and the `/login` page.
3. Build the **Live Topology Dashboard** using React Flow showing Client -> RMT Router -> Backend Server nodes with live WebSocket animations for streaming requests, multi-server race competitions, WoL pulses, and fallbacks.
4. Build the **Backends**, **Model Routes** (with Primary/Fallback vs. Race Mode configuration), and **API Keys & Monitoring** pages.
5. Run `npm run build` to verify zero TypeScript or bundler errors, and configure FastAPI (`app/main.py`) to serve the built `frontend/dist` static files with SPA fallback.

### Phase 5: Containerization & Kubernetes Manifests
1. Create `deploy/Dockerfile` (multi-stage build compiling the React frontend and packaging the FastAPI backend with Uvicorn SSL support).
2. Create `deploy/docker-compose.yml` for standalone deployment and `deploy/k8s/` manifests ( supporting external PostgreSQL via `DATABASE_URL` and Redis via `REDIS_URL`).
3. Run the complete backend test suite and frontend production build to confirm everything is ready for production.
