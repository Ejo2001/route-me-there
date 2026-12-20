# 🛠️ Development Guide

Everything you need to build, run and test Route Me There from a source checkout: a Python backend managed with
**uv** and a React frontend managed with **npm**. If you only want to *run* RMT, the
[Docker quickstart in the README](../README.md#-quickstart) is quicker.

> **Related:** [Architecture deep-dive](ARCHITECTURE.md) · [Contributing](../CONTRIBUTING.md) ·
> [`AGENT.md`](../AGENT.md) (detailed code map and repository conventions)

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Repository layout](#2-repository-layout)
3. [Backend setup with uv](#3-backend-setup-with-uv)
4. [Frontend setup with npm](#4-frontend-setup-with-npm)
5. [Running RMT locally](#5-running-rmt-locally)
6. [Running the test suites](#6-running-the-test-suites)
7. [Everyday workflows](#7-everyday-workflows)
8. [Coding conventions](#8-coding-conventions)
9. [Versioning and releases](#9-versioning-and-releases)
10. [Continuous integration](#10-continuous-integration)
11. [Troubleshooting](#11-troubleshooting)

---

## 1. Prerequisites

| Tool | Version | Why |
|---|---|---|
| **Git** | any recent | clone and branch |
| **[uv](https://docs.astral.sh/uv/)** | 0.13.8 recommended (what the Docker image and CI use) | installs Python 3.12 and every backend dependency from `backend/uv.lock` |
| **Node.js** | **22 LTS** recommended (what the image and CI use); 20 and 24 also work | builds and tests the frontend; Vitest 4 requires Node 20, 22 or ≥ 24 |
| **npm** | the one bundled with Node (npm 10 with Node 22) | installs exactly `frontend/package-lock.json` |
| Docker + Compose v2 | optional | building and running the production image |

You do **not** need a system Python: uv downloads the interpreter named in `backend/.python-version` (3.12).

### Why uv?

The backend is managed with [uv](https://docs.astral.sh/uv/), Astral's Rust-based Python package and project manager.
For RMT it brings three things:

- **Speed.** Dependency resolution and installation run in parallel from a global cache, so `uv sync` on a warm
  cache takes about a second and a cold one takes seconds rather than minutes. That keeps the CI fast and makes
  "throw the virtualenv away and start again" a cheap fix.
- **A real lockfile.** `backend/uv.lock` records the exact version **and the hashes** of all 52 packages in the
  dependency tree. Every machine (yours, CI, the Docker build) installs the same bytes, and a tampered download fails
  the hash check. This is the backbone of RMT's supply-chain policy ([Architecture §4.11](ARCHITECTURE.md#411-supply-chain)).
- **One tool.** uv replaces `pyenv`, `venv`, `pip` and `pip-tools`: it fetches Python 3.12, creates `backend/.venv`,
  installs the locked dependencies and runs commands inside the environment (`uv run …`).

| Command | Meaning |
|---|---|
| `uv sync` | make `.venv` match `uv.lock` (runtime + `dev` group); re-locks if `pyproject.toml` changed |
| `uv sync --locked` | the same, but **fail** instead of re-locking when `uv.lock` is out of date (what CI does) |
| `uv sync --frozen` | install `uv.lock` as it is without checking it against `pyproject.toml` (what the Docker build does) |
| `uv run <cmd>` | run a command inside `.venv`, syncing it first |
| `uv lock` | re-resolve and rewrite `uv.lock` after editing `pyproject.toml` |
| `uv lock --check` | exit non-zero if `uv.lock` does not match `pyproject.toml` |

### Installing the tools

```bash
# uv: the official installer, pinned to the version CI uses (see https://docs.astral.sh/uv/ for alternatives)
curl -LsSf https://astral.sh/uv/0.13.8/install.sh | sh
uv --version            # uv 0.13.8

# Node.js 22 LTS, for example with nvm
nvm install 22
node --version          # v22.x
```

On macOS `brew install uv node@22` works too. On Windows, use WSL2: RMT targets Linux hosts (Wake-on-LAN MAC
detection, for example, reads `/proc/net/arp`).

---

## 2. Repository layout

```text
route-me-there/
├── backend/                    Python 3.12 · FastAPI · SQLAlchemy 2.0 async · httpx
│   ├── app/
│   │   ├── __main__.py         `python -m app`: the two Uvicorn listeners
│   │   ├── main.py             create_app(): lifespan, routers, middleware, vendored API docs
│   │   ├── api/                HTTP + WebSocket endpoints (v1_proxy, admin_*, auth, kiosk, ws, observability)
│   │   ├── services/           routing engine, gateway queue, transport, translators, health, WoL, event bus
│   │   ├── db/                 ORM models, async engine, schema_sync, database URL handling
│   │   ├── core/               settings, security primitives, TLS
│   │   └── vendor/swagger-ui/  vendored Swagger UI (offline /api/docs)
│   ├── alembic/                migrations 0001–0013
│   ├── tests/                  pytest suite (conftest.py fixtures, fakes.py fake upstreams)
│   ├── pyproject.toml          exact (==) dependency pins
│   ├── uv.lock                 full locked tree with hashes
│   └── .python-version         3.12
├── frontend/                   React 18 · TypeScript · Vite 6 · Tailwind 3 · React Flow 12
│   ├── src/
│   │   ├── pages/              Dashboard, Backends, RoutesPage, SecurityAndLogs, Users, Settings, Setup, KioskTopology
│   │   ├── components/         TopologyGraph, FlowCanvas, modals, shadcn-style ui/ primitives
│   │   ├── lib/                api.ts, events.ts (pure realtime reducer), flow.ts (builder model), …
│   │   ├── hooks/              useRealtimeEvents, useTopologyData, …
│   │   └── test/               Vitest + Testing Library suites
│   ├── package.json            exact dependency versions
│   ├── package-lock.json       full locked tree with integrity hashes
│   └── .npmrc                  save-exact=true
├── deploy/                     Dockerfile, docker-compose.yml, k8s/ (Kustomize: base, standard, ha), healthcheck.py, DOCKERHUB.md
├── docs/                       ARCHITECTURE.md, DEVELOPMENT.md, images/
├── .github/                    workflows/, scripts/check_pins.py, issue and pull request templates
├── scripts/                    bump_version.py (one version everywhere), changelog_section.py, release_tags.py (releases)
├── .env.example                every environment variable, for source checkouts
├── AGENT.md                    code map and repository rules
├── CHANGELOG.md                what changed in each release (Keep a Changelog)
├── RELEASING.md                how a version is tagged and published to Docker Hub
└── SPEC.md                     the original product specification
```

---

## 3. Backend setup with uv

```bash
cd backend
uv sync                      # Python 3.12 + the locked runtime and dev dependencies into backend/.venv
cp ../.env.example .env      # local settings; most importantly RMT_DATA_DIR=./.data
```

- `uv sync` reads `backend/.python-version`, downloads CPython 3.12 if needed, creates `backend/.venv` and installs
  exactly what `uv.lock` lists, including the `dev` group (pytest, pytest-asyncio, asgi-lifespan, PyYAML, and the
  protocol clients `ollama` and `wyoming`, pinned at the versions Home Assistant pins, for the emulation tests only;
  they never reach the image, which installs with `--no-dev`).
- **Copy the `.env`.** Settings are read from the environment and from `.env` in the working directory. Without it
  the data directory defaults to `/data`, which a normal user cannot create. The example file sets
  `RMT_DATA_DIR=./.data` (that is `backend/.data`, ignored by Git) and leaves everything else at its default.
- Environment variables always win over `.env`, so one-off overrides such as `TLS_ENABLED=false uv run …` need no
  edit.
- Editors: point your IDE at `backend/.venv/bin/python` (VS Code: *Python: Select Interpreter*).

---

## 4. Frontend setup with npm

```bash
cd frontend
npm ci                       # installs exactly package-lock.json and verifies every integrity hash
```

- Use **`npm ci`**, not `npm install`, for a normal checkout: it never rewrites `package-lock.json` and fails if
  `package.json` and the lockfile disagree.
- `frontend/.npmrc` sets `save-exact=true`, so `npm install <pkg>` writes an exact version instead of a `^` range.
- `@testing-library/dom` is listed explicitly on purpose: npm 10 can crash (`reading 'edgesOut'`) resolving Vitest 4's
  optional peers. If you ever need to regenerate the lockfile and hit that, use
  `npm install --legacy-peer-deps`, then confirm that a plain `npm ci` still succeeds.

---

## 5. Running RMT locally

### 5.1 Production-like: one process, both listeners

The backend serves the built UI from `frontend/dist`, so build it once:

```bash
cd frontend && npm run build && cd ..
cd backend && uv run python -m app
```

| URL | What |
|---|---|
| `https://localhost:8443` | admin UI and management API (self-signed certificate: accept the browser warning) |
| `http://localhost:8000/v1` | the inference API: only `/v1/*`, `/api/<slug>/v1/*` and `/healthz` |
| `https://localhost:8443/api/docs` | Swagger UI (vendored, works offline) |

The first visit opens the **setup wizard** (setup code, database, admin account, gateway name); the code is printed in
the terminal at start-up while no admin account exists. To skip the wizard, set `RMT_ADMIN_USER` and
`RMT_ADMIN_PASSWORD` in `backend/.env`.

### 5.2 Hot reload for UI work (recommended)

Two terminals. The backend runs over plain HTTP so the Vite dev server can proxy to it:

```bash
# terminal 1: backend on http://localhost:8080 (admin) + http://localhost:8000 (inference)
cd backend
TLS_ENABLED=false uv run python -m app

# terminal 2: Vite on http://localhost:5173 with hot module replacement
cd frontend
npm run dev
```

Open **http://localhost:5173**. Vite proxies `/api` (WebSockets included), `/v1`, `/metrics`, `/healthz` and
`/readyz` to `RMT_DEV_BACKEND` (default `http://127.0.0.1:8080`). To use a backend elsewhere:
`RMT_DEV_BACKEND=http://192.168.1.20:8080 npm run dev` (it is read from the shell, not from `.env`).

### 5.3 Backend auto-reload with Uvicorn

`python -m app` runs two Uvicorn servers in one event loop and has no reload option. While you work on backend code,
run the app with the Uvicorn CLI instead, as a **single listener**:

```bash
cd backend
API_PORT=0 TLS_ENABLED=false uv run uvicorn app.main:app --reload --port 8080 --no-proxy-headers
```

- `API_PORT=0` tells RMT there is no dedicated inference listener, so `/v1` is served on port 8080 together with the
  UI and the API (in the two-listener setup it is refused there by default).
- `--no-proxy-headers` mirrors production: RMT resolves `X-Forwarded-For` itself, only for trusted proxies.
- `--reload` restarts the process when a file under `backend/` changes; the Vite dev server from 5.2 works with it
  unchanged.

### 5.4 Pointing RMT at a model server

Any OpenAI-compatible server works. Add it under **Backends → Add backend** and use **Test Connection**:

| Server | Typical base URL | Note |
|---|---|---|
| Ollama | `http://localhost:11434` | the *Ollama* provider preset |
| llama.cpp `llama-server` | `http://localhost:8081` | start it with `--port 8081`: its default 8080 collides with RMT's plain-HTTP admin port |
| vLLM | `http://localhost:8001` | `vllm serve … --port 8001` (8000 is RMT's inference port) |
| LM Studio, LocalAI, … | their OpenAI-compatible URL | the *Custom (OpenAI-compatible)* preset |

Then call it through RMT:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "llama3:8b", "messages": [{"role": "user", "content": "Hello"}], "stream": true}'
```

(with `uvicorn --reload` from 5.3 use port `8080` instead).

### 5.5 Handy environment variables for development

| Variable | Example | Effect |
|---|---|---|
| `RMT_DATA_DIR` | `./.data` | where SQLite, the secret and certificates live |
| `TLS_ENABLED` | `false` | plain HTTP on 8080 instead of HTTPS on 8443 |
| `PORT` / `API_PORT` | `18080` / `18000` | move the listeners when the defaults are taken; `API_PORT=0` = single listener |
| `LOG_LEVEL` | `debug` | verbose logs (routing decisions, queue positions, probes) |
| `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD` | `admin` / `…` | pre-create the admin and skip the wizard |
| `HEALTH_CHECK_INTERVAL_SECONDS` | `5` | faster status changes while testing failover |
| `RMT_DEV_BACKEND` | `http://127.0.0.1:8080` | where `npm run dev` proxies to |

The complete list with defaults is [`.env.example`](../.env.example).

### 5.6 Starting from scratch

Everything RMT stores locally is in the data directory. Stop RMT and delete it to get the setup wizard back:

```bash
rm -rf backend/.data
```

---

## 6. Running the test suites

Both suites are self-contained: no network, no model servers, no database server and no Docker.

### 6.1 Backend: pytest

```bash
cd backend
uv run pytest                 # the whole suite (about 265 tests, a little over a minute)
uv run pytest -q              # quieter output
uv run pytest -x --lf         # stop at the first failure; re-run what failed last time
uv run pytest tests/test_gateway_queue.py                          # one file
uv run pytest tests/test_gateway_queue.py -k "first_come or cancelled" -vv  # tests by name
```

How the suite works:

- `asyncio_mode = "auto"` (in `pyproject.toml`): `async def` tests need no decorator.
- **Fixtures** (`tests/conftest.py`): `app`, `client`, `admin_client`, `auth_header`, `make_backend`, `make_route`,
  `make_api_key`, `set_online`, `fake_transport`, `events`, `wol_calls`, `fake_hardware`, `settings`. Each test gets
  its own SQLite database in a temporary directory.
- **Fake upstreams** (`tests/fakes.py`): `FakeBackend(kind="openai" | "anthropic" | "gemini" | "ollama_legacy")`
  speaks the real wire formats with configurable status codes and delays (`ttfb`, `first_chunk_delay`), plugged into
  `httpx` through `fake_transport`. No socket is opened to a model server.
- **Gateway defaults.** The `app` fixture switches *Allow /v1 on the admin port* and *Require API keys* **on**,
  because most tests call `/v1` through the admin app with keys. Mark a test `@pytest.mark.gateway_defaults` to run it
  with the out-of-the-box settings.
- **Setup wizard.** `/api/auth/setup` and `/api/auth/setup/test-db` need the setup code: pass
  `headers=wizard_headers(app)` (`tests/conftest.py`) to a client that calls them.
- **Logins.** Five wrong logins from one client address within a minute answer `429`; give each test client its own
  address (`httpx.ASGITransport(client=(ip, port))`) when a test needs more.
- `tests/test_ws_handshake.py` starts real Uvicorn listeners (HTTP and self-signed HTTPS) on local ports to test the
  WebSocket handshake, which `TestClient` skips.

| Area | Test files |
|---|---|
| Routing, fallback, timeouts, races | `test_routing_and_fallback.py`, `test_route_reliability.py`, `test_race_mode.py`, `test_race_timeout_kiosk.py`, `test_auto_routing.py` |
| Gateway queue and load balancing | `test_gateway_queue.py`, `test_load_balance_busy.py`, `test_balancer_and_anonymous.py` |
| Transport and translation | `test_translators.py`, `test_stream_usage.py`, `test_emulation_ips_workspaces.py` |
| Auth, keys, users, ACLs | `test_auth_and_keys.py`, `test_users_and_acl.py`, `test_gateway_and_setup.py` |
| Security and offline guarantees | `test_security_hardening.py`, `test_offline_assets.py`, `test_dual_port.py` |
| Real-time topology | `test_in_flight_snapshot.py`, `test_ws_handshake.py`, `test_hardware_telemetry.py` |
| Wake-on-LAN, metrics | `test_wol_and_metrics.py` |
| Emulated providers (Ollama API, Wyoming) | `test_emulation_framework.py` (settings, live listeners, ports, replicas, acting identity), `test_emulation_ollama.py`, `test_emulation_ollama_client.py` (the official client, Home Assistant's calls), `test_emulation_wyoming.py`, `test_emulation_pcm.py` (PCM, WAV, framing), `test_emulation_guards.py`, `test_engine_emulation_hooks.py` |
| Deployment artefacts | `test_deploy_manifests.py` (Dockerfile digests, Compose, Kubernetes consistency), `test_static_ui.py` |
| Versioning and releases | `test_version.py` (`/api/version`, `--version`, API docs), `test_versioning_scripts.py` (bump, changelog and release-tag scripts), `test_banner.py`, `test_pin_check.py` (pin-check exceptions and `*_IMAGE` rule) |

### 6.2 Frontend: Vitest

```bash
cd frontend
npm test                                  # vitest run: the whole suite (about 540 tests, about a minute)
npm run test:watch                        # watch mode while you code
npx vitest run src/test/events.test.ts    # one file
npx vitest run -t "realtimeReducer"       # tests by name
npm run typecheck                         # tsc --noEmit (strict TypeScript)
npm run build                             # type-check + production bundle in frontend/dist
```

- Tests run in **jsdom** with Testing Library (`src/test/setup.ts`).
- Logic that can be pure lives in pure modules (`lib/events.ts`, `lib/flow.ts`, `lib/api.ts` helpers) and is
  unit-tested directly: that is where most behaviour is pinned down.
- React Flow does not lay nodes out in jsdom (unmeasured nodes are `visibility: hidden`), so query nodes with
  `getByLabelText` / `getByTestId` rather than by accessible name, and test palettes, toolbars and readouts rather
  than node internals.
- jsdom has no layout: every width is 0 and `ResizeObserver` is a no-op stub (`setup.ts`). Test width-dependent UI
  by stubbing `HTMLElement.prototype.getBoundingClientRect`, a `ResizeObserver` that keeps its callbacks so the test
  can run them, and `window.matchMedia` for media queries (`src/test/Navbar.test.tsx`,
  `src/test/responsive-builder.test.tsx`); what needs real layout goes to the QA checklist.
- `npm test` runs one worker per CPU thread, and with every file in parallel a test can run up to ~6x slower than
  alone (a page's first render in a fresh worker is the costly part). Keep each test to what it checks: a heavy screen
  that is only on the way, such as the dashboard behind a redirect or around a header, becomes a stand-in with
  `vi.mock` (`src/test/redirect.test.tsx`, `src/test/KioskTopology.test.tsx`). A test whose subject is a heavy screen
  (the canvas, a whole page) and that outgrows vitest's 5 s per test or Testing Library's 1 s per wait under that load
  takes `SLOW_TEST` (last argument of `it`) or `SLOW_WAIT` (a wait's options) from `src/test/timeouts.ts`, with a
  comment naming what is slow; every other test keeps the defaults. Check a change with a plain `npm test`, not only
  with fewer workers.
- `src/test/offline-assets.test.ts` fails if `index.html`, `src/index.css` or `tailwind.config.js` reference a remote
  host: keep fonts, icons and styles in the bundle.

### 6.3 The full check before a pull request

The same commands CI runs ([section 10](#10-continuous-integration)):

```bash
(cd backend  && uv run pytest)
(cd frontend && npm test && npm run build)
uv run --project backend --locked --only-group dev python .github/scripts/check_pins.py   # from the repository root
```

---

## 7. Everyday workflows

### 7.1 Changing the database schema

Schema changes must be additive (no dropped or renamed columns; see [CONTRIBUTING.md](../CONTRIBUTING.md)):

1. Edit `backend/app/db/models.py`.
2. Add an idempotent `apply_NNNN(conn)` step to `backend/app/db/schema_sync.py`. It runs at startup after
   `create_all`, so existing databases gain the columns without Alembic.
3. Add an Alembic revision in `backend/alembic/versions/` that calls the same step.
4. Extend `backend/app/api/schemas.py` and the TypeScript types in `frontend/src/lib/api.ts`.
5. Add tests, then run `uv run alembic upgrade head` against a copy of an older database to check both paths.

A column that points at another row gets a foreign key. A JSON column goes into `backend/app/db/references.py`:
`ID_LISTS` when it holds row ids (they are then removed when the row is deleted, dropped on save when they name
nothing, and cleaned at every start), `NOT_ID_JSON` with the reason when it does not. SQLite gives a deleted row's id
to the next row, so an id kept anywhere else would pass to a stranger. `tests/test_stale_id_references.py` fails on
either omission.

### 7.2 Adding or upgrading a dependency

Dependencies are a deliberate decision in RMT: no telemetry, analytics or crash-reporting packages, no vendor SDKs,
and every version pinned exactly. CI rejects anything else ([section 10](#10-continuous-integration)).

**Python**

```bash
cd backend
uv add "package-name==1.2.3"                     # runtime dependency, exact pin
uv add --group dev "pytest-something==4.5.6"     # test-only dependency
uv lock --check                                  # uv add already re-locked; this confirms it
```

To upgrade, change the pin in `pyproject.toml` and run `uv lock --upgrade-package package-name`.

The **build backend** is pinned separately: `[build-system] requires` pins hatchling, and
`[tool.uv] build-constraint-dependencies` pins the packages hatchling needs. When you bump hatchling, check its
dependencies on PyPI, update those constraints to versions within its ranges, and run `uv lock` (the constraints are
recorded in `uv.lock`). `uv build` with `-v` prints the versions it selects (`Selecting: …`).

Then check the new tree against published advisories the way CI does:

```bash
uv export --locked --all-groups --no-emit-project --format requirements-txt --output-file /tmp/rmt-requirements.txt
uvx --from "pip-audit==2.10.1" pip-audit --strict --disable-pip --require-hashes -r /tmp/rmt-requirements.txt
```

**npm**

```bash
cd frontend
npm install --save-exact package-name@1.2.3       # .npmrc makes --save-exact the default anyway
npm audit                                        # V1 shipped with 0 vulnerabilities; keep it that way
```

Commit `package.json` and `package-lock.json` together, then run the [full check](#63-the-full-check-before-a-pull-request).

### 7.3 Building and running the Docker image

```bash
# from the repository root; RMT_GIT_SHA is optional (default "dev") and shown next to the version
docker build -f deploy/Dockerfile --build-arg RMT_GIT_SHA=$(git rev-parse HEAD) -t rmt:dev .
docker run --rm -e TLS_ENABLED=false -p 8080:8080 -p 8000:8000 rmt:dev   # banner: Route Me There v1.1.0 (abc1234)
```

The image builds for `linux/amd64` and `linux/arm64` (a Raspberry Pi 4 / 5 with a 64-bit OS builds it natively with
the commands above). To build the arm64 image on an amd64 machine, set up QEMU for Buildx (Docker Desktop has it) and
run `docker buildx build --platform linux/arm64 -f deploy/Dockerfile -t rmt:arm64 --load .`. CI builds and boots
both, each on a native runner of its architecture. 32-bit ARM (`linux/arm/v7`) is not supported: the uv image has no
such variant and most locked wheels have no 32-bit ARM build.

The build context is the repository root. `.dockerignore` keeps your local installs (`node_modules`, `.venv`), build
output, `.env` files and the data directory out of it, so a `node_modules` built for your machine never replaces the
one `npm ci` installs for the image's platform, and no local secret reaches the builder.

Every image the Dockerfile pulls is pinned by digest (`name:tag@sha256:…`). To move to a newer base image, look up the
digest of the tag's multi-arch index and replace it:

```bash
docker buildx imagetools inspect node:22-alpine | head -3      # the first "Digest:" line
```

`backend/tests/test_deploy_manifests.py` and the pin check fail on any image reference without a digest.

### 7.4 Updating the vendored Swagger UI

Follow `backend/app/vendor/swagger-ui/README.md`: download the `swagger-ui-dist` tarball, check its `sha512` against
`npm view swagger-ui-dist@<version> dist.integrity`, copy the same files and update the README.

---

## 8. Coding conventions

- **Python:** 3.12, type hints everywhere, `from __future__ import annotations`; async all the way down the request
  path. Never `str(exc)` an unexpected exception into a response: log it and answer generically.
- **TypeScript:** strict mode; pure logic in `lib/`, React in `components/` and `pages/`; Tailwind utility classes;
  shadcn-style primitives in `components/ui/`. No `dangerouslySetInnerHTML`.
- **Tokens** are always reported as prompt, completion and total.
- **Privacy:** no logging of prompt or response content outside the `log_chat_content` switch; no outbound calls that
  are not to a configured backend.
- **Energy:** health checks must never wake servers; Wake-on-LAN servers are probed with `tcp_probe` only.
- **Dual ports:** anything that is not inference must stay unreachable on the inference port.

[`AGENT.md`](../AGENT.md) §4–§6 has the complete list and [CONTRIBUTING.md](../CONTRIBUTING.md) the project tenets.

---

## 9. Versioning and releases

### 9.1 Policy

- **Semantic Versioning** ([SemVer 2.0.0](https://semver.org)): `MAJOR.MINOR.PATCH`. A patch release fixes bugs, a
  minor release adds features, and only a new major version may break anything.
- **No breaking changes within 1.x.** Every 1.x release keeps the API (`/v1/*`, `/api/*`, `X-RMT-*`), the database,
  environment variables, ports, the `/data` volume and established UI features working, as
  [CONTRIBUTING.md](../CONTRIBUTING.md#1--no-breaking-changes) requires of every change.
- **Migrations are forward-only.** An upgrade adds columns (`schema_sync.apply_NNNN` and an Alembic revision) and
  never removes any. The startup upgrade (the `schema_sync` steps every start of RMT runs) has no way back: going
  back to an older version means restoring the backup taken before the upgrade. The Alembic revisions do have
  downgrades, for operators who manage migrations with Alembic; some refuse while rules depend on the newer schema
  ([Architecture §3.3](ARCHITECTURE.md#33-schema-management)).
- **Back up `/data` before upgrading.** It holds the SQLite database, the encryption secret and the TLS certificate
  (with PostgreSQL or MySQL, back up that database as well). With Docker:
  `docker run --rm -v rmt_data:/data -v "$PWD":/backup alpine tar czf /backup/rmt-data.tgz -C /data .` (or copy the
  volume's directory while RMT is stopped).
- **No update checker.** RMT never phones home, so it will never tell you a new version exists. Watch the
  [GitHub releases](https://github.com/Ejo2001/route-me-there/releases) (*Watch → Custom → Releases*) and read
  [CHANGELOG.md](../CHANGELOG.md) before upgrading.

### 9.2 One version, one source

`backend/pyproject.toml` is the single source of truth. Never edit a version by hand: change it with the bump script,
which also updates every copy that has to match.

| Where | How it gets the version |
|---|---|
| `backend/pyproject.toml` | the source |
| backend at runtime | `app/version.py` reads the installed package (`importlib.metadata`), `0.0.0+unknown` when not installed |
| `backend/uv.lock` | written by the bump script (`uv sync --locked` fails when it differs) |
| `frontend/package.json`, `package-lock.json` | written by the bump script |
| web UI | `vite.config.ts` puts `package.json`'s version into the bundle as `__APP_VERSION__` (`src/lib/version.ts`) |

```bash
python3 scripts/bump_version.py 1.2.0          # pyproject.toml, uv.lock, package.json, package-lock.json
python3 scripts/bump_version.py --check        # do they agree? (CI: "Versions · pyproject.toml = package.json")
```

The script accepts SemVer without build metadata; pre-releases are `-alpha.N`, `-beta.N` or `-rc.N` (Python
packaging stores `1.2.0-rc.1` as `1.2.0rc1`, and `app/version.py` shows it as SemVer again). Run `uv sync` afterwards
so your local environment reports the new version.

The image also records the commit it was built from: the build argument `RMT_GIT_SHA` (default `dev`) becomes an
environment variable of the same name. CI passes the commit; for a local build pass it yourself
(`--build-arg RMT_GIT_SHA=$(git rev-parse HEAD)`, see [7.3](#73-building-and-running-the-docker-image)).

### 9.3 Where the version is shown

| Where | Shows |
|---|---|
| startup banner (`docker logs rmt`) | `Route Me There v1.1.0 (abc1234)` |
| `python -m app --version` (`docker exec rmt python -m app --version`) | the same line |
| `GET /api/version` (any signed-in account) | `{"version": "1.1.0", "git_sha": "<full commit>"}` |
| `/api/docs` | the version next to the title |
| web UI | next to the logo in the header, and Settings → About (UI and server version, build commit) |

The inference port and `/healthz` never report the version.

### 9.4 Releases

A release is a `vX.Y.Z` tag on `main`. Pushing it runs `release.yml`, which:

1. checks that the tag matches every recorded version and that `CHANGELOG.md` has a section for it;
2. runs both test suites;
3. builds and smoke-tests `linux/amd64` and `linux/arm64`, each on a native runner of its architecture
   (`ubuntu-24.04`, `ubuntu-24.04-arm`), and pushes each by digest, with provenance and an SBOM;
4. once both are pushed, joins them into one multi-arch image and gives it its tags on Docker Hub as
   `ejo2001/route-me-there` (`docker buildx imagetools create`), so no tag ever points at one architecture alone;
5. creates the GitHub Release.

The steps, the tag scheme and the one-time setup (Docker Hub token, repository secrets, tag ruleset) are in
[RELEASING.md](../RELEASING.md). Changes waiting for the next release go under `## [Unreleased]` in
[CHANGELOG.md](../CHANGELOG.md), added in the same pull request as the change.

---

## 10. Continuous integration

Five GitHub Actions workflows live in `.github/workflows/`. Four run on pull requests to `main`; the fifth, **Release**,
runs only for pushed version tags. Every action is pinned to a full commit SHA, and jobs run with read-only repository
permissions unless they need more.

| Workflow | Triggers | Jobs | Run it locally |
|---|---|---|---|
| **CI Tests** (`ci-tests.yml`) | pull requests and pushes to `main`, manual | `uv sync --locked` + `uv run pytest`; `npm ci` + `npm test` + `npm run build`; `scripts/bump_version.py --check` (one version in `pyproject.toml`, `package.json` and both lockfiles) | [6.3](#63-the-full-check-before-a-pull-request), [9.2](#92-one-version-one-source) |
| **Docker Build** (`docker-build.yml`) | pull requests and pushes to `main`, manual | builds `deploy/Dockerfile` for linux/amd64 and linux/arm64, each on a native runner (`ubuntu-24.04`, `ubuntu-24.04-arm`; BuildKit cache per architecture), checks each image's platform and that it runs as non-root, boots it and probes both listeners, including the dual-port 404s, and that its log names the version and commit | [7.3](#73-building-and-running-the-docker-image) |
| **Security Scan** (`security-scan.yml`) | pull requests and pushes to `main`, **weekly** (Mondays 04:17 UTC), manual | CodeQL (Python, JavaScript/TypeScript, workflow files; `security-extended`), dependency review of new dependencies, `npm audit` + `npm audit signatures`, `pip-audit` over the hashed `uv.lock` export | [7.2](#72-adding-or-upgrading-a-dependency) |
| **Dependency Pin Check** (`dependency-pin-check.yml`) | pull requests and pushes to `main`, manual | `uv lock --check`, then `.github/scripts/check_pins.py` | [6.3](#63-the-full-check-before-a-pull-request) |
| **Release** (`release.yml`) | pushed `v*.*.*` tags only, never pull requests | the tag equals every recorded version and has a CHANGELOG section; both test suites in the Dockerfile's pinned base images; `linux/amd64` and `linux/arm64` each built, smoke-tested and pushed by digest on a native runner, with OCI labels, provenance and an SBOM; the Docker Hub tags on the multi-arch index only once both are pushed; the GitHub Release. No third-party actions: plain `git`, `docker buildx`, `gh` and digest-pinned images | [RELEASING.md](../RELEASING.md) |

### The dependency pin check

`.github/scripts/check_pins.py` fails the build when anything can float:

| Ecosystem | Fails on |
|---|---|
| Python (`pyproject.toml`) | any requirement that is not `name==version` (ranges, `~=`, wildcards such as `==1.*`, no version, URLs); a missing `uv.lock` |
| npm (`package.json`) | `^`, `~`, `*`, `x`, ranges, dist-tags (`latest`), Git or URL specifiers; a missing lockfile; a lockfile whose declared dependencies differ from `package.json`; lockfile entries resolved from anywhere but `https://registry.npmjs.org` or without an integrity hash; `.npmrc` without `save-exact=true` |
| Docker | `# syntax=`, `FROM`, `COPY --from` and `RUN --mount from=` images without `@sha256:`; remote `ADD` without `--checksum`; Compose services that pull an image by tag; Kubernetes container images and kustomize image overrides without a digest |
| GitHub Actions | any `uses:` that is not a full 40-character commit SHA; job and service containers without a digest; `env:` values named `*_IMAGE` (images that `run:` steps or action inputs pull, such as the BuildKit image `docker-build.yml` and `release.yml` build with, and `release.yml`'s SBOM scanner) without a digest |

Findings appear as annotations on the pull request diff and as a table in the run summary. Some findings are
reported without failing the build (run the script with `--strict` to turn warnings into failures):

- **Warning** for an unpinned `[build-system] requires` entry: `uv.lock` does not cover build backends, so the pin
  in `pyproject.toml` is the only thing fixing it. The backend's build backend is pinned (`hatchling==1.33.0`), so
  this does not fire today.
- **Notice:** `deploy/k8s/standard/deployment.yaml` and `deploy/k8s/ha/deployment.yaml` use the placeholder `ghcr.io/example/rmt:1.0.0`. It is on the script's
  explicit allowlist (`ALLOWED_UNPINNED_IMAGES`) because it has to be replaced by your own image anyway; deploy that
  image by digest.
- **Notice:** `deploy/docker-compose.yml` uses RMT's own published image by tag, `ejo2001/route-me-there:1`. This
  one file and this one tag are allowlisted on purpose: the Compose file follows the 1.x line, so
  `docker compose pull` brings users every 1.x patch (no breaking changes within 1.x), which a digest would
  freeze. Any other file, image or tag still fails.

### Recommended repository settings

- Protect `main` and require the jobs above (`Versions · pyproject.toml = package.json`, `Backend · pytest`,
  `Frontend · vitest, tsc, vite build`,
  `Build & smoke-test the image (linux/amd64)`, `Build & smoke-test the image (linux/arm64)`,
  `Exact pins, image digests & lockfiles`, the CodeQL jobs and
  `npm audit` / `pip-audit`) before merging.
- CodeQL result upload and dependency review need **code scanning** and the **dependency graph**: available for free
  on public repositories and with GitHub Code Security on private ones. Until then those two jobs fail; the others
  do not depend on it.
- Enable **private vulnerability reporting** (Settings → Code security) so the issue form's security link works.

---

## 11. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `PermissionError: [Errno 13] … '/data'` on start | no `backend/.env`: copy `../.env.example` to `backend/.env` (sets `RMT_DATA_DIR=./.data`) or export `RMT_DATA_DIR` |
| `[Errno 98] … address already in use` | another process holds 8443, 8080 or 8000: set `PORT` / `API_PORT` (for example `18080` / `18000`) |
| Browser warns about the certificate on `https://localhost:8443` | expected with the self-signed certificate; accept it, or develop with `TLS_ENABLED=false` (section 5.2) |
| `/v1/...` answers `404` "The inference API is disabled on the admin port" | use the inference port `8000`, or switch on *Allow /v1 on the admin port* in Settings, or run a single listener with `API_PORT=0` |
| The UI shows "No backends yet" and nothing streams on `npm run dev` | the backend is not on `RMT_DEV_BACKEND` (default `http://127.0.0.1:8080`): start it with `TLS_ENABLED=false` or point `RMT_DEV_BACKEND` at it |
| Live topology stays empty, browser console shows WebSocket errors | the session expired (log in again), or a reverse proxy does not forward WebSocket upgrades on `/api/ws/events` |
| Login answers `429` "Too many failed login attempts" | five failed logins from your address within a minute: wait a minute, or restart the backend (the window is in memory); `LOGIN_MAX_FAILURES_PER_MINUTE` changes the budget |
| Signed out in every browser after logging out or changing the password in one | expected: signing out, a password change or reset, and deactivation end every session of the account (a password change keeps the browser that made it signed in) |
| The setup wizard asks for a setup code | it is printed in the backend's log at start-up while no account exists (`No admin account yet: … setup code XXXX-XXXX-XXXX-XXXX`); or set `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD` to skip the wizard |
| `uv sync --locked` fails because the lockfile needs to be updated | `pyproject.toml` changed without `uv lock`: run `uv lock` and commit `uv.lock` |
| `npm ci` refuses to install because `package.json` and `package-lock.json` are not in sync | run `npm install` (with `--legacy-peer-deps` if npm crashes with `edgesOut`), then `npm ci` again, and commit both files |
| npm crashes with `reading 'edgesOut'` while regenerating the lockfile | npm 10 and Vitest 4's optional peers; see [section 4](#4-frontend-setup-with-npm) |
| Odd import errors after switching branches | dependencies changed: run `uv sync` in `backend/` and `npm ci` in `frontend/` |
| Start-up error `unable to decrypt stored secret (RMT_SECRET_KEY changed?)` | the data directory's `.secret_key` (or `RMT_SECRET_KEY`) no longer matches the database: restore the original secret, or re-enter upstream API keys |
