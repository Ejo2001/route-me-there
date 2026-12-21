# AGENT.md — orientation for AI coding agents

This file explains how **Route Me There (RMT)** is built so that an agent can continue development without
rediscovering everything. Read it fully before changing code.

## 1. What RMT is

A self-hosted, privacy-first OpenAI-compatible gateway in front of local and cloud LLM servers: smart auto-routing,
visual routing rules with fallbacks, multi-server races, Wake-on-LAN orchestration, multi-user RBAC with quotas, and
a live topology UI. Licensed AGPLv3. No vendor SDKs (LiteLLM was removed deliberately), no telemetry, no phone-home.

## 2. Architecture

```
backend/  FastAPI (async) + SQLAlchemy 2.0 async + httpx         frontend/  React 18 + Vite + TypeScript + Tailwind + React Flow
   app/__main__.py      dual Uvicorn listeners in one loop          src/App.tsx           routes, RequireAuth / RequireAdmin
   app/main.py          create_app(): routers, lifespan, state      src/auth.tsx          AuthProvider (session cookie)
   app/services/ports.py InferenceApp: /v1-only ASGI wrapper        src/lib/api.ts        typed client + endpointUrls()
   app/services/alias.py /api/<slug>/v1 alias + admin-port guard    src/lib/events.ts     pure realtime reducer (in-flight streams)
   app/api/v1_proxy.py  _authorize / check_key: keys, quotas, ACLs  src/lib/flow.ts       pure flow model + layout + compile
   app/api/v1_media.py  /v1/audio/*, /v1/images/*, /v1/videos       src/lib/media.ts      capabilities, scopes, endpoint icons
   app/db/provider_matrix.py  capability matrix per provider        src/lib/providers.ts  the matrix, read from the API
   app/services/router_engine.py  routing / fallback / race         src/components/FlowCanvas.tsx   visual builder
   app/services/proxy_stream.py   httpx transport (passthrough)     src/components/TopologyGraph.tsx live topology
   app/services/translators.py    Anthropic / Gemini / Ollama       src/components/EndpointBanner.tsx URLs + Quick Connect
   app/services/target_settings.py per-target settings              src/components/AdvancedSettingsDrawer.tsx (+ lib/advanced.ts)
   app/services/endpoints.py      endpoint table + capabilities
   app/services/multipart.py      upload spool, cap, re-encoding
   app/services/media_adapters.py / media_transport.py  MediaAdapter per provider + transport
   app/services/media_jobs.py     video job ids, ownership, purge
   app/services/health_worker.py  probes, status transitions        src/pages/*           Dashboard, Backends, RoutesPage,
   app/services/wol_service.py    magic packets + webhooks + detect_mac                                SecurityAndLogs, Users, Settings, Setup
   app/services/event_bus.py      in-memory / Redis pub-sub         deploy/   Dockerfile, docker-compose.yml, k8s/{base,standard,ha}
   app/services/avatars.py        avatar uploads + /api/avatars                                        (kustomize)
   app/services/emulation/        Ollama API + Wyoming listeners    src/components/EmulationSection.tsx (+ lib/emulation.ts)
   app/db/models.py     ORM models · alembic/ migrations
```

### Dual ports
`python -m app` (`app/__main__.py`) builds **two** `uvicorn.Server`s sharing the same FastAPI `app` object and event
loop: the admin listener (`PORT`, default 8443, HTTPS with a generated self-signed cert) runs the lifespan; the
inference listener (`API_PORT`, default 8000, `lifespan="off"`) wraps the app in `InferenceApp`, which lets through only
`/v1/*`, `/api/<slug>/v1/*` and `/healthz`, tags the scope with `rmt_inference_port`, and answers 404 for everything
else. `EndpointAliasMiddleware` (outermost ASGI layer) rewrites the alias path and refuses `/v1` on the admin port when
`GatewaySettings.allow_v1_on_admin_port` is off (the default) **and** a dedicated inference listener exists; with
`API_PORT=0` the admin port always serves `/v1`. Gateway defaults: `allow_v1_on_admin_port=False`,
`require_api_keys=False`, `emulate_requested_model=True`, `log_chat_content=False`. The test suite's `app` fixture
switches the first two ON (it calls `/v1` through the admin app with keys); mark a test `gateway_defaults` to get
the untouched defaults. `Settings.effective_api_port` is `None` when the second listener is
disabled (`API_PORT=0`, `API_ENABLED=false`, or same port as the admin listener).

