# Changelog

All notable changes to Route Me There are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html): within 1.x there are no breaking changes to the API,
the database, environment variables, ports or established UI features
([versioning policy](docs/DEVELOPMENT.md#9-versioning-and-releases)).

## [Unreleased]

### Added

- Advanced Settings for every target of a routing rule: the primary, the fallback and every race, group and load
  balancer member. A gear on the block (or the group row) opens a drawer where you can set:
  - generation parameters (`temperature`, `top_p`, `top_k`, `min_p`, `max_tokens`, `presence_penalty`,
    `frequency_penalty`, `repetition_penalty`, `seed`, `stop`), each range-checked. *Override* always replaces what
    the client sent; *Default* only fills in what it left out.
  - a thinking level (Off, Low, Medium, High), sent the way each server type understands it: `chat_template_kwargs`
    for vLLM, llama.cpp and other OpenAI-compatible servers, `reasoning_effort` for Ollama and OpenAI, `think` on
    Ollama's native API, and the thinking settings of Claude and Gemini. Nothing is added to your messages.
  - up to 20 custom headers. Values are stored encrypted and shown masked; RMT's own authentication and framing
    headers cannot be replaced.
  - an extra body: raw JSON merged into the final upstream request.
- Settings apply only to the requests sent to that target, on chat and completions. A fallback, another race
  candidate or the next group member never inherits them, and embeddings pass unchanged.
- "Copy to all members" for race, load balancer and group blocks, and a dot on every block that has settings.
- The live Test Request applies the settings of saved rules and of unsaved drafts.
- The topology marks a request leg sent with settings as `⚙ tuned`. `ROUTE_DECISION` events carry the names of
  what was applied and a count of custom headers, never a header name or value. The kiosk hides both whenever it
  hides model names.
- API: `primary_params` and `fallback_params` on routing rules, and `params` on race targets. Leaving them out of
  an update keeps what is stored, so existing API clients keep working unchanged. Migration 0016 adds the columns;
  existing rules start without settings and route exactly as before.

## [1.1.0] - 2026-12-14

### Added

- The running version is shown everywhere you look for it: in the startup banner
  (`Route Me There v1.1.0 (abc1234)`), by `python -m app --version`, in the API docs title, in a new
  Settings → About panel and next to the logo in the header.
- `GET /api/version` returns the version and the commit the image was built from, for any signed-in account. It is
  not served on the inference port or added to `/healthz`.
- The image records the commit it was built from in `RMT_GIT_SHA` (build argument, default `dev`).
- `scripts/bump_version.py` sets the version in `backend/pyproject.toml`, `frontend/package.json` and both lockfiles
  in one step and refuses anything that is not SemVer. CI fails when the copies differ.
- This changelog and a documented versioning policy.
- Published images on Docker Hub: `ejo2001/route-me-there`, multi-arch (`linux/amd64`, `linux/arm64`) with OCI
  labels, an SBOM and build provenance. Tags: `1.1.0`, `1.1`, `1` and `latest`. Release candidates get only their
  exact tag.
- A release workflow that runs when a version tag is pushed. It checks the tag against the recorded versions, runs
  both test suites, smoke-tests the image, pushes it and creates the GitHub Release from this changelog. It uses no
  third-party actions. See `RELEASING.md`.

### Changed

- `backend/pyproject.toml` is the single source of the version. The backend reads it from the installed package
  and the web UI from `frontend/package.json`, which the bump script keeps equal to it.
- `deploy/docker-compose.yml` pulls the published image `ejo2001/route-me-there:1` instead of building one, so
  `docker compose pull` brings every 1.x update. The `rmt_data` volume and container name are unchanged. To keep
  building from source, uncomment the `build:` block.
- The README quickstart starts from Docker Hub (`docker run` or Compose). Building from source is the alternative.

## [1.0.0] - 2026-11-27

The first release.

### Added

- **OpenAI-compatible gateway** in front of local and cloud LLM servers (Ollama, llama.cpp, vLLM, LM Studio and any
  OpenAI-compatible server), with streaming passthrough and translators for Anthropic and Gemini. Old Ollama builds
  without `/v1` use its native API. No vendor SDKs.
- **Smart Auto-Routing**: every model a server reports is reachable by name with no configuration, pooled across
  servers with automatic failover.
- **Visual routing builder** with fallbacks, timeout switches, multi-server races, groups and load balancers,
  workspaces, and a Test Request block that sends a real request through an unsaved draft.
- **Fair queuing**: per-server concurrency limits, overflow to free servers, then a first-come, first-served line at
  the gateway.
- **Wake-on-LAN** orchestration: sleeping servers are checked with a bare TCP connect, woken with a magic packet or a
  webhook relay, and the request waits until they are up.
- **Multi-user RBAC** with feature permissions, server and model ACLs, request and token quotas, and fine-grained API
  keys with limits and expiry.
- **Live topology** of every request in flight, and a passcode-locked **kiosk mode** for wall displays from 16:9 to
  32:9, with privacy switches and local CPU and memory meters.
- **Dual listeners**: the inference API alone on port `8000`, the admin UI and API on `8443` (HTTPS with a generated
  self-signed certificate).
- **Security and privacy by default**: Argon2 passwords, server-side session revocation, login rate limits,
  spoof-proof client IPs behind trusted proxies, a setup code for first-run claiming, metadata-only request logs, no
  telemetry, no CDNs and no runtime downloads.
- **Observability**: Prometheus `/metrics`, a status summary, `/healthz` and `/readyz`.
- **Deployment**: a digest-pinned multi-arch image (`linux/amd64`, `linux/arm64`), a zero-config Docker Compose file
  and Kustomize bases for one replica (SQLite) or several (PostgreSQL and Redis).

[Unreleased]: https://github.com/Ejo2001/route-me-there/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/Ejo2001/route-me-there/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/Ejo2001/route-me-there/releases/tag/v1.0.0