### Request path (`/v1/*`)
`v1_proxy.authenticate_api_key` → `ClientIdentity` (API key + owning user, or anonymous when
`require_api_keys` is off) → key validity / expiry / max uses / rpm (in-memory sliding window) / rpd & token quotas
(SQL aggregates over `request_logs`) / user quotas (`enforce_user_quotas`, shared with the live test) → model ACL (`403 model_not_permitted`) → `ProxyRequest` (carries
`request_id`, key/user tags and `allowed_backend_ids`) → `RouterEngine.handle`:
explicit rule (PRIMARY_FALLBACK, RACE_FASTEST, LOAD_BALANCE or BALANCER) → user `*` catch-all rule → auto-pool over
`BackendServer.discovered_models` (always last, never preempts a user rule) → 404. **Load / busy servers:**
`services/backend_load.BackendLoad` (`RouterEngine.load`, in memory) counts requests in flight per server from
`_attempt` until `_record` (`RequestContext.held`; race losers and abandoned reads release early) and keeps a TTFT
moving average. A server at `BackendServer.max_concurrent_requests` (NULL = unlimited) is busy: a busy primary with a
free fallback overflows to it (`BACKEND_BUSY` event), races leave busy candidates out while a free one exists, and
the auto-pool tries busy servers last. **Gateway queue (hard limit):** the limit is never exceeded upstream. `_attempt`
first takes a slot with `BackendLoad.acquire_slot` (a per-server FIFO semaphore whose size follows the stored limit;
`set_limit`, called by `PUT /api/admin/backends/{id}`, lets waiting requests go at once when the limit is raised or
cleared), so with nowhere else to go a request waits **at the gateway**, first come first served, and publishes
`REQUEST_QUEUED` (`backend_id`, `position` in line, `active`, `limit`). `ROUTE_DECISION` is published only once the slot is
granted, so a held request is drawn on the client ➔ gateway wire ("Queued") until it is released. The wait counts
toward the timeout switch (`wait_for` cancels the waiter, the fallback answers). Waiting requests count as load
(`is_busy`, `utilisation` = (active + queued) / limit). `max_concurrent_requests` 0 is accepted as unlimited (stored
NULL). Per replica, like all of `BackendLoad`: N replicas allow N × limit. **Client gone:** `v1_proxy._route_while_connected`
runs `RouterEngine.handle` next to a watcher on `request.receive()`; a client that hangs up before its response
starts (queued, waking, slow first token) gets its routing cancelled, so it leaves the queue and never reaches the
server; `handle` closes a cancelled request as a 499 (`REQUEST_COMPLETED`, request log), like an abandoned body. **LOAD_BALANCE** (Group / Intelligent Load Balancer, members stored as race
targets): `_route_group` ranks members hosting the model by `BackendLoad.rank_key` (not busy, utilisation, recent
TTFT, probe latency), publishes `GROUP_SELECTED`, fails over member by member, then to the rule's fallback, and wakes
a `wake_if_sleeping` member when none is online. **BALANCER** (the Load Balancer block): a normal rule for its
`public_model_name` (the trigger's model) whose members are the servers wired to the block's `BACKENDS ➔` port,
stored as race targets (at least one, validated in `RouteCreate`); `_route_group(ctx, balancer=True)` ranks them by
`BackendLoad.rank_key` (`GROUP_SELECTED` with `balancer: true`, routing label `balancer`), fails over through the
ranking, then wakes a `wake_if_sleeping` member. Only wired servers are candidates. The old model-list balancer
(`ModelRoute.balanced_models`, migration 0008) was dropped: the column stays and is always stored empty. The auto-pool is the
**default Smart Auto-Routing rule** (`GatewaySettings.smart_auto_routing_enabled`, mirrored in `GatewayRuntime`):
deleted (off) = strict mode, a model without a rule gets `404 model_not_routed` ("Model '<name>' is not routed
(Smart Auto-Routing is disabled).") and `/v1/models` lists only rule names (unless a `*` rule exists). **Timeout
switch:** `ModelRoute.timeout_seconds` wraps the primary attempt (first chunk) in `asyncio.wait_for`; on expiry a
`TIMEOUT` event is published and the fallback answers (no fallback = `504 upstream_timeout`). **Race win
condition** `ModelRoute.race_strategy`: `complete` (default; `_race_attempt` reads each candidate to the end with
`proxy_stream.read_until` and replays the winner), `token` (reads up to the first generated text) or `ping` (the
first `on_connect` callback, fired by `start_upstream` once a 2xx status arrives, decides; losers are cancelled
at once). Re-saving a race rule keeps the rows of servers that stay in the race (`admin_routes._apply`), or the
`(route_id, backend_id)` unique key trips. Before giving up on a
server whose stored status is OFFLINE/WAKING and older than `RECHECK_AFTER_SECONDS`, the engine re-probes it
(`_confirm_available`, sleep-safe for WoL servers); a primary answering 404 (model not there) fails over when the
rule has a fallback; empty or `*` upstream names mean "same as requested" (`_upstream_name`). A streamed request
answered with plain JSON is replayed as SSE (`proxy_stream.json_completion_as_sse`), and a last SSE event without
its blank line is terminated before it reaches the client. Every event the engine
publishes carries the identity tags (`ProxyRequest.tags`) so the UI can attribute traffic, including `anonymous`
(no key and no owning user; kiosk privacy keeps it, so a request whose identity was hidden is never counted as
anonymous). `/api/admin/stats` reports that bucket as `requests_anonymous`. `_record` writes a
`RequestLog` (tokens from upstream usage or estimated via `translators.estimate_*`; prompt/response text only when
`GatewaySettings.log_chat_content` is on). A `model` longer than `router_engine.MAX_MODEL_NAME_LENGTH` (255, the
log column) is refused with 400 before routing, so every routed request gets the log row its rpd / token quotas count;
Prometheus series take `RequestContext.metric_model` (the matched rule's name, `*` for the catch-all, or a model a
server reported), never the client's string. **Stream usage:** `start_openai_upstream` adds
`stream_options.include_usage` on the client's behalf (`UpstreamStart.usage_injected`; retried without it if a
strict server rejects the field), `_tracked_stream` reads the counts in any form (`translators.stream_usage`:
OpenAI `usage`, Ollama `prompt_eval_count` / `eval_count`, llama.cpp `timings`) and withholds the usage-only chunk
the client did not ask for. Without usage the fallback is `max(1, chars // 4)` over everything generated
(`delta_chars`). Counts are stored and shown as non-negative integers; the UI never prefixes them (`formatTokens`). The log keeps `public_model_name` (requested), `upstream_model` (what
answered) and `client_ip` (`v1_proxy.client_ip_of`: `request.client`); the key
remembers `last_ip` / `recent_ips` (`ApiKey.remember_ip`). **Forwarded headers:** `ProxyHeadersMiddleware` (uvicorn's,
added last in `create_app`, so it is the outermost layer and serves both listeners and the tests) resolves
`X-Forwarded-For` / `X-Forwarded-Proto` only when the peer is in `FORWARDED_ALLOW_IPS` (`Settings.forwarded_allow_ips`,
default `127.0.0.1,::1`; `*` in the k8s ConfigMap), taking the right-most untrusted hop; Uvicorn itself runs with
`proxy_headers=False`. Never read `X-Forwarded-For` by hand: the login and kiosk rate limits (`auth.client_ip`) key on
`request.client`, and a forged header must not buy a fresh bucket.

**Requested vs. upstream model.** Events carry `model` = `requested_model` and `upstream_model`
(`router_engine._models`): `ROUTE_DECISION` (published by `_attempt` before every upstream attempt: the request
leg), `STREAM_STARTED` (first token: the response leg), `STREAM_FINISHED`, `REQUEST_COMPLETED`, `FALLBACK`.
`STREAM_FINISHED` is published by `_tracked_stream` the moment `data: [DONE]` is handed to the client (at the
latest when the stream ends), i.e. **before** the upstream socket is closed and the request log is written; only
then follows `REQUEST_COMPLETED`. With
`emulate_requested_model` on, the JSON body and every SSE `data:` line get `"model"` rewritten to the requested name
(`_emulate_model_line`, so streams are forwarded line by line); off = byte-for-byte passthrough and translators are
handed the upstream name. `X-RMT-Upstream-Model` / `X-RMT-Requested-Model` headers are always sent.

**Live test request.** `POST /api/admin/routes/test` (`admin_routes.test_route`, any logged-in account, its ACLs
apply, and so do its own rate limits and token quotas: `_check_test_quotas` runs `v1_proxy.enforce_user_quotas`, the
account half of `/v1`'s `_enforce_quotas` (the same `api_key_limiter` bucket `user:<id>` and the same `request_logs`
counts), first in both handlers, `/test/transcribe` before it reads the upload; `ApiKeyRejected` becomes an
`HTTPException` 429 with `Retry-After`; admins have none; the test's requests are logged for the account like `/v1`'s,
so both draw on one count; the session's transaction ends there, nothing is held while the answer streams) runs one
real streamed chat request through `RouterEngine.handle` and answers with SSE: `route` (every bus
event of that `request_id`), `delta` (answer text), `reasoning` (`reasoning_content` / `reasoning` / `thinking` of
reasoning models) and a final `result`. No `max_tokens` is sent unless the caller sets one: a small cap ended
reasoning models before they wrote any answer. The block shows reasoning (and inline `<think>` blocks,
`splitThinking`) in a collapsible "Reasoning / Thought" section above the "Answer". An optional `route` body (a `RouteCreate`) makes
the request follow that unsaved rule instead of the stored ones. **Modes** (`RouteTestRequest.mode`, `TEST_MODES`):
`chat` | `classify` (`result.classification`) | `tts` (`result.audio`, base64) | `image` (`result.image`, base64 only,
type by magic bytes, a URL answer is `url_withheld` and never fetched); speech to text is the multipart
`POST /api/admin/routes/test/transcribe` (`spool_upload` under `MAX_UPLOAD_MB`, `MultipartUpload.drop("route")`
before routing, `result.transcript`). All share `_run_test` / `_check_test_access`; non-chat modes set
`ProxyRequest.store_content = False` (never in the request log). UI: `FlowCanvas` `TestInputs` (Request Type select,
`TEST_KINDS` incl. `embeddings` and `video`, which only explain why they cannot be tested; `TestRun.mode` undefined =
`testKindFor(selection)`, the wired trigger's first request type, `modeOnWiring` drops a picked kind the trigger
does not take; a hint when the kind is outside the selection), `MediaResult` (`ClassificationBars`, `<audio>` from an object URL, `<img>`
only from a data URL of PNG / JPEG / GIF / WebP), `api.routes.test` / `testTranscribe`; the test block stores mode,
voice, b64 and language, never the file.

### Versioning
`backend/pyproject.toml` is the only place the version is written; `scripts/bump_version.py <semver>` changes it and
the copies that must match (`backend/uv.lock`, `frontend/package.json`, both version fields of `package-lock.json`),
and `--check` fails when they differ (CI job `Versions · pyproject.toml = package.json`). `app/version.py`:
`get_version()` reads the installed package (`importlib.metadata`, `0.0.0+unknown` when not installed; PEP 440
pre-releases such as `1.1.0rc1` are shown as SemVer `1.1.0-rc.1`), `git_sha()` is `RMT_GIT_SHA` (a Dockerfile build
argument baked into the image's environment, default `dev`), `product_line()` = `Route Me There v1.1.0 (abc1234)`:
the first banner line (`__main__.banner_lines`) and `python -m app --version` (argparse, exits before the settings are
read; `main(argv=())`, so tests call `main()`). `FastAPI(version=get_version())` puts it in OpenAPI and the Swagger
title. `GET /api/version` (`api/about.py`, `require_user`) returns `{version, git_sha}`; it is never on the inference
port (`InferenceApp`) or in `/healthz`. The web UI's version is `package.json`'s, compiled in by `vite.config.ts`
`define` as `__APP_VERSION__` (`lib/version.ts` `APP_VERSION`, `versionLabel`): a label next to the Navbar logo and
Settings → About, which also shows `/api/version` and warns when the two differ (a stale page after an upgrade).
Policy (SemVer, no breaking changes within 1.x, forward-only migrations, no update checker): `docs/DEVELOPMENT.md` §9;
release notes: `CHANGELOG.md` (Keep a Changelog, entries go under `[Unreleased]`). **Releases** (`RELEASING.md`):
a pushed `v*.*.*` tag runs `.github/workflows/release.yml`, which has **no `uses:` at all** (plain `git` checkout,
the runner's `docker buildx` / `gh`; images it pulls are `*_IMAGE` env values pinned by digest, which
`check_pins.py` enforces). The `verify` job checks `bump_version.py --check <tag>` and `changelog_section.py`,
computes the Docker Hub tags with `scripts/release_tags.py` (exact version always; `MAJOR.MINOR`, `MAJOR`, `latest`
only for a final release that is the newest it covers; pre-releases only the exact tag), and runs both suites in the
base images `deploy/Dockerfile` pins, and emits one set of OCI labels. `build-amd64` (`ubuntu-24.04`) and `build-arm64`
(`ubuntu-24.04-arm`, native, no QEMU) run word-for-word identical steps: boot their own build before logging in,
then push `docker.io/ejo2001/route-me-there` **by digest, untagged**, with provenance `mode=max` and an SBOM, and no
BuildKit cache. `merge` needs both: `docker buildx imagetools create` (a `--dry-run` first checks both platforms and
their attestations) writes the `release_tags.py` tags on the multi-arch index and outputs its digest. Only these three
jobs get `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN`. `release` (`contents: write`, no checkout) runs
`gh release create`. `tests/test_release_workflow.py` guards this shape. `deploy/docker-compose.yml` pulls
`ejo2001/route-me-there:1`, the one tag-only image `check_pins.ALLOWED_UNPINNED_IMAGES` allows for that file;
`deploy/DOCKERHUB.md` is the Docker Hub overview, updated by hand.

### Upstream transport
`proxy_stream.start_upstream` picks: Anthropic/Gemini → `start_translated_upstream` with the matching `Translator`
(request builder, JSON response mapper, streaming state machine that emits OpenAI SSE chunks); Ollama → OpenAI
passthrough with automatic fallback to the native `/api/*` translator on 404/405/501; everything else → byte-for-byte
OpenAI passthrough. `UpstreamStart` represents a started response whose first chunk has already arrived (race mode
cancels the losers by closing their responses).

**Unread stream bodies.** `RoutedResponse.body_iter` is a `TrackedBody`; `v1_proxy.TrackedStreamingResponse`
closes it when the response ends. A client that left before the body was read (the generator never started, so
its own `finally` never runs) gets the upstream closed and a `REQUEST_COMPLETED` with status 499, so no topology
keeps a ghost "in flight" request.

### Advanced Settings (per target)
Every responding target of a rule (primary, fallback, each race / group / balancer member) may carry settings that
RMT injects into the requests it sends to that target only: `ModelRoute.primary_params` / `fallback_params` and
`ModelRouteRaceTarget.params` (migration 0016, `JSON(none_as_null=True)`, NULL = none = the request goes exactly as
before). Stored shape, versioned: `{"v": 1, "params": [{name, value, mode}], "thinking": {level, mode}, "extra_body":
{...}, "headers": [{name, value_encrypted}]}`. Validation lives in `services/target_settings.py` (shared by
`schemas.TargetSettingsIn` and the engine): typed, range-checked parameters (`PARAM_NAMES`), `mode` `override` (UI
default) or `default` (only if the client sent nothing), thinking `off|low|medium|high`, `extra_body` ≤ 16 KB without
`RESERVED_BODY_KEYS`, ≤ 20 headers whose names are HTTP tokens outside `DENIED_HEADERS` (auth, framing,
`proxy_stream.HOP_BY_HOP`) and `x-rmt-*`, values printable ASCII ≤ 4 KB (httpx sends ASCII). **API:** header values
are encrypted with `app.state.secret_box` and returned as `MASK` plus `ref` (`<route id>:primary|fallback|b<backend
id>`); `admin_routes._encode_settings` (before `_apply`) turns a mask back into the stored ciphertext from `ref` or the
same slot of the rule being saved, using the state before the save (a `ref` may name another rule: Copy to all
members, shared blocks); an unresolvable mask is a 422. On PUT a settings field left out is **kept** (`KEEP`, via
`model_fields_set`) and `null` clears; `RouteBase` clears primary / fallback params when that target does not exist.
`_apply` keeps race rows, so members keep their params. `bootstrap`'s `RequestValidationError` handler masks header
values in 422 inputs (`redact_validation_error`). **Engine:** `_attempt(..., settings=)` (each caller passes its own
target's settings; auto-pool none) calls `target_settings.resolve` on a **deep copy** of the payload (params / thinking
for chat and completions only; media endpoints get only the headers and, for JSON bodies (`multipart=False`), the
extra body; embeddings nothing; `ctx.request.payload` is never changed, so logs, quotas and the next attempt see the
client's request), skips `UNSUPPORTED_PARAMS` per provider, writes `max_tokens` as `max_completion_tokens` for OpenAI chat,
strips the client's thinking controls in override mode, and hands `proxy_stream.UpstreamOverrides(thinking,
extra_body, headers)` to `start_upstream` (None without settings: the old call). The transport maps thinking
(`translators.openai_thinking` for passthrough providers; `thinking=` of `anthropic_request` / `gemini_request` /
`ollama_request`), applies `merge_patch` (RFC 7386) **after** translation and sends custom headers after `_auth_headers`
(case-insensitive replace; health probes and discovery never get them). Thinking map (checked against upstream docs,
Dec 2026; never text in the messages): vllm `chat_template_kwargs.enable_thinking` + `reasoning_effort` for levels;
llamacpp `enable_thinking`, off also `reasoning_effort: "none"`; strata / openai_compat `enable_thinking`; ollama `/v1`
`reasoning_effort` (`"none"` = off), native `think`; openai `reasoning_effort`; anthropic `disabled` / `adaptive` +
`output_config.effort` (budget-only Claude ≤ 4.5: `enabled` + `budget_tokens` 2048/8192/16384 below `max_tokens`;
`temperature` / `top_k` dropped while thinking); gemini 2.5 `thinkingBudget` (0/1024/8192/24576), 3+ `thinkingLevel`
(`MINIMAL`/`LOW`/`MEDIUM`/`HIGH`). `ROUTE_DECISION` carries `applied_params` (names) and `applied_headers` (count)
only when something applied; header names and values never reach events, logs or errors. Tests:
`tests/test_advanced_settings.py`.

### Media endpoints
`api/v1_media.py`: `POST /v1/audio/transcriptions|translations` (multipart, `stt`), `/v1/audio/speech` (JSON →
audio, `tts`; `input` required, `speed` 0.25–4.0 checked before routing, `invalid_speed`), `/v1/images/generations`
(JSON) and `/v1/images/edits` (multipart) (`image`, `prompt` required), and the EXPERIMENTAL `/v1/videos` jobs
(`video`). Same `authenticate_api_key` dependency as chat, model ACL (403), `_route_while_connected` (499), every
`/v1` path so the inference port and the alias serve them. `services/endpoints.py` is the single table (name, path,
capability, body kind); `ProxyRequest.endpoint` carries the name (`audio.speech`, ...), stored in the existing
`RequestLog.endpoint` column (NOT NULL since 0001, old rows hold chat / completions / embeddings).
**Classification** (`POST /v1/classify`, `v1_proxy.classify`, `check_classify`: `input` a text or 1-2048 texts, else
400 `invalid_request`): capability `classify`, vLLM's shape (see docs/ARCHITECTURE.md §1.13). Endpoint sets in
`services/endpoints.py`: `TEXT_ENDPOINTS` (chat / completions / embeddings), `MEDIA_ENDPOINTS`, `ADAPTER_ENDPOINTS` =
media + classify (sent by `media_transport.start_media_upstream`, `uses_adapter`: `_attempt`, races balance them,
`target_settings` gives them headers + extra body only), `TOKEN_ENDPOINTS` = text + classify (`_record` estimates prompt
tokens; no completion estimate for classify). Classify is NOT media: `_build_response` handles its JSON like a non-streamed
chat answer (model emulation, usage, `extract_response_text` = the labels as JSON), `CONTENT_ENDPOINTS` includes it
(input / labels stored only with `log_chat_content`, never when `ProxyRequest.store_content` is False). Adapters:
`MediaAdapter` default → `/v1/classify` (`response="json"`, `MAX_CLASSIFY_RESPONSE_BYTES`; Infinity v3, custom),
`VllmAdapter` → `/classify` with `UpstreamCall.root` (base URL without its `/v1`), `TeiAdapter` → `/predict` (batch of
single texts) with `UpstreamCall.map_json(data, headers, ServerLink)` mapping TEI's label/score lists (probs in
`/info` id2label order, cached `LABELS_TTL_SECONDS`, `labels` alongside, usage from `x-compute-tokens`) and
discovery from `/info`. Provider types `tei` / `infinity` (health `/health`). The kiosk drops every non-text
`endpoint` (media and classify) when it hides model names. Tests: `test_classify.py` (fakes: kind `openai` answers
`/classify` vLLM-style, kind `tei`).
**Capabilities** (migration 0017, `BackendServer.capabilities`, `JSON(none_as_null=True)`). **The capability matrix**
`app/db/provider_matrix.py` (`PROVIDER_MATRIX`, one `ProviderSupport` per provider type, each citing its `source` and
`checked` date; it imports nothing from `models`, which asserts every `ProviderType` has a row) is the only place that
says what a provider serves: `allowed` (= `provider_capabilities`, what may be ticked: the software serves it AND RMT
has a transport for it), `default` (= `new_backend_capabilities`, ticked for a new server in the form) and `implicit`
(= `default_capabilities`, what NULL means: chat / completions / embeddings, media providers piper tts, whispercpp
stt, voicebox stt+tts; **never change it for an existing type**, `test_provider_matrix.IMPLICIT_1_2_0`), plus a
`reasons` text per capability it does not allow. `GET /api/admin/backends/providers` (any account, read-only,
`matrix_payload`) serves it; the UI reads it there (`lib/providers.ts` `useProviderMatrix`, one request per page load,
`null` until loaded = nothing refused in the browser) and keeps no copy; its tests start primed from
`frontend/src/test/fixtures/provider-matrix.json`, which `test_the_frontend_test_fixture_is_the_matrix` compares
(`RMT_UPDATE_FIXTURES=1` rewrites it). **Only new saves are validated, and within 1.x the API never refuses what
1.2.0 accepted** (no breaking API changes): `capabilities_problem` (a 422) refuses only what neither `allowed` nor
`provider_matrix.ACCEPTED_IN_1_2_0` accepts (`accepted_capabilities`: 1.2.0 refused media for Anthropic / Gemini and
anything a media server does not do; the `classify` capability and the `tei` / `infinity` types, newer, follow the
matrix only). Anything else the matrix does not offer is saved with a warning: `capability_warnings` (one message per
capability, "... saved because RMT 1.x accepts it, RMT 2.0 will refuse it") goes into the create / update response as
`BackendOut.capability_warnings` (left out when empty, never on GET) and into the log (`rmt.backends`, via
`admin_backends._with_warnings`); CHANGELOG Deprecated says 2.0 refuses it. A GET of any backend posted back as a new
one is accepted (`tests/test_capability_compat.py`, every provider type). Create checks the whole list; an update
checks and warns only about capabilities it *adds* to what the server is sent now
(`kept=effective_capabilities` while the provider stays; a provider change is checked in full), so a stored capability
the matrix no longer offers is kept, read and routed as before, and saved back from the form without a warning
(Backends card: amber "no longer offered" badge, `lib/media.outdatedCapabilities`; BackendModal keeps it tickable with
a "Kept from an earlier setup" note; the form itself offers only `allowed` for new ticks). `supports(cap)`, `effective_capabilities`;
the API stores the list canonical and returns the effective list (`BackendOut.capabilities`,
`validation_alias="effective_capabilities"`). `manual_models` (JSON NULL):
hand-listed names, in `hosts_model` / `model_names`, `/v1/models`, `/api/admin/backends/models/all`, the kiosk's model
sets and the UI pickers (`lib/api.modelNamesOf`). **Engine:** `handle` resolves `capability_of(endpoint)`; an explicit
rule (or route override) whose servers all lack it (`_incapable_targets`; a rule without any server is left to the old
errors) is `400 capability_not_supported` naming capability and servers; a `*` rule that cannot serve it gives way to
the auto-pool (strict mode: the 400); `_restrict_capability` drops an incapable fallback and members;
`_route_primary_fallback` skips an incapable primary straight to `_fallback`; the auto-pool filters candidates (hosted
only by incapable servers → the 400). With NULL capabilities every filter is a no-op for text endpoints (proved by
`tests/test_upgrade_no_regression.py`). RACE_FASTEST + media → `_route_group(balancer=True, race=True)`
(`GROUP_SELECTED.race_as_balance`). **Transport:** `multipart.spool_upload` streams the body into a
`SpooledTemporaryFile` (1 MiB in memory), `413 upload_too_large` above `Settings.max_upload_mb` (`MAX_UPLOAD_MB`, 25;
declared Content-Length first; JSON media bodies: `read_capped` at `Settings.max_json_body_kb` (`MAX_JSON_BODY_KB`, 1024,
`413 body_too_large`), any parse error incl. `RecursionError` → `400 invalid_json`), finds the parts by boundary in `asyncio.to_thread` (≤ 64 parts, 16 KB headers, 64 KB text fields), and
`MultipartUpload.encode(fields)` re-emits it per attempt (replace / drop / add text fields, file contents byte for
byte, positional reads, exact Content-Length). Each encoded body has its own boundary, `"rmt-"` + 32 random hex
(`multipart.new_boundary`), never the client's: `EncodedBody.verify` (called by `media_transport._start` before the
request is built, spool scan in `asyncio.to_thread`, `MultipartUpload._lock` around every seek + read) redraws it
if any part (header, value, file) contains it, `400` after `BOUNDARY_TRIES` (3), and `stream()` refuses an unverified
body; a client's "--boundary" inside a part is plain data to every parser. Part headers
are never forwarded: `_part_headers` rebuilds each from the parsed name / filename plus the part's Content-Type, and
`_refuse_ambiguous` 400s what parsers read differently (repeated Content-Disposition header or parameter, `name*=` /
`filename*=`, control characters, a `"` or `\` in a name or filename, so `_quoted` never writes an escape and raises
`ValueError` if asked to), as does a second `model` field (`tests.fakes.starlette_form` reads an upload by
python-multipart's last-wins rules); an `UploadError` while routing (`verify` finding no free boundary) is finished in `handle` like a `RoutingError` (400, `REQUEST_FAILED`, log row); `route_media` closes
the spool once routing ends. `_attempt` sends media to `media_transport.start_media_upstream` (chat still calls
`start_upstream`, untouched): the provider's `MediaAdapter` (`media_adapters.MEDIA_ADAPTERS`, default OpenAI
passthrough with `model` rewritten) builds an `UpstreamCall`; extra body is merged after the mapping minus
`PROTECTED_BODY_KEYS`; `native_fallback` retries a missing route; `busy_statuses` (Voicebox 202) become a retriable
503; the start returns at the first body byte (timeout switch = time to first byte). `_media_response` /
`_media_stream`: upstream status and Content-Type (handler passes it as a header, so no charset is appended, plus
`X-Content-Type-Options: nosniff`, also on a job's `/content`), bytes
untouched, no model emulation, `STREAM_STARTED` / `STREAM_FINISHED`, `TrackedBody` 499, an upstream break mid-file = one warning +
`MediaStreamAborted` (response ends without its last chunk; `bootstrap.quiet_aborted_media_streams` filters Uvicorn's
"Exception in ASGI application" for it, installed by `create_app`; log row 502), tokens 0 (no estimates, no
`record_ttft`, no `rmt_time_to_first_token_seconds` sample), never any content (`CONTENT_ENDPOINTS` = chat, completions). Adapters (checked against upstream source,
Dec 2026): `piper` speech → `/synthesize` (`text`, `voice` = always the routed upstream model, the client's `voice` ignored so the
model ACL and rules pick the voice; `length_scale = 1/speed`; WAV only:
`wav_only` 400 before sending), voices from `/voices`; `voicebox` OpenAI routes, native `/generate/stream`
(`profile_id` = voice) and `/transcribe` (`format`) on 404/405/501, discovery `/v1/models` ([] on 404); `whispercpp`
`/inference` (`model` dropped, `translate`, `language=auto` unless given), no discovery (manual list); `gemini`
(`GeminiMediaAdapter`): `images.generations` → Google's OpenAI-compatible `/v1beta/openai/images/generations`
(`UpstreamCall.bearer`: that route takes `Authorization: Bearer`, the native API `x-goog-api-key`), `audio.speech` →
native `/v1beta/models/{m}:generateContent` (`responseModalities: ["AUDIO"]`, `prebuiltVoiceConfig.voiceName` from
`gemini_voice`: Gemini voices by name in any case, none / OpenAI voice names → `Kore`, anything else as given) read
with `response="transform"` (JSON read whole up to `max_json_bytes`, `transform(server, data)` → Content-Type + bytes:
L16 wrapped by `wav_file`, a WAV answer passed whole, `pcm` = raw samples; wav / pcm only, no speed), `images.edits`
→ a non-retriable 404 so a rule's fallback / next member answers; `contents` is in `PROTECTED_BODY_KEYS`. Health path
`/health` for all three (`DEFAULT_HEALTH_PATHS`); `discover_backend_models` asks the adapter first. **Video jobs**
(migration 0018, `MediaJob`): `POST /v1/videos` routes like any media request but the adapter reads the job JSON
(`response="json"`), `RoutedResponse.backend_id` / `upstream_model` / `route_id` / `target_slot` (`_attempt(slot=...)`
sets `UpstreamStart.target_slot`: `primary`, `fallback` or `b<backend id>`, as header refs name them; None for the
auto-pool) let the handler store the job (`public_id` `video_` + 32 hex, upstream id, key, user, `anonymous`, the rule
target reference, never a copy of its headers; `expires_at` = +24 h) and rewrite `id`. `GET
/v1/videos/{id}[/content]` (`identify_client`: the key is checked, never counted as a use, so polling spends no
max_uses / rpm; `media_transport.open_job`, `MediaAdapter.job_call`, only `variant` passed on) goes to that
backend with that target's current custom headers (`media_jobs.current_target_settings` →
`target_settings.slot_settings`: none once the rule is deleted, `route_id` SET NULL, or the slot sends to another
server); `may_read`: same key, an admin-owned key, or anonymous for an anonymous job (a deleted
key's jobs: admins only); everyone else and expired jobs get the same 404; model / backend ACL re-checked (403),
disabled server 503, an upstream 3xx 502 (never followed or forwarded). `MediaJobJanitor` (started with the health loop, rebound by `swap_database`) purges every 10 min.
**Events:** `RouterEngine._event` adds `endpoint` to every request event; `KioskPrivacy` drops a media `endpoint`
when models are hidden. **UI:** `lib/media.ts` (capabilities, `capabilitiesForSave` = null while equal to the
provider default, `endpointIcon`), `BackendModal` (the provider fills in the address placeholder, the health path
(locked to the provider default; the lock button unlocks it and sets `health_check_path_custom`, migration 0020, which
`health_worker.health_url` honours for every provider incl. Ollama / Gemini; *Reset to provider default* clears it),
its default capabilities and a hint (`PROVIDER_META.hint`). Two tabs, adding and editing alike (`BACKEND_TABS`:
*Connection*, *Capabilities & models*, only the shown one mounted), one submit button (*Add backend* / *Save changes*;
the guard `test/form-buttons.test.ts` fails on any button that flips its type in place or lacks one in a form);
saving checks both (`tabProblems`: `connectionProblems` / `capabilityTabProblems` as `FormProblem`s whose `field` is
the input's id), opens the first tab with a problem at that field and marks every such tab, live from then on;
`baseUrlPathWarning`). The provider picker is `ProviderPicker` (no Radix Select: a
select-only combobox opening a filter combobox over a grouped listbox, `PROVIDER_GROUPS`, collapsible groups, capability
icons as option descriptions). *Capabilities & models*: Capabilities fieldset, then `BackendModels` (discovered models through
test-config with the form's settings, cached per settings; `discovery_error`; a stored key only for the saved address
and provider) and its *Custom models* rows (`manual_models`)), Backends cards (`capabilityBadges`: none for plain LLM servers), `InFlightStream.endpoint` → icon
on the topology's legs and backend lines (gated by `showModels`), request log badge. Tests: `test_capabilities.py`,
`test_multipart.py`, `test_media_audio.py`, `test_media_adapters.py`, `test_media_images.py`, `test_media_video.py`,
`test_upgrade_no_regression.py` (a real Alembic 0016 database seeded like a 1.1.0 install must route exactly like
`tests/data/upgrade_baseline.json`, recorded on main 934fd37 with `RMT_RECORD_UPGRADE_BASELINE=1`; only additive
`endpoint` / `capabilities` / `manual_models` fields may differ), `src/test/media.test.tsx`.

### Emulated providers (Ollama API, Wyoming)
Settings → *Emulate other providers* (`api/admin_emulations.py`: `GET` / `PUT /api/admin/emulations[/{kind}]`, admin
only; schemas `EmulationOut` / `EmulationUpdate`; `GET /api/admin/emulations/{kind}/visible?user_id=|api_key_id=`
(`EmulationVisibleOut`, read only, nothing counted or remembered about the key): what a client running as that identity
is offered, from the same `access.visible_models` the emulations list with (`PREVIEWS`: Ollama `advertised`, the chat
models as `/api/tags` names them; Wyoming `advertised`, the `stt` models and `tts` voices describe lists), plus
`refused` (`_key_problem`, shared with choosing an acting key); the card's `VisiblePreview` shows it folded and warns
when nothing is offered): RMT answers as an Ollama server (`ollama`, default port 11434) and a Wyoming ASR + TTS
service (`wyoming`, 10300) on ports of its own. **Every emulation is OFF by default**: no `emulation_settings` row
(migration 0022) = `config.config_from_row(kind, None)` = off; an upgraded install opens no
port (`test_emulation_guards`). `services/emulation/`: `config.py` (`EMULATIONS` registry: label, default port, auth
modes (Ollama `api_key` (first-enable default) / `none`, Wyoming `none` only), pydantic options per kind with `extra=
"forbid"`; `check_config` / `check_cidrs` / `check_bind_host` raise `SettingsProblem(field, message)` → FastAPI-style
422 `detail` list; enabling with `none` needs a non-empty allow-list that as a whole does not admit every IPv4 or IPv6 address
(`covers_everyone`: collapsed per family, so `0.0.0.0/1` + `128.0.0.0/1` is `/0`; also checked at apply; the frontend's
`coversEveryone` runs the same cases, `backend/tests/data/allow_list_everyone.json`) **and** an acting identity; a port of
RMT's own or another enabled emulation's on an overlapping address is refused; the PUT merges `options` over the
stored ones), `manager.py` (`EmulationManager`, `app.state.emulations`, created in `bootstrap.start_services` (whose
`start()` is wrapped: an emulation never stops RMT starting) after
the router engine and stopped first in `stop_services`; `reconcile()` under a lock, skipped when no row's `revision`
(raised by one in SQL on each PUT) changed: disabled → stop, enabled and (not
running or address changed) → `apply_problem` (a port of RMT's own per the settings now, e.g. TLS turned on moved the
admin port to 8443: status error, the listener stopped, nothing bound) → bind the new socket first (`listeners.bind_socket`; RMT binds itself because uvicorn
would `sys.exit(1)` on `EADDRINUSE`), then stop the old listener; same address → `server.configure(config)` live;
bind errors become a status (`listeners.bind_error`: in use / below 1024 / not an address here) retried by the 30 s
poll (`_poll`, not started under `disable_health_loop`); a save calls `notify_changed()` → reconcile + bus event
`EMULATIONS_CHANGED`; `_listen` reconciles on other replicas' saves and stores their `EMULATION_STATUS` reports for
`STATUS_TTL_SECONDS` (90); `rejected(code=)` records `last_rejected` (`ip` as the allow-list compares it, `reason`,
`code` `not_allowed` / `busy`: the card's *Allow this address* is offered for `not_allowed` only), logs once per IP per
minute, counts `rmt_emulation_rejected_total`; `refused_request()` records a refused Ollama request the same way with
its HTTP `status` (`OllamaApi.identity`: every `EmulationRefused`, its admin-facing `detail`; `model_for`:
`model_not_permitted`; `pull`: `model_not_offered`), never a key and never counted in the metric; `ADMIN_ONLY_EVENTS`
are hidden by `ws.event_visible` from standard accounts and never sent by the kiosk stream), `listeners.py`
(`HttpServer`: a uvicorn server of its own via `Server._serve(sockets=)`,
lifespan off, `log_config=None`, no `limit_concurrency` (uvicorn counts idle sockets against it), 16 KiB head, no
`server` header, `http=gated_protocol(server)`: an h11 protocol answering a peer outside the allow-list a fixed 403 and
one over `HttpServer.admit`'s caps (`max_connections` open in total, `max_connections_per_address`) a fixed 503 in
`connection_made`, nothing parsed, and closing a connection without a whole request head after
`HEAD_TIMEOUT_SECONDS` (10 s; re-armed when the next request starts); `ollama_api.build_app` checks the key from the
headers (`reads_body=True` routes, `request.state.identity`, nothing counted) before a body is read; `TcpServer`:
`asyncio.start_server(limit=16 KiB)`, the allow-list and the connection cap at accept (one error event, then close,
nothing read)), `access.py` (`identity_for(state, config, token, client_ip, count_use)`: a sent Bearer key →
`v1_proxy.check_key`; `api_key` mode without one → 401; else the acting identity reloaded per request: key by id →
`check_key`, user → active + `enforce_user_quotas`; the row must match `acting_ref` (`identity_ref`: kind, id,
`created_at` in UTC µs; SQLite reuses ids); `acting_kind` set with its id NULL (deleted, FK SET NULL) or no ref →
refused, never anonymous; `recheck()` = same row (ref) + validity + `enforce_token_quotas` only, nothing counted;
`_set_acting` refuses paused / expired / owner-disabled keys; a refusal of the acting identity reaches the client as
`ANONYMOUS_REFUSALS[code]` (status, code, Retry-After kept; /v1's texts name the user) and the card as the original;
an emulation log line names a key or user only as `log_ref()` ("key #3" / "user #7") with the reason code, never a
name, a key or another field of the row (CodeQL py/clear-text-logging; `test_emulation_guards.LogFlow` follows log
arguments through helpers, local names and logging parameters); Ollama's `_who()` names it for the card only;
refusals are `EmulationRefused(status, message, code, retry_after, detail, ref)`). Only the TCP peer counts (never `X-Forwarded-For`, the k8s
ConfigMap trusts `*`). Requests are normal `ProxyRequest`s through `RouterEngine.handle` with `source` set; the engine
fields added for this are all unset for /v1 (upgrade baseline unchanged): `source` (on events via `tags`, only when
set, and `RequestLog.source`), `thinking` (`target_settings.resolve(client_thinking=)`: a target's thinking setting wins
in either mode; else `UpstreamOverrides(client_thinking=True)`: an "off" goes only to a model on the translators'
allow-lists (`_ANTHROPIC_DISABLE` / Sonnet 5.5 `between_tools`, `_OPENAI_OFF`, `_gemini_takes_off`; template
providers and Ollama always), never to Opus 5.5 / Fable / gpt-4o / Gemini 2.5 Pro / unknown models), `soft_params` (dropped per `UNSUPPORTED_PARAMS` on the attempt's copy),
`affinity` (`Affinity(route_id, slot, backend_id)` tried first in `_route_primary_fallback` / `_route_group` /
`_route_auto_pool`, then the normal order without retrying it (`ctx.fallback_tried`); `ROUTE_DECISION.affinity`;
`RoutedResponse.affinity` "hit"/"miss"; media streaming responses now carry `backend_id` / `route_id` / `target_slot`),
`session` (`RequestSession`: `_record` builds the row dict and hands it to the session instead of `write_log`).
`list_public_models(allowed, capabilities=)` adds per-name `capabilities` (a rule taking the type and a capable target,
or capable hosting servers outside strict mode). **Ollama** (`ollama_api.py` Starlette app + `ollama_codec.py` pure,
Ollama v0.40.24, ollama-python 0.6.2): `/api/tags` lists `codec.listed_name` (untagged → `name:latest`, Home
Assistant's `config_flow.py` compares exactly and else pulls); `resolve_model` maps `name:latest` ⇄ `name` for every
endpoint; chat / generate (raw or suffix → completions) / embed / embeddings; `NdjsonWriter` turns the SSE answer into
Ollama NDJSON (tool calls complete in a `done: false` line, final metrics line, mid-stream error = one error line);
pull of a visible model = Ollama's "already present" lines, else 501; push / create / copy / delete / blobs 501;
`v1_proxy._route_while_connected(request, proxy_request, engine)` (499 on hang-up). **Wyoming** (`wyoming_server.py`,
`wyoming_codec.py`, `pcm.py`; in-house, the `wyoming` library's reads are unbounded): `read_event` is the only reader
(header ≤ 16 KiB, data ≤ 64 KiB, payload ≤ 1 MiB; a static test keeps it so), a reader task feeds `EventQueue` (≤ `QUEUE_BYTES` 2 MiB and 256 events: when full it stops reading, TCP backpressure;
event types outside `HANDLED_EVENTS` are dropped as read),
`wait_event` / `clock` are module level so tests can stand in a clock; idle timeout `idle_timeout_s`, inside a session
`session_idle_timeout_s`, total `max_connection_s`; `route()` cancels routing when the peer closes. STT: PCM capped
(`max_audio_seconds`, `MAX_UPLOAD_MB`) → `wav_file` → `multipart.upload_from_bytes` → `audio.transcriptions`. TTS:
`audio.speech` with `response_format: wav` → `WavReader` (compressed answers refused via `refuse_compressed`) → audio
events. Sessions (`synthesize-start`..`-stop`): `identity(count_use=True)` once, `recheck` per sentence,
`SentenceBuffer` cuts, sentence caps, affinity from sentence 1, `PcmConverter` to the first format (in a thread),
`finish_session` writes one row (`detail` = `{kind: "tts_session", count, failures, segments, stopped?}`, never text;
200 only from `stop_session`, 499 when the client left, else the stop's status). `Connection.run` ends every way with
an `error` event when the client is still there: `Stop` (its code), `ClientGone` (`send()` maps ConnectionError /
drain timeout to it; an INFO line, no traceback), any other exception (`internal_error`, one `log.exception`), RMT's own cancellation (`TcpServer.cut_reason`:
`access_removed` → 403 `forbidden`, `shutting_down` → 503 `unavailable`; `uncancel()`, a 2 s farewell write). An
allow-list change closes refused HTTP peers' transports too, a running stream included (`HttpServer.configure`).
Float WAV: `valid()` on its format, NaN = silence, ±inf clamped (`pcm.float32_to_s16`).
`describe` lists `stt` / `tts` models the identity may use (cached 5 s). Dev-only test clients: `ollama==0.6.2`,
`wyoming==1.11.0` (Home Assistant's pins). UI: `components/EmulationSection.tsx` (cards, `lib/emulation.ts`
`emulationProblems` / `exposureLines` (incl. the Docker userland-proxy / rootless gateway-IP note; the admin warning is
`actingWarning` of the draft's choice: an admin user or a key an admin owns, never the saved `acting_unrestricted`) / `statusSummary` /
`speakerWarnings`), logs *via Ollama/Wyoming* badge + Source filter (`v1` = `source IS NULL`) + `SpeechSessionTable` (a `STOPPED` sentence
for every `wyoming_server.STOP_CODES` entry; guarded both ways: `test_emulation_guards.py`, `src/test/logs-page.test.tsx`), topology `backend-source-*`
chip, activity feed only for `EMULATION_STATUS` with `changed: true`. Guide: `docs/HOME_ASSISTANT.md`.

### State shared via `app.state`
`settings`, `db` (engine + session factory), `secret` (the application secret: JWTs, setup code), `secret_box` (Fernet),
`login_limiter` / `kiosk_limiter` (`auth.LoginRateLimiter`), `hardware` (`services/hardware.HardwareMonitor`), `gateway` (`GatewayRuntime`, in-memory mirror of
the single `gateway_settings` row, updated by the settings API), `gateway_slug`, `router_engine`, `health_worker`,
`wol_service`, `event_bus`, `metrics`, `api_key_limiter`, `media_jobs` (`MediaJobJanitor`), `emulations`
(`EmulationManager`).

### Auth & RBAC
Session cookie JWT (`deps.get_current_user`). `require_user` (any active account), `require_admin` (role admin),
`require_permission("can_manage_routes" | "can_manage_backends")`. Standard users: `/api/admin/keys|logs|stats` are
scoped to their `user_id`; `/api/admin/backends` lists only `allowed_backends`; the topology WebSocket forwards only
events tagged with their `user_id` plus status of permitted servers (`ws.event_visible`). The frontend mirrors this
with `isAdmin/canManage*` helpers, `LockedOverlay` / `LockedBadge` ("Contact admin to request access") and admin-only
routes `/users` and `/settings`.

**Sessions end server side.** The JWT carries `sep` = `User.session_epoch` (migration 0014) and `deps._user_from_token`
rejects it once the epoch moved on (no claim = 0, so pre-0014 cookies survive an upgrade). `User.end_sessions()` moves
it: logout (every device, copied cookies too), the account's own password change (every other session;
`set_session_cookie` re-issues this browser's cookie), an admin's password reset (all of them; an admin resetting
their own keeps this browser) and deactivation (re-enabling does not revive them). **One account per token:** the JWT
carries `ref` = `models.identity_ref("user", user)` (id + `created_at` in UTC µs, as read back from the database:
`set_session_cookie` callers pass a row loaded or refreshed from it) and `deps._issued_to` accepts it only for that
row, so a cookie of a deleted account never signs in as the account that gets its id (SQLite reuses ids); a token
without `ref` (released versions, at most `JWT_EXPIRE_MINUTES` old) needs `iat` >= the account's `created_at` second
(every release set `iat`; none means refused). `users.created_at` is NOT NULL on every path since 1.0.0
(`test_session_identity.test_users_created_at_is_not_null_on_every_path`). An open topology socket re-checks its
token at every heartbeat (`ws.events_websocket`, `deps.websocket_user(websocket, token)`): it closes with 1008 when
the account is gone, deactivated or signed out, and otherwise refreshes `user` (role, server list). **Login limits:** `LoginRateLimiter.acquire(ip)` counts the attempt and checks the budget
(`LOGIN_MAX_FAILURES_PER_MINUTE`, 5) in one synchronous step **before** the password is verified, `reset` on success;
login and kiosk have one limiter each. Argon2 runs only through `security.hash_password_async` /
`verify_password_async` on `_argon2_pool` (`ARGON2_WORKERS` = 2 threads), never on the loop both listeners share;
`verify_password_async(password, None)` checks a decoy hash, so an unknown username costs as long as a wrong password.
**First run:** while no account exists, `/api/auth/setup` and `/api/auth/setup/test-db` answer 403 without the
`X-RMT-Setup-Code` header (`auth._require_setup_code`; the 409 "already set up" comes first). The code is
`security.setup_code(app.state.secret)` (HMAC, 16 base32 characters, the same on every replica and restart), logged
by `main.announce_setup_code` at start-up; the Setup page asks for it, tests send `conftest.wizard_headers(app)`.
**Key ceilings:** what an admin sets on a key owned by another account is recorded in `ApiKey.admin_limits`
(migration 0015, `admin_keys._bind_admin_limits`) and binds the owner: `_loosens_admin_limits` answers 403 to raising,
clearing or extending it, and only an admin re-enables a key an admin paused (`lib/api.adminKeyLock` greys the UI).
Keys no admin touched stay the owner's. **Stored upstream secrets** go only where they were saved for:
`update_backend` drops the stored key when `base_url` / `provider_type` changes and the webhook token when
`wol_webhook_url` changes, unless the request brings a new one (`BackendModal.droppedSecrets` warns before saving);
`test-config` checks the caller's backend ACL and reuses a stored key only for the unchanged address and provider.
**Start-up secrets:** `Settings` refuses an `RMT_SECRET_KEY` under 32 characters, an `RMT_ADMIN_PASSWORD` under 8 and
the templates' example values; `__main__` exits naming the variable, never its value.
**Ids of deleted rows.** SQLite gives the highest deleted id to the next row (no `AUTOINCREMENT`, deliberately: see
docs/ARCHITECTURE.md §3.3), so no id may outlive its row. `app/db/references.py` registers every JSON list of row ids
(`ID_LISTS`: `users.allowed_backends`, `api_keys.allowed_backends`, `api_keys.admin_limits["allowed_backends"]`,
`gateway_settings.kiosk_shown_users` / `kiosk_hidden_keys`, each matched the way its reader matches: `acl_allows`'
`str(v) == str(id)`, `KioskPrivacy`'s `int(v)`) and says why every other JSON column holds none (`NOT_ID_JSON`);
`tests/test_stale_id_references.py` fails on an unclassified JSON column, an `*_id` column without a foreign key and
a delete handler that does not `references.release` before `session.delete` inside `references.turn(session)`.
Deleting a user (with the ids of the keys that cascade), a key or a server releases its ids in the delete's
transaction; saves of those lists drop ids that name nothing (`keep_existing`: a stale form never writes one back; a
key owner's deleted server is dropped before `_loosens_admin_limits`); every start runs `prune_dangling`
(`Database.init_schema`, after `sync_schema`, own session; a valid database is not written). All of them run in
`references.turn`: the in-process `WRITES` lock plus the gateway settings row FOR UPDATE (`lock_gateway_row`, which
`admin_routes._lock_rules` uses too). Outside the database: `delete_user` forgets the limiter buckets `user:<id>` and
`key:<id>` of its keys, `delete_backend` the server's TTFT average (`BackendLoad.forget_ttft`), and an open kiosk
socket rebuilds `KioskPrivacy` at every heartbeat.

### Kiosk display
`/kioskTopology` (`pages/KioskTopology.tsx`, a top-level route outside `RequireAuth`) is OFF by default
(`GatewaySettings.kiosk_enabled`; off = locked screen, and the header's TV icon is hidden). It is unlocked with the
10-digit passcode only (`POST /api/admin/gateway/kiosk-passcode` returns it once and stores only its Argon2 hash;
`POST /api/auth/kiosk-login`, rate limited per IP, accepts exactly 10 digits, nothing normalised). There is **no
passcode-less path**: the old admin "Enter Kiosk Lock" (`/api/auth/kiosk-lock`) was removed, and without a stored
passcode hash no kiosk token is valid. **Strict isolation:** an admin cookie never unlocks the kiosk; `_token_valid`
treats a request or socket that also carries the admin session cookie as locked, and an admin login / setup
(`auth.set_session_cookie`) deletes `<cookie_name>_kiosk`, so a signed-in admin always gets the keypad. Kiosk login **deletes the admin session cookie** and sets `<cookie_name>_kiosk`, a
JWT of type `kiosk` (with `exp`) that `decode_session_token` rejects and that carries `pcv` (hash of the passcode
hash): a new passcode or switching the kiosk off ends every kiosk session. The page checks `/api/kiosk/status` on
mount and shows the keypad unless the server says the token is valid; when the live socket drops it re-checks at once. The kiosk token is accepted only by `app/api/kiosk.py`:
`GET /api/kiosk/topology` (snapshot + stats) and the WebSocket `/api/kiosk/topology/stream`; `KioskPrivacy` strips
users not in `GatewaySettings.kiosk_shown_users` ("Show Specific Users on Kiosk": ticked = shown, so new accounts
stay hidden until ticked; migration 0010 filled it from the old `kiosk_hidden_users`, which is no longer read),
hidden keys (and model names, plus `applied_params` / `applied_headers`, a media leg's `endpoint` and an emulated
request's `source`, when `kiosk_show_models` is off, MAC addresses always) server side. The
privacy switches live only in Settings → Kiosk Display Mode (users on, keys hidden by default). "Lock / Exit
Kiosk" calls `/api/auth/kiosk-logout` and goes to `/login` (back to the keypad inside a frame: only the kiosk may be
embedded, see §6.3 **Web UI headers**). Every control and the cursor are hidden until the
mouse moves and fade out `KIOSK_IDLE_MS` (5 s) later. `GET /api/kiosk/status` is public (enabled / unlocked only).

### Frontend realtime
`useRealtimeEvents` owns a WebSocket and a `useReducer` over `lib/events.ts`; a dropped socket is retried after
`RECONNECT_BASE_MS` (500 ms), doubling per failure, never later than `RECONNECT_MAX_MS` (5 s; it was 15 s, which
left the graph empty that long). A socket closed before it ever opened calls `onHandshakeFailed`: the browser hides the
handshake status, so `RealtimeProvider` re-checks `/api/auth/me` and a 401 (session ended in another tab, expired,
account deactivated) sends the page to `/login` instead of retrying a 403 forever. `tests/test_ws_handshake.py`
makes the handshake through real Uvicorn listeners (HTTP and self-signed HTTPS), which TestClient skips.
**Servers never wait for the socket:** the dashboard (`useTopologyData.refresh`,
`api.backends.list()`) and the kiosk (`KioskDisplay.load`, `/api/kiosk/topology` `backends`) dispatch
`{type: "backends"}` (`events.backendLive` maps both shapes), which adds the servers the socket has not named yet;
what the socket reported wins, and a SNAPSHOT still replaces the whole map. In-flight streams are keyed by
`request_id` from `STREAM_STARTED` to `STREAM_FINISHED`; their edges have `until: Infinity` and are removed by the
reducer in the same step that handles `STREAM_FINISHED` / completion / failure (`releasePath`: no tail, no waiting
for a tick). Release is kind-agnostic: every glow on the request's path (stream, race, winner, cancelled, fallback,
wake) goes dark at once, for every server in `InFlightStream.touched` (asked, raced, fallen back to), unless another
in-flight request still uses that wire. TTLs only decay signals that belong to no tracked request. `Dashboard` seeds all-time totals from `/api/admin/stats` via `dispatch({type: "seed"})`.
In-flight entries start at `REQUEST_STARTED` (`phase: "request"`), get their server(s) from `ROUTE_DECISION` and
switch to `phase: "response"` at `STREAM_STARTED`; they are dropped on completion, failure or socket disconnect.
Ghosts are pruned too: every event refreshes `lastActivity`; `pruneGhosts` (each tick) drops request-phase entries
silent for `GHOST_MS` (90 s) and streams silent for 10 min. A request held at the gateway for a free slot
(`REQUEST_QUEUED`) gets `InFlightStream.queuedAt` (its server; cleared by `ROUTE_DECISION`): the gateway card's footer
says `⏳ N waiting for a slot` (`heldAtGateway`), its server card shows a yellow `N queued` badge, and the backend
tracker never ages it out (`_Entry.queued`). **Queued requests** (waiting in a busy upstream's queue)
publish nothing while they wait, so both topology sockets send a HEARTBEAT at least every 20 s (also while other
events flow, `ws.Heartbeat`) carrying `in_flight_ids` (`InFlightRequests.ids()`, filtered like the snapshot) and
`events.keepAlive` refreshes every listed entry (unlisted ones are never dropped by it: the list is per replica);
the backend tracker's `REQUEST_TTL_SECONDS` is 600 s, like streams; `syncOpenStreams` (HEARTBEAT, SNAPSHOT, stats seed)
never shows more streaming entries than the gateway's `active_connections` (entries younger than 5 s excepted).
Arm labels are **cable tags** (`CableTag`, `g.cable-tag`): physical clip-on markers, one per drawn lane, drawn as
SVG inside the arm edge itself (no HTML box, no `EdgeLabelRenderer`), so the whole tag bends with the arc. Each part
is a dash (`segmentDash`, `stroke-dasharray`) of a clone of that lane's own curve: outline, opaque sleeve (#0b1120
dark / #f8fafc light, `.cable-tag-sleeve`) hiding the wire, two #1e293b zip-tie clips, a plate in the wire colour
(yellow `#facc15` queued request, emerald response, amber fallback); the text is a `<textPath>` on the lane's `<path id>` (request
leg `id`, response leg `${id}-response`; a wire running right ➔ left gets a hidden reversed twin `${id}-tag` so the
text stays upright). `cableTagGeometry` centres the tag on the arc length of B(t) (`cubicLength`; every lane at the
apex, t = `TAG_APEX_T` = 0.5, where lanes are farthest apart; no stagger: towards the nodes lanes pinch to < 64px), `cableTagText` sizes it from the monospace 20px text (`TAG_CHAR_WIDTH` 12, `TAG_INSET` 24; 40px sleeve, 42px outline) and cuts the
model name with "…" to fit the gap; `cableTagPlacement` still gives the point, the upright tangent angle and the
travel arrow. `events.capLanes(arms, max)` draws at most `max` lanes per hop ("Max Connection Visuals",
`GatewaySettings.topology_max_lanes`, 1–20, default `MAX_LANES_PER_HOP` = 5, migration 0010; a slider in Settings →
Kiosk Display Mode; the dashboard reads it from `/api/admin/gateway`, the kiosk from `max_lanes` in its snapshot,
both pass it as `TopologyGraph`'s `maxLanes`); the outermost tag gets `+N more`. There is no grouped badge. Timers tick every `TICK_MS` (100 ms; an idle state skips re-renders) and
`formatElapsed` shows hundredths below 10 s, tenths from 10 s (`12.4s`), minutes from 60 s; backend cards list at
most `BACKEND_REQUESTS_SHOWN` (3) in-flight requests, one truncated line each, then `+N more`, so a busy card keeps a
bounded height (`ROW_BACKEND` = `BACKEND_CARD_HEIGHT` 520 + 40px apart); the Models list shows at most `BACKEND_MODELS_SHOWN` (4) single-line chips
(busy models first), then one static `+N more` chip, even while more models are answering. Neither the kiosk nor the dashboard caps the in-flight map itself: every
request is tracked, and only `capLanes` limits the curves per hop. **Late joiners:** `RouterEngine._publish` feeds
every engine event to `services/in_flight.InFlightRequests` (REQUEST_STARTED opens an entry, STREAM_FINISHED /
REQUEST_COMPLETED / REQUEST_FAILED close it, the UI's ghost ages prune it; per replica). Both topology sockets
(`/api/ws/events`, filtered by `event_visible`; `/api/kiosk/topology/stream`, through `KioskPrivacy`) send it as
SNAPSHOT `in_flight` (`request_id`, `age_ms`, `events`) and `events.replayInFlight` replays it through the reducer,
so a screen opened mid-request draws it at once with the right timer. The hook ignores frames and closes of a socket it already replaced (a late `disconnected` would wipe that replay) and sends `"snapshot"` (both sockets answer it) when no SNAPSHOT arrived within 1 s of opening. With `kiosk` the topology zooms
on the wheel and pans on drag; the kiosk has no `<Controls/>` buttons. **Auto-Fit to Screen**
(`GatewaySettings.kiosk_auto_fit`, default on, migration 0009, sent to the kiosk as `auto_fit`, `autoFit` prop; its
"Show Cable Labels on Kiosk" sibling `kiosk_show_tags` arrives as `show_tags`, and "Show Hardware Metrics on Kiosk"
`kiosk_show_hardware` (default off, migration 0012) as `show_hardware`)
keeps the kiosk's camera following everything that has to be framed (see **Camera** below) and adds a forced re-frame every
`KIOSK_REFIT_EVERY_MS` (10 s, skipped for `KIOSK_REFIT_IDLE_MS` after a zoom / pan / drag by hand); off = only the
first fit and resizes. **Camera** (both views, `TopologyCanvas`): the single owner of the viewport is
`useReactFlow().fitBounds(frame, { padding: fitPadding(kiosk, canvasHeight), duration, ease: CAMERA_EASE })`: the
dashboard (nothing lies over its canvas) `FIT_BOUNDS.padding` (0.18) all round; the kiosk 0.18 at the sides and
**safe zones in screen px** above and below (`KIOSK_SAFE_ZONE`: 130 for the clock and the toolbar, 150 for the live
stats bar, each at most `SAFE_ZONE_MAX_SHARE` (20%) of the canvas height), so no card, arc or tag slides under the
overlays at any zoom. They are padding, never a buffer in `frameBounds`: graph units shrink with the zoom (a tall
graph on a 720p wall slid back under them), and the frame stays the exact content. React Flow 12.12 applies per-side
px padding (`getViewportForBounds`) though `FitBoundsOptions.padding` is still typed `number` (one cast). There is no
`fitView` prop and no `fitView` call (React Flow's bounds skip unmeasured nodes and know nothing of the arms). `frame` =
`layoutFrame(layoutNodes, nodes, sizes, arms, draggedRef)` → `frameBounds`: positions from **this render's layout**
(dragged nodes where they were dropped), the same render the arms come from; only the measured size is read from the
`useNodesState` nodes, which are merged one commit later (framing their positions fitted a first burst's arcs around
the previous layout, e.g. the gateway before its shift, and the camera moved twice). It is
checked with `isValidRect` (finite, width and height > 0); the camera also needs a canvas with a size. It fits one
animation frame later (React Flow's own `ResizeObserver` has stored the canvas size by then) and never twice for the
same target (`frameKey`, the frame in whole pixels, plus the canvas size): the 100 ms tick rebuilds identical nodes, and
restarting a move every tick froze the camera. All camera state lives in refs (no `useState`: the camera never
re-renders anything). Triggers: the first fit is instant (`duration: 0`); a `ResizeObserver` on the container, created
once per mount (its effect has no dependencies; `fitBounds` is read through `fitBoundsRef`) and disconnected on
unmount, refits at once (`duration: 0`, always, also while held) when the reported size in whole pixels changed
(`canvasSize`; the same size schedules nothing), so the graph follows the window and
fullscreen; a changed `frameKey` (cards added / grown, gateway shift, column stretch, arms drawn) moves there over
`FIT_BOUNDS.duration` (800 ms) with `CAMERA_EASE` (ease-out cubic: React Flow's default ease-in-out starts at rest,
so a retargeted move crept along at < 1% per frame), unless a zoom / pan (`onMoveStart` with an event), a node drag or the
Controls' zoom buttons happened within `KIOSK_REFIT_IDLE_MS` (20 s; the dashboard too). The dashboard's Controls hide
React Flow's fit button and show their own "Fit view" `ControlButton` (forced fit, ends the hold). Zoom range
`MIN_ZOOM` (0.05) to 2.5 (kiosk) / 2 (dashboard) in both views, so every server always fits. `TopologyGraph` has a single client column, so no wire ever crosses another: with "Show API Keys" and/or "Show
Users" on it is the **User & Keys column** (`UserKeysNode`: one card per user with their keys as chips inside, the
key carrying a request highlighted `in use` and sorted first, `+N more` beyond `KEYS_COLLAPSED`; keys without an
owner share an "Unassigned keys" card), otherwise the aggregated ingress node. **"Anonymous clients"** is a permanent
card in both layouts (also at 0 requests and next to signed-in users; hidden only by the admin's user filter); its
count is the `anonymousRequests` bucket, seeded from `requests_anonymous` and never taken from a named user. Cards
are stacked by `userCardHeight` so long key lists never overlap. Chain: card ➔ gateway ➔ server. On top of the dim base edges, `requestArms()` yields **one arm per in-flight
request and hop** ("Slenderman arms"): the request arc always bows **up**, the response arc (emerald, chevrons
moving left) always **down**, each by `armLiftFor(lane, showTags)`: with cable tags shown 46px + 64px per concurrent
request (`ARM_TAG_BASE_LIFT` / `ARM_TAG_LANE_STEP`: a 42px tag outline plus ~22px air), with them hidden `armLift(lane)` = 28px +
28px per request (flat, dense arcs for the tightly packed rows). The kiosk passes `compact`
(`armLiftFor(index, showTags, lanes, true)`): a hop's drawn **bare** lanes share `KIOSK_STACK_BUDGET` (130px),
never closer than `KIOSK_MIN_LANE_STEP` (10). Tagged lanes are **never** compressed (squeezed tags overlapped): they
keep `ARM_TAG_LANE_STEP` and the kiosk fit zooms out instead. **Rebalancing:** the
layout `useMemo` computes the arms first (they need only node ids), then `balanceLayout(hops, frame)` →
`{ gatewayDy, clientShiftX, backendShiftX }`. **Bounded stretch:** the client and server columns slide outward
(whole columns, cards left by `clientShiftX` ≤ 0, servers right by `backendShiftX` ≥ 0) by `HOP_STRETCH_PER_LANE`
(120) per request beyond the first on their side's busiest hop, capped at `MAX_HOP_STRETCH` (1500 per side, reached at
14 requests, enough to fill a 32:9 ultrawide); one request moves nothing. `HopLoad.requests` is `RequestArm.count`, every request on the hop, the
"+N more" beyond the drawn lanes included, so the spread does not depend on Max Connection Visuals. The gateway's x
never changes, so each hop widens on its own side. The camera frames the spread (`frameBounds` follows the nodes'
real x), so it fills a widescreen canvas instead of cropping; the cap only keeps it bounded. The gateway moves vertically (`GATEWAY_SHIFT_STEP` 20, never out of the columns' span) to the shift where
columns + arcs are shortest over the **widened** hops (each apex follows it by half, so a queued stack pushes it away
from the overhang; a tagged sloped hop's slant is counted too, but on the ≥ 1000px hops leveling rarely wins). A dragged gateway gets `gatewayDy` 0 but the columns still slide. Idle = the plain `COL` layout. Nodes dragged by hand stay put
(`mergeTopologyNodes`) and are measured where they were dropped (`draggedRef`, `onNodeDragStop`); a dragged gateway
never shifts. **Framing:** `frameBounds(ids, rectOf, arms)` spans horizontally the nodes' actual laid-out x (slid-out columns and
dragged nodes included, no static `COL` span), every `backend-*` card at least to `x + BACKEND_CARD_WIDTH` so a server's
right edge is never cropped, and vertically every node's full rect (size = max of React
Flow's measurement and the laid-out card size the layout memo returns as `sizes`, so a card just added, grown or moved
by `gatewayDy` is never framed at height 0) ∪ `armExtents` (request arcs and their tags above, response arcs + tags
below); rects with a NaN / Infinity / negative field are ignored, `null` when nothing valid remains. Only a real drag
pins: `nodeDragThreshold` = `DRAG_PIN_DISTANCE` (8px), and a node dropped within 8px of its laid-out spot
(`isRealDrag`) is unpinned and follows the layout again. A changed balance changes the frame, so the camera follows
it (see **Camera**). Shifts are not CSS-animated: React Flow redraws wires from node positions at once, so a
transform transition would detach them. The Dashboard's **"Show Cable Labels"** switch
(`usePersistedToggle("rmt-topology-tags", true)`, `TopologyGraph` prop `showTags`, default on; the kiosk follows **"Show Cable Labels on Kiosk"**,
`GatewaySettings.kiosk_show_tags`, default **off**, migration 0011, sent to the kiosk as `show_tags`)
drives both: off = no `CableTag` at all, bare wires on the tight lanes. A request without its first token is **queued**: a dashed yellow wire with slow chevrons and a yellow
tag `⏳ <elapsed> · Queued · <model>` while it sits at the gateway (only the client ➔ gateway arm exists), then
`⏳ <elapsed> · <model>` on client ➔ gateway ➔ server once `ROUTE_DECISION` names its server (`routed`); backend cards
list it as a yellow `⏳` line and user cards show an `N queued` chip. Once it streams, its request leg is a faint slate
trace. Arc geometry (`armPath` builds the Bézier and the arrowhead angles: the request arrowhead sits on the receiving node, the
response arrowhead on the client side; its handles reach `ARM_HANDLE_REACH` (⅓) of the gap, so the apex is only 1.5× as
steep as the chord (½ made it 2×) and `apexSlant` lifts sloped tagged lanes less; the apex height itself is always the
offset); labels are the cable tags above (z-index above the wires), lanes ≥ 64px
apart at the apex while tags are shown (every tag sits at that apex, so they stack 64px apart), single line and capped to the gap between
the two nodes. **Jumbo TV layout**: cards User & Keys / ingress / client 400px, gateway 450px (`GATEWAY_CARD_WIDTH`),
backends 500px (`BACKEND_CARD_WIDTH`); titles `text-3xl`, stat values `text-4xl` (`formatCompact`, e.g. `1.2M`, full
number in the tooltip), chips, request lines, badges and sublabels `text-xl`, section labels `text-lg`. Columns
(`COL` 40 / 1440 / 2890, the idle positions; under load the outer two slide out, see **Rebalancing**; the gateway's x is computed as the exact centre between the other two columns) leave 1000px per hop, so the resting graph already suits 16:9 to 32:9 walls
(on 16:9 with up to three servers the fit is width-bound) and the arcs stay flat. Rows are packed tight (`ROW_CLIENT` 120, `CARD_GAP` 40,
`ROW_BACKEND` 560; gateway and backend cards centred by `GATEWAY_CARD_HEIGHT` / `BACKEND_CARD_HEIGHT`): arcs run in
the gaps between columns, never across rows, so a small bounding box keeps the camera zoomed in. Remapped models are always written
`bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)`: `modelLabel(requested, upstream, server)` for plain text,
`components/ModelRemap.tsx` for chips and table cells (Topology, Request Logs, Backends, Test Request block).
Every client node needs a target handle or React Flow silently drops edges into it.

**Hardware metrics.** `services/hardware.HardwareMonitor` reads the gateway host's CPU and memory with psutil on demand
(cached `SAMPLE_TTL_SECONDS`, 1 s; no background loop; used memory = total - available). Both topology sockets send
it per socket, never over the event bus (each replica measures its own machine): SNAPSHOT `hardware` and a `HARDWARE`
frame every `HARDWARE_SECONDS` (2 s); the kiosk only while `kiosk_show_hardware` is on (re-read at each heartbeat).
`events.hardwareOf` keeps the latest reading in `RealtimeState.hardware` (null after a disconnect; `HARDWARE` is a
silent event, never in the activity feed). The Dashboard's **"Show Hardware Metrics"** switch
(`usePersistedToggle("rmt-topology-hardware", true)`) and the kiosk's `show_hardware` drive `TopologyGraph`'s
`showHardware` / `hardware`: CPU and memory meters (`HardwareMeters`: a fourth row of the stats' 2-column grid, each
tile boxed and sized like `Stat` plus a usage bar and a detail line, tinted by `utils.usageTone`: emerald < 70 %,
amber, red ≥ 90 %) under the gateway card's stats, whose height becomes `gatewayCardHeight(showHardware)`; the kiosk
also shows `CPU n% · MEM n%` under its clock (`KioskHardware`). Tests replace psutil with `conftest.FakePsutil`.

`/kioskTopology` renders the same graph full screen from its own read-only data (see **Kiosk display**); the
dashboard loads its data in `hooks/useTopologyData.ts`. `PublicOnly` honours `state.from` after a login.

**Themes.** `lib/theme.ts` sets `dark` / `light` classes and `data-theme` on `<html>`; both graphs pass
`useAppTheme()` to React Flow as `colorMode` (never `"system"`: that followed the OS and put dark node cards with
inherited dark text on a light page). Light mode uses slate tokens in `index.css` (#f8fafc page and canvas with
#cbd5e1 dots, #ffffff cards, #e2e8f0 borders, #0f172a / #475569 text); accent text uses the `-600` shade with the
light shade behind `dark:`.

**Never hand React Flow brand-new node objects on every render.** A node without `measured` is hidden until it is
re-measured, which is how the gateway (and unsaved builder blocks) used to vanish on a resize, an event or a poll.
Both graphs keep nodes in `useNodesState` and fold each new layout in with `lib/graph.ts` `mergeNodes` (keeps
`measured`, selection, the position of a node being dragged (`old.dragging`), finite coordinates); `mergeTopologyNodes` additionally
keeps dragged nodes in place and can never drop the gateway. The topology's camera (see **Camera**) refits from a
`ResizeObserver` on its container and whenever its frame changes. React Flow v12 has no
`nodesDeletable` / `edgesDeletable` props: use `deletable: false` per element and `deleteKeyCode={null}`.

### Visual builder
`FlowCanvas` receives every flow and filters by the selected **workspace** tab (`ModelRoute.workspace`,
`lib/flow.ts`: `workspaceOf`, `listWorkspaces`, `flowsInWorkspace`). **Handles / several rules per name**
(`ModelRoute.applies_to`, migration 0019, JSON NULL = every (other) request type; `scope_key` + unique
`uq_model_routes_name_scope`, migration 0021): `RouterEngine._select_route(session, name, capability)` →
`pick_rule` (the rule naming the type, else the one without `applies_to`); `_refuse_left_out` turns the final 404 into
`400 capability_not_supported` naming every scope of the name; a draft (`route_override`) out of scope is that 400.
API: `RouteBase.applies_to` (canonical, every capability → NULL, `[]` → 422), kept when left out of an update
(`_apply`), `RouteOut` drops the key while NULL (`model_serializer`), so `test_upgrade_no_regression` sees 1.2.0's
JSON; `_scope_problem` / `_check_scope` (409; NULL/NULL keeps "public_model_name already exists"), writes serialised
by `_rules_write` + `_lock_rules` (gateway settings row FOR UPDATE); `PUT /api/admin/routes/group`
(`RouteGroupSave`: one transaction, placeholder scope keys `~<id>` so scopes can swap). UI: a **card** is a flow;
`Flow.trigger` = the flow whose trigger it hangs off (`cardsOf`, `hostKeyOf`; saved rules grouped by `groupCards` per
(workspace, name), host = the NULL-scope rule else the oldest), `cardHandles` / `cardsProblems` / `compileCards`,
`wireCard` (a trigger with a card wired into another block → a new card, `branchFrom` starts it on [] and
`withServers` gives it its types), `looseCard`. `Flow.appliesTo` (undefined = never set: `compileFlow` sends no
`applies_to`, so 1.2.0 payloads stay byte-identical; null = cleared, sent as null; both "open" = every type no other
card's list names; [] = nothing, a problem once the card has a server (`NO_TYPE`); `RoutesPage.changeFlow` runs
`restoreUnscoped(flow, saved, byId)`: a null goes back to undefined on a rule saved without a scope or a new one, and
to the saved list when that is what its servers serve). **Request types follow the wired servers** (nothing new is
stored; everything is derived from the lists and `cardCapabilities`): `cardTypes` = what a card routes (open: what
its servers serve minus the other cards' lists; a list: list ∩ served, the rest `stale`); `triggerTypes(cards, byId)`
= `{wired, offered (union of served), enabled (union of what the cards route), off, stale}`; `triggerScope(cards,
byId)` = enabled, null while no server is wired (pickers, test blocks). `RequestTypesChips` shows only offered
`REQUEST_TYPES` ("Chat & completions" = chat + completions; `requestTypeState(scope, type, offered)` judges only the
offered half, can be "mixed"), a hint without a server, and one amber `trigger-types-stale` item with *Remove*
(`removeStale`) for stored types a card's servers cannot serve (never rewritten until then). Pure planners, all ending
in `settle` (with a type off an open card gets a list, marked `reopen`; with none off the only card whose list is what
its servers serve, or a `reopen` card whose list is what it would handle open, is open again; no other card is made
open, since an open rule is also sent the types nobody serves): `setTypesEnabled(cards, caps, on, byId)` (off: every
card serving it lets go; on: the most specialised serving card takes it, `specialist` = fewest served types, first
on a tie; `emptied[].saved` = a saved card whose own list named it left with nothing → the canvas's switch-off
`ConfirmDialog`, else applied at once), `moveType` (a Handles chip: take the type, or hand it to the most specialised
other card serving it; never to a card that cannot), `followServers(before, after, byId)` / `withServers` (after
wiring, unwiring or other servers: what was off stays off unless a card now serves it newly, a list drops what its
servers stopped serving, each type keeps its card unless one that just got it is more specialised, unowned types go to
the specialist; no-op when no card's servers changed). The canvas's `change(flow, follow = true)` runs `withServers`
for every edit of a card (server picked, members, unwiring, `connect` / `connectAcrossWhy` / `linkBlockWhy` results)
and stores the other cards' changes in the same undo step; `wireCard` results are applied with `follow = false`.
`cardHandles` = `{serves, handles, shared (served by another card too: the only chips), owner, stale, conflict,
single}`; `HandlesChips` on every card block (read-only list + chips for `shared`, disabled while the trigger has the
type off). `cableSummary(cards, byId)` = one line per card ("Text to speech for en_US-lessac → piper"): the readout's
`readout-cables` and the title of the cable chip (`requestTypeParts` short names of what goes down the wire, on the
trigger's wires). Model pickers: `lib/media` `modelSuggestions(backends, scope, extra)` (enabled servers of the
types the trigger routes, grouped per type in chip order, each name once, tags model / voice / classifier + " · manual",
rule names in "Routing rules" only while no server is wired, scope null) for *When a client asks for*, `serverSuggestions(backend,
flow.cardRequestTypes)` for every *Model on Server* (`Shared.handled`: the card's list, else what no other card of its
trigger handles, null = every type); `ModelCombobox` `groups` (`role="group"` + presentation heading, keyboard over
the flat list). `lib/media` `scopeLabel` / `scopeFit` / `scopeFitReason`,
`flow.scopeWarnings`, `ServerItem` (capability icons, greyed when the server serves none of the scope, never the
server already picked), `ScopeWarning` on server blocks, group members and load balancer members, rule cards
(`RuleScope` "Handles: …", one card per name with a row per rule), `RuleBuilderModal`'s `HandlesField`, *Save cards*
(`onSaveCards` → RoutesPage `saveCards` → the group endpoint), and the Advanced Settings drawer's `capabilities` prop
(`flow.targetRequestTypes`: what the card is sent that the target's server serves; see **Advanced Settings** below). `describeFlow` reads "If a Text to speech request asks for …"
for a scoped rule (naming what its servers serve of its list). **Wiring:** `connect` / `connectAcrossWhy` / `linkBlockWhy` return `{flow, refused?, note?}`
(`connectBlocks` / `connectAcross` / `linkBlock` wrap them); every refusal has a reason the canvas shows in the
readout (`notice`); nothing becomes a race or a load balancer implicitly (*Race with…* / *Load-balance with…* on a
card, `convertCard`). While a wire is dragged from another block, `InputHandle` keeps the block's `in` dot visible
(bigger, glowing, `data-connect-target`) and adds an invisible `in-area` target port behind it that covers the block
(easy connect; `onConnect` ignores `targetHandle`); the trigger's `test` dot glows for a Test Request wire
(`useWireFrom`, `useConnection`). **Placement:** drops and clicks go through `freeSpot` after pinning every block on screen; in an
arranged flow the layout moves a never-placed block off placed ones (`blockBox`, `CARD_EXTRA_H`, `TRIGGER_EXTRA_H` for the Request types chips). **Undo:** a stack of
`UndoStep`s (flows, positions, test blocks) recorded by the tracked `onChange` / `onDiscard` / `storePositions` /
`trackTests`, one step per event handler (typing in one block coalesces), Ctrl/Cmd+Z outside text fields and the
toolbar's Undo; cleared on save or when saved rule ids change. Every save (canvas and `RuleBuilderModal`)
sends `workspace` explicitly; the page-level "New Routing Rule" button and the form use the open tab
(`onWorkspaceChange`), the form has its own Workspace select, and the Rule cards view has the same tab filter.
**Palette blocks are independent**: Route to Server / Race Servers / Timeout Switch are dropped as a `standalone` flow
(no trigger node, never saveable); wiring a trigger's `Route to ➔` (or another block's port) into a standalone block merges it
into that flow where it stands (`connectAcross`), and a standalone flow whose last block is removed is discarded. Unsaved work is never lost to a refresh:
`RoutesPage` persists drafts in localStorage (`rmt-flow-drafts`; a reload of the rules only drops edits of rules
that no longer exist), every workspace that ever held a flow is remembered (`rmt-flow-workspaces`) until the user
deletes its tab (the `×` on every tab but Default: an empty tab goes at once, otherwise after a confirmation
`RoutesPage.deleteWorkspace` deletes the rules saved under it and drops its drafts), and the Test Request block is stored in `rmt-flow-test-block`. Wires
carry no label chips: React Flow renders edge labels underneath nodes, where they looked like a stray dark bar. The 5th
block, **Timeout Switch (If Slow ➔ Reroute)** (`Flow.timeout`, amber), is wired either as a gate (trigger ➔
Timeout, `Try Primary ➔` / `If No Response in X sec ➔`) or as a chain (server 1's `If Offline / Timeout ➔` ➔
Timeout ➔ server 2); a primary with a wired fallback also has an inline `Timeout (seconds)` input. All compile to
`timeout_seconds`; how it was drawn is remembered per rule (`rememberTimeoutStyle`, `flowFromRoute(route, style)`).
The race block (and the form) has a **Win Condition** select (`Flow.raceStrategy` ➔ `race_strategy`). The
**Smart Auto-Routing** default rule is a card on the Default / All Flows canvas (`AUTO_NODE_ID`) and in Rule cards;
deleting it switches `smart_auto_routing_enabled` off and the page shows the compact amber **strict-mode banner**:
one line (`STRICT_ROUTING_SUMMARY`) with the counts (enabled rules, `lib/api.unroutedModels` = models the enabled
servers serve that no enabled rule names, none while an enabled `*` rule exists), **Details** (the full
`STRICT_ROUTING_BANNER` and the first 20 names), "+ Restore Default Auto-Routing Rule" (admins only) and **Keep strict
mode** (standard accounts: Collapse), which folds it into a badge next to the heading ("Strict mode · N models
unreachable", click = open again). The fold is per browser (`rmt-strict-banner` = `{collapsed, unreachable}`, every
access in try/catch): once loaded, a count above the stored one opens the banner again (once; folding again stores
the new count) and a lower count lowers the stored one; deleting or restoring the rule clears it. The default rule is listed (cards) and placed (canvas) below every rule, badged "lowest priority · runs
last", and cards list exact rules before a custom `*` rule. Rule cards also list unsaved canvas drafts of every
workspace (`draft-card`, with Save), and the page offers **Save all (N)** for every complete unsaved rule. The 6th
palette block, **Group (Backup Servers)** (`Flow.group`, `kind: "group"` once the trigger is wired into
it, purple; React Flow node type `groupBlock`, never `group`, whose built-in styles add padding, a border and a grey
fill), is a lightweight collapsible container for the servers serving one model; a member whose model is not in its
server's `discovered_models` shows an amber "Model not on server" (`modelMissingOnServer`, `ModelMissingHint`, also
next to the server pickers of `RuleBuilderModal`): its servers are rows inside the block (`addGroupMember` /
`updateGroupMember`), its `If All Busy / Offline ➔` port takes a backup server, and it compiles to `LOAD_BALANCE`
(Edit on its rule card opens the canvas: the form does not edit groups). The 7th block, **Load Balancer**
(`Flow.balancer` holds its position, `kind: "balancer"`, teal, node id `<flow>:balancer`) is an action block like
the race block: dropped standalone, wired from a trigger's `Route to ➔` into its left input (`trigger->balancer`,
`addBalancerBlock`; an existing direct target becomes its first backend), and its `BACKENDS ➔` source port fans out
to any number of Route to Server blocks (`balancer:out`, `balancer->backend`, members kept in `Flow.race`). It has
no model list and no backup port, and compiles to `BALANCER` with the members as `race_targets`.
**Advanced Settings** (see §2 **Advanced Settings (per target)**): `FlowStep.settings` (group members too) round-trips
through `flowFromRoute` / `compileFlow` (always emitted, `null` = none, so clearing reaches the server; problems from
`lib/advanced.settingsProblems` block saving and `isDirty` sees changes). A labelled button (`AdvancedSettingsButton`,
styled like *Race with…*: its own row on every server block, a third row on group members; aria-label "Advanced
settings", group rows "Advanced settings for group server N") opens `AdvancedSettingsDrawer` (state in `CanvasInner`,
`Shared.onTune`); `data-testid="settings-summary"` next to it is `advanced.settingsSummary` ("Thinking off · temp 0.2 ·
2 headers", header count only). The drawer shows only what the target's requests get (`advanced.PARTS_BY_TYPE`,
mirroring `target_settings.resolve`; `capabilities` from `flow.targetRequestTypes`, undefined = every section):
Parameters / Thinking only with chat or completions (else `media-target-note` with a `<details>` *Why?*; with media
too, a `chat-only-note` per section), headers unless embeddings only, the extra body unless speech to text / embeddings
only; hidden sections that hold values are listed in `hidden-settings` with *Clear them*. `advanced.appliedSentence` is
the subtitle, `extraBodyPlaceholder` the placeholder (provider thinking switch for chat, `b64_json` for images; never a
value), parameter rows are one `param-row` line each (`ParamSpec.range`, short `MODE_LABELS` + `MODE_HINTS`). The
button row made server blocks taller: `NODE_H` 310, `RACE_STEP_H` 330, `GROUP_MEMBER_H` 126.
Race, balancer and group members offer *Copy to all members* (`copySettingsToMembers`; masked headers carry their
`ref`). `settings` is a `SHARED_FIELDS` entry (compared as JSON). `RoutesPage` writes drafts through
`scrubFlowSecrets`: typed header values never reach localStorage. The topology keeps `InFlightStream.tuned` per
backend from ROUTE_DECISION and marks that gateway ➔ server leg `⚙ tuned` (cable tag, backend card); `TopologyGraph`'s
`showModels` (kiosk: `show_models`) hides it. `ModelCombobox` never applies a suggestion while the user types: Enter keeps the typed text unless a suggestion was
reached with the arrow keys, and the optional `onCommit` fires only on Enter or a click. The
4th palette block, **Test Request**, is a real node (indigo; there is no drawer or toolbar button), and there can be
any number of them (`test:<id>` nodes, `test-wire:<id>` wires, each with its own run; stored in
`rmt-flow-test-blocks`). Its
`Send Test ➔` output is wired into the `⬅ Test Input` handle of a trigger. `FlowSimulation.live` turns false on
`STREAM_FINISHED` / `REQUEST_COMPLETED` / `REQUEST_FAILED` (and the canvas settles the simulation whenever the test
is not running): every tone becomes `done` (static green) or `failed`, so no dot moves and no ring pulses after the
request is over; later events never restart it. `planTestRun` decides what "Run Test"
sends: wired = the trigger's model (free choice for `*`) plus the connected flow compiled as `route`, so the
backend follows the draft as drawn (`ProxyRequest.route_override`, needs `can_manage_routes`, nothing is stored);
unwired = a plain request, `matchFlow` finds the saved rule. `simulateFlow` turns the engine events into node /
wire highlights and the result is shown inside the node (480px wide, one labelled section each: Requested Model,
Prompt Input, Status, Actual Responding Server & Upstream Model, Performance Metrics, Full Response Text;
Performance Metrics (closed by default) and Full Response Text fold to a one-line summary, remembered in
`rmt-test-sections`; a folded body is unmounted, not `hidden`: Tailwind's `grid` overrides the `hidden` attribute). Unmeasured nodes are `visibility: hidden` in jsdom, so
query them with `getByLabelText` / `getByTestId`, not by accessible name. Tailwind 3 cannot apply an
opacity modifier to `currentColor` (`bg-current/15` compiles to a solid fill), so do not use it.

**Canvas layout** (`lib/flow.ts` `layoutFlows`; `COLUMN_X` 520px apart, `ROW_GAP` 200): on All Flows
(`bands: true`) every workspace gets its own band (`WORKSPACE_GAP`, a `band` label node): positions stay stored per
workspace and a drag there stores `position - offsetByFlow[flow]`. Shared links are resolved over drafts and saved
rules together (`applyLinks` in `RoutesPage`), so a rule wired into a draft's block never gets a copy. Every block sits at absolute canvas coordinates wherever the user
put it (`positions` by node id, else the `pos` it was dropped at): nothing is pushed, clamped or snapped, wired or
not. Only flows nobody placed yet (`isArranged`) are auto-spaced, one band each (`COLUMN_X`, 140px corridors)
below everything else; blocks newly wired into an arranged flow appear next to its trigger. Dropped blocks land
under the pointer, clicked ones in the middle of the visible canvas (small cascade). **Auto-Arrange** (canvas
toolbar, `autoArrange`) tidies the open view on request. Saving a draft moves its positions to the saved rule's node
ids (`migratePositions`; `onSave` resolves with the stored `Route`). A drag stop pins every block on screen
(`pinPositions`), so moving one block never re-lays, pushes or overlaps the others.

**Wires**: every wire has a `×` on its midpoint (`WireEdgeComponent` via `EdgeLabelRenderer`, `.wire-delete`) that
removes that connection, same as selecting it and pressing Delete (`deleteEdge`). **Shared blocks**: wiring a
trigger / timeout / backup port into a Route to Server block that belongs to *another* rule does not duplicate it:
`linkBlock` gives the wiring rule its own step with `FlowStep.link` = the host block's node id, and `layoutFlows`
(`shareBlocks`) draws that step as the host block (its wires end there). The host's server / model / wake are
copied into every linked step (`syncLinked`, in the canvas `change`), removing the host block removes their wires
(`unlinkRemoved`), and a linked step whose wire is deleted just goes (`dropLooseLinks`). The engine never sees links:
each rule still stores its own backend. Links of saved rules persist in localStorage (`rmt-flow-links`,
`rememberLinks` on save, `applyLinks` when the rules are loaded; a link is dropped if the host no longer runs the
same server).

**Kiosk lock screen**: one centered `max-w-md` card, stacked title ➔ 10 passcode dots (their own row; the real
input is `sr-only` so typing and paste still work) ➔ 3x4 keypad (`1-9`, `⌫`, `0`, `OK`); no admin shortcut.

**Responsive shell.** The Navbar never wraps a label: `useNavMode` picks `full` → `short` (Routes, Keys & Logs,
Users) → `icons` (full name as `aria-label` and in a tooltip) → `menu` (a disclosure button, its panel absolute under
the sticky header; closes on a link, a route change, Escape, a pointer-down outside) with `fitNavMode(available,
needs)`: the nav slot's width (`flex-1`, so independent of the mode) against the natural widths of hidden rows
(`data-nav-measure`, built with the links' own classes, labels as CSS `content: attr(data-label)` so no text is in
the DOM twice), measured in a layout effect and again by one `ResizeObserver` (window, zoom, fonts: no webfont is
shipped, so widths differ per OS). Logo (shrinks a little at phone width, never away), Live, theme toggle and the
user block keep their size in every mode. jsdom measures 0, so tests see `full` unless they stub
`getBoundingClientRect` (`src/test/Navbar.test.tsx`). **Builder:** the palette is always beside the canvas
(`grid-cols-[auto_minmax(0,1fr)]`): expanded (280 px) or a rail of icons (same `Add …` buttons, hint in the title);
a rail below 1280 px (`PALETTE_RAIL_QUERY`, `hooks/useMediaQuery.ts`) unless the browser remembers a choice
(`rmt-flow-palette`). Palette and canvas share one height (`calc(100vh-16rem)`, min 520px) and the palette scrolls
inside its column. `hooks/useWidthChange.ts` fits the view (`fitView`, camera only, positions are never stored)
whenever the canvas's whole-pixel width changes; the readout's buttons wrap instead of clipping. Page roots are
`grid grid-cols-1` (an implicit `auto` column grows to the widest table and scrolls the page sideways) and dialogs
cap their height and scroll (`components/ui/dialog.tsx`); `src/test/layout-guards.test.ts` checks both in the sources.

### Avatars
Users and backend servers have an optional picture (`User.avatar_path` / `BackendServer.avatar_path`, migration 0013):
a server-generated name `<user|backend>-<32 hex>.<png|jpg|webp|gif>` inside `{RMT_DATA_DIR}/avatars`, exposed as
`avatar_url` (`/api/avatars/<name>`, a pydantic `computed_field` on `UserOut` / `BackendOut`; the topology SNAPSHOT
and the kiosk's backend list carry it too, user avatars never reach the kiosk). Uploads are the **raw image body**
(no `python-multipart`): `PUT|DELETE /api/auth/me/avatar` (any account, its own), `/api/admin/users/{id}/avatar`
(admin), `/api/admin/backends/{id}/avatar` (`can_manage_backends` + backend ACL). `services/avatars.read_image_body`
needs a PNG / JPEG / WebP / GIF `Content-Type` that matches the magic bytes (415; never SVG), caps at
`MAX_AVATAR_BYTES` (2 MB) while reading (413); a replaced, removed or deleted owner's file is deleted. `AvatarFiles`
(StaticFiles at `/api/avatars`, mounted in `create_app` **before** the SPA fallback; the folder is created in the
lifespan) serves only that name pattern, with the `Content-Type` of the extension (`AVATAR_MEDIA_TYPES`, never the host's
MIME table: the slim image does not know `.webp`), `nosniff` and `default-src 'none'`, unauthenticated (capability URLs,
admin listener only; `avatars` is a reserved slug). Frontend: `components/Avatar.tsx` (`Avatar` with a fallback,
`AvatarUpload` uploading at once) in Settings → Your account, the user modal / table, `BackendModal` / Backends cards,
the Navbar, the topology's backend cards and user cards (`UserKeysNode`, from `TopologyUser.avatar_url`; the icon
badge without one) and the builder's Route to Server block. `useTopologyData` takes other accounts' pictures from
`/api/admin/users` (admins) and the signed-in account's from the session (`useAuth().user`), so a standard user sees
their own and a change shows without waiting for the 15 s poll; the kiosk's `users` carry no avatar (tested). An
`avatar_url` becomes an `<img src>` only through `lib/api.avatarSrc` (same-origin generated paths, else null);
`Avatar` keys its `<img>` by URL, so a late error of a replaced (deleted) file never hides the new one. The upload /
remove response is the stored state and updates the UI at once: `useAuth().updateUser` for the signed-in account
(Navbar, Settings, the topology; other ids are ignored), `UserModal` `onAvatarChanged` / `BackendModal`
`onAvatarChanged` for the list rows. `events` keeps `BackendLive.avatar_url` from SNAPSHOT / HTTP lists (the
`backends` action refreshes it: the socket never reports avatar changes). The topology's gateway card shows
`/rmt-icon-192.png` (the PNG app icon; the SVG mark follows the OS colour scheme and clashed).

### Forms
**Wake-on-LAN** in `BackendModal` is one toggle: magic packet to 255.255.255.255:9, and a blank MAC is filled in by
the server on save (`wol_service.detect_mac`: resolve host, bare TCP touch, read `/proc/net/arp`; needs the same LAN /
host networking, else 422 telling the admin to open Advanced). MAC, broadcast IP, port, webhook, timeouts and the
sleep-safe interval sit behind the **Advanced** button, which opens by itself for custom values or invalid fields.

`components/FormHints.tsx` (`FormSection`, `FieldHint`, `SubmitBlockers`) is the pattern for modals: a pure
`*FormProblems()` function lists every reason the form is invalid; the reasons are shown under the field and next to
the submit button, which is never disabled without an explanation. `ChipPicker` is the chip-based ACL selector,
`TokenSplit` the prompt / completion / total display. In the user and API key modals "Allowed models" follows
"Allowed servers" (`lib/acl.ts`): `aclModelOptions` lists what the ticked servers host plus routing rules that
target them (badged `route` / `custom route ➔ <server>`), `pruneAllowedModels` drops picks that became
unreachable (hand-typed names are kept).

## 3. Commands

```bash
# backend
cd backend
uv sync                              # creates .venv from uv.lock (Python 3.12)
uv run pytest -q                     # all backend tests (SQLite in tmp dirs, fake upstreams in tests/fakes.py)
uv run python -m app                 # run locally (TLS_ENABLED=false -> http://localhost:8080 + :8000)
uv run alembic upgrade head          # migrations (create_all also runs at startup for empty databases)

# frontend
cd frontend
npm ci
npm test                             # vitest (jsdom)
npx tsc --noEmit -p tsconfig.json    # typecheck
npm run build                        # tsc + vite build -> frontend/dist (served by FastAPI / copied into the image)

# version (from the repository root)
python3 scripts/bump_version.py 1.2.0   # pyproject.toml, uv.lock, package.json, package-lock.json together
python3 scripts/bump_version.py --check # exit 1 unless every copy agrees
```

Deploy manifests are tested by `backend/tests/test_deploy_manifests.py`; keep ports and env names in sync there.
`deploy/k8s` has no top-level kustomization: `base/` (Namespace, ConfigMap, Service and two Ingresses: `rmt`, the
admin host, with a private-range `whitelist-source-range`, and `rmt-api`, the inference host) is shared by
`standard/` (1 replica, SQLite, `ReadWriteOnce` PVC, `strategy: Recreate`) and `ha/` (2 replicas, PostgreSQL +
Redis, `ReadWriteMany` PVC). Both run as uid/gid 999 with `fsGroup: 999`, pinned in `deploy/Dockerfile`, and with
`automountServiceAccountToken: false`. The image is built from the repository root; `.dockerignore` keeps host
installs (`node_modules`, `.venv`), build output, `.env` files and data out of the context (tested: every tracked file
the Dockerfile copies must still get through).

## 4. Conventions

- **Tests first-class**: every backend feature gets a test in `backend/tests/` using the fixtures in `conftest.py`
  (`client`, `admin_client`, `make_backend`, `make_api_key`, `make_route`, `set_online`, `fake_transport`, `events`).
  `tests/fakes.py` hosts fake upstreams (`FakeBackend(kind="openai"|"anthropic"|"gemini"|"ollama_legacy")`, and the
  media personalities `"media"|"piper"|"voicebox"|"whispercpp"`; `parse_multipart` reads uploads with the stdlib's
  email parser, independent of RMT's own).
  Frontend logic that can be pure (`lib/flow.ts`, `lib/events.ts`, `lib/api.ts` helpers) is pure and unit-tested;
  React Flow does not lay nodes out in jsdom, so test palettes/toolbars/readouts, not node internals.
  `npm test` runs one worker per CPU thread, where a test runs up to ~6x slower than alone: a heavy screen that is only
  on the way (the dashboard behind a redirect) is a `vi.mock` stand-in (`src/test/redirect.test.tsx`); a test whose
  subject is a heavy screen and outgrows vitest's 5 s / Testing Library's 1 s takes `SLOW_TEST` / `SLOW_WAIT` from
  `src/test/timeouts.ts` with a comment naming what is slow. Everything else keeps the defaults.
- **Schema changes**: edit `app/db/models.py`, add an idempotent `apply_NNNN(conn)` step to `app/db/schema_sync.py`
  (run at startup after `create_all`, so existing databases gain the columns without Alembic) and an Alembic revision
  in `backend/alembic/versions/` that calls it, extend `app/api/schemas.py` and the TypeScript types in
  `frontend/src/lib/api.ts`. A JSON column is classified in `app/db/references.py` (see **Auth & RBAC**, ids of
  deleted rows).
- **Host and port**: join them only through `hostPort` / `urlHost` (`frontend/src/lib/hosts.ts`) and
  `url_host` (`backend/app/core/net.py`): an IPv6 literal gets exactly one pair of brackets, whether it arrives with
  them (`location.hostname` gives "[::1]") or without (a bind address "::"). `src/test/hosts.test.ts` and
  `tests/test_host_port.py` fail on a template / f-string / JSX join written by hand.
- **Tokens** are always reported as prompt, completion and total, never a single merged number.
- **API keys**: `PATCH is_active` pauses, `DELETE /api/admin/keys/{id}` deletes permanently (there is no soft revoke).
  An admin's pause or limits on another account's key bind its owner (`ApiKey.admin_limits`, see **Auth & RBAC**).
- **Privacy**: never add logging of prompt/response content outside the `log_chat_content` gate (chat and completions
  only: media content, transcripts included, is never stored); never add outbound calls that are not to a configured
  backend.
- **Energy**: health checks must never wake servers; WoL backends are probed with `tcp_probe` only.
- **Style**: Python 3.12, type hints, `from __future__ import annotations`; TypeScript strict; Tailwind utility
  classes; shadcn-style UI primitives in `frontend/src/components/ui/`.

## 5. Strict repository rules

1. **Never add AI attribution**: no `Co-Authored-By` trailers, no "generated by" comments, no `CLAUDE.md`.
2. **Never commit automatically**: do not run `git commit`, `git push`, `git init` or rewrite history unless the
   user explicitly asks for that specific action.
3. **Keep dependencies minimal and privacy-first**: no LiteLLM, no vendor SDKs, no analytics/telemetry libraries.
   New Python dependencies go into `backend/pyproject.toml` (exact `==` pin) and `uv.lock` (`uv lock`); new frontend
   dependencies are pinned to an exact version in `frontend/package.json` (`frontend/.npmrc` sets `save-exact`). See
   §6 **Dependency Locking**.
4. **Keep the dual-port contract**: anything that is not inference must stay unreachable on the inference port. An
   emulation port serves only its own protocol, opens only once an admin turns it on, and checks its allow-list
   before reading anything.
5. **Run the checks before declaring work done**: `uv run pytest`, `npm test`, `npx tsc --noEmit`, `npm run build`.
6. **No breaking changes, offline-first & privacy**: see §6 Strict constraints.

## 6. Strict constraints

RMT ships as a privacy-first, offline-first tool for isolated homelabs and air-gapped VLANs. These rules apply to
every change, frontend and backend.

1. **No breaking changes (RMT is at V1).** Never introduce breaking changes to the application architecture, database
   schemas or API contracts. Maintain backward compatibility at all times. Do not drop database columns, rename
   existing API endpoints or remove established frontend UI features unless explicitly commanded by the user.
   Prioritize additive, non-destructive changes (a retired column stays and is stored empty, like
   `ModelRoute.balanced_models`; schema additions follow §4).
2. **Offline-first & privacy.** The application must remain fully functional without internet access. Never
   introduce external CDNs, tracking, telemetry or unauthorized outbound network calls.
   - **Frontend:** every font, icon, script and stylesheet ships in the Vite bundle (npm packages or files under
     `src/` / `public/`): no `<link>` / `<script>` / `@import` / `url()` pointing at another host, no Google Fonts. The
     font stacks in `tailwind.config.js` name locally installed fonts and fall back to system fonts; icons are
     `lucide-react` components; `fetch` and the WebSocket only talk to the page's own origin. React Flow keeps
     `proOptions={{ hideAttribution: true }}`. `src/test/offline-assets.test.ts` fails on any remote host in
     `index.html`, `src/index.css` or `tailwind.config.js`.
   - **API docs:** `/api/docs` is served by `main._mount_api_docs` from `app/vendor/swagger-ui/` (pinned
     `swagger-ui-dist`, provenance and update steps in its README), never by FastAPI's `docs_url`, whose page loads
     cdn.jsdelivr.net and fastapi.tiangolo.com. `validatorUrl` is `"none"`, so Swagger UI never contacts
     validator.swagger.io. Keep `redoc_url=None` (ReDoc has no bundled copy). `tests/test_offline_assets.py` guards it.
   - **Backend outbound traffic** goes only where the operator pointed it: the configured `BackendServer` base URLs
     (proxying, health probes, model discovery; `proxy_stream.DEFAULT_CLOUD_BASES` only for a cloud backend an admin
     added with an empty base URL), Wake-on-LAN magic packets and webhooks and the `detect_mac` TCP touch of a
     backend host, `REDIS_URL` and `DATABASE_URL`. Nothing else: no update checks, crash reporting, analytics or remote
     configuration. `tls.detect_local_ip` uses a UDP `connect()`, which sends no packet.
   - **Dependencies:** no telemetry, analytics or crash-reporting packages (Sentry, PostHog, an OpenTelemetry SDK or
     exporter, ...). FastAPI pulls in `opentelemetry-api` alone, which is a no-op without an SDK: never add
     `opentelemetry-sdk` or an exporter.
3. **Security by Default.** Always sanitize inputs, use parameterized queries, and validate file paths to prevent
   XSS, SQLi, and traversal attacks.
   - **SQL:** ORM expressions or `sa.text()` with bound parameters (`:name`) only; never format user input into SQL.
     The one f-string, `schema_sync._add_columns`, splices hard-coded table names and SQLAlchemy-compiled DDL.
   - **XSS:** React escapes text; never use `dangerouslySetInnerHTML`, `innerHTML` or an `href` / `src` built from
     user data. Post-login redirects go through `lib/utils.safeRedirectPath` (same-origin paths only); avatar images
     through `lib/api.avatarSrc` (generated `/api/avatars/` paths only).
   - **Paths:** a user-supplied path is resolved and must stay inside its root: the SPA fallback (`mount_frontend`,
     `dist in candidate.parents`) and the setup wizard's SQLite URL (`urls.ensure_sqlite_inside`, data directory only).
     Uploaded files never take a client-supplied name: avatars get a generated one (`services/avatars.AVATAR_NAME`),
     and both serving and deleting check that pattern.
   - **Errors:** never return `str(exc)` of an unexpected exception or a traceback to a client: log it
     (`log.exception`) and answer with a generic message. Unhandled errors give Starlette's plain
     `Internal Server Error` (`FastAPI(debug=False)`). Upstream / driver messages the user acts on (connection refused,
     authentication failed) may be shown, first line only.
   - **Client identity:** see **Forwarded headers** in §2; `X-Forwarded-For` counts only from `FORWARDED_ALLOW_IPS`.
   - **Passwords and logins:** hash and verify only through `hash_password_async` / `verify_password_async` (Argon2
     threads; `None` = decoy for an unknown account); an endpoint that checks a secret takes `LoginRateLimiter.acquire`
     before it verifies; anything that must sign an account out calls `User.end_sessions()`.
   - **Secret files:** written with `security.write_private_file` (created `0600`), never `write_text` + `chmod`:
     `.secret_key`, `certs/key.pem`, `db_config.json`.
   - **Web UI headers:** every page the SPA route serves gets `bootstrap.UI_HEADERS` (`Referrer-Policy: same-origin`,
     `nosniff`) and `FRAME_HEADERS` (`frame-ancestors 'none'`, `X-Frame-Options: DENY`), except exactly
     `/kioskTopology` (`KIOSK_PAGE`), which a dashboard (Home Assistant) may embed. In-app navigation loads no page,
     so inside a frame `App.tsx` `KioskOnlyInFrames` (`lib/utils.isFramed`) sends every other route to the kiosk: the
     admin UI is never drawn in a frame. Embedding needs the dashboard and RMT on the same site (the kiosk cookie is
     `SameSite=Strict`). A full CSP would need a hash for the inline theme script in `index.html`.
   - `backend/tests/test_security_hardening.py` and `frontend/src/test/redirect.test.tsx` guard these rules.
4. **Dependency Locking.** Core dependencies must remain strictly pinned. Do not introduce unpinned packages (`*` or `^`
   ranges for critical libraries) that could risk supply chain hijacking.
   - Backend: every direct dependency is `==`-pinned in `pyproject.toml`; `uv.lock` pins the whole tree with hashes and
     the image installs with `uv sync --frozen`.
   - Docker: `deploy/Dockerfile` pins every image it pulls by its multi-arch index digest: the `# syntax=` frontend,
     both `FROM` images and the `COPY --from` uv binaries (`name:tag@sha256:…`; the tag only records the source).
     Refresh with `docker buildx imagetools inspect <tag>` (first `Digest:`). `tests/test_deploy_manifests.py` fails on
     an image without a digest (syntax, `FROM`, `COPY --from`, `RUN --mount from=`; build stages excepted) and on a
     remote `ADD` without `--checksum`.
   - Architectures: the image supports `linux/amd64` and `linux/arm64` (Raspberry Pi 4 / 5, 64-bit OS);
     `docker-build.yml` builds and boots both, each on a native runner (`ubuntu-24.04`, `ubuntu-24.04-arm`). Keep it
     so: a refreshed digest must be the multi-arch index with an arm64 variant, every runtime Python package in `uv.lock`
     needs a `manylinux` aarch64 wheel (the slim image has no compiler, so an sdist-only package fails the build),
     and `package-lock.json` must keep the `linux-arm64` / `linux-arm64-musl` optional binaries of esbuild and Rollup.
   - Frontend: exact versions in `package.json` (no `^` / `~`), `package-lock.json` committed, the image installs with
     `npm ci`. `@testing-library/dom` is listed explicitly: npm 10 crashes (`reading 'edgesOut'`) resolving vitest 4's
     optional peers, so a lockfile refresh may need `npm install --legacy-peer-deps`, after which a plain `npm ci` must
     still succeed.
   - An upgrade is a deliberate change: bump the pin, re-lock, run `npm audit` (0 vulnerabilities at V1) and check the
     Python lock against PyPI advisories, then run the §5 checks.
