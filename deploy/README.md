# Deploying RMT

## Standalone (Docker Compose) — zero configuration

```bash
docker compose -f deploy/docker-compose.yml up -d
```

No `.env` file and no environment variables are required. The Compose file pulls the published image
`ejo2001/route-me-there:1` from Docker Hub, built for `linux/amd64` and `linux/arm64` (a Raspberry Pi 4 / 5 with a
64-bit OS; 32-bit ARM is not supported). RMT listens on two ports:

| Port | Purpose |
|---|---|
| `8443` | **Admin Web UI + management API** (HTTPS). Keep this one private. |
| `8000` | **Dedicated inference API**: only `/v1/*`, `/api/<slug>/v1/*` and `/healthz`; everything else is `404`. Expose this one to your LAN / clients. |
| `11434`, `10300` | **Emulated providers** (Ollama API, Wyoming speech): **off** until an admin turns them on in Settings → Emulate other providers; ports chosen there. See [Use RMT with Home Assistant](../docs/HOME_ASSISTANT.md). |

Open `https://<host>:8443`: with an empty
database RMT shows the **first-run setup wizard**, where you create the admin username and password in the
browser and are signed in immediately. It first asks for the **setup code** RMT prints in its log while no admin
account exists (`docker logs rmt`): only someone who can read that log can claim the instance. To pre-create the admin instead, set both `RMT_ADMIN_USER` and
`RMT_ADMIN_PASSWORD` (see `.env.example`); leaving them empty is the default.

A 4096-bit self-signed certificate is generated into the `rmt_data` volume on first start; the browser will
warn until you trust it or put RMT behind your own TLS proxy. SQLite lives in `/data/rmt.db`, the Fernet
secret in `/data/.secret_key` (like the certificate's private key, readable by the `rmt` user only).

The compose file uses `network_mode: host` so Layer-2 Wake-on-LAN magic packets reach your LAN. On Docker
Desktop (macOS/Windows) comment that line out and use the `ports:` block instead; WoL then needs a webhook
relay per backend.

With host networking an emulation you turn on listens on the host at once (its allow-list or API key protects it);
with the `ports:` block uncomment its line (`11434:11434`, `10300:10300`) first. Nothing is published, and the image
`EXPOSE`s none of them, by default. Behind Docker's userland proxy or rootless Docker every client may appear as the
bridge gateway, which an allow-list cannot tell apart: Settings shows the address it saw as *Last rejected*.

### Image tags, updates and building it yourself

| Tag | Follows |
|---|---|
| `ejo2001/route-me-there:1` (the Compose default) | the newest 1.x release: fixes and features, never breaking changes |
| `ejo2001/route-me-there:1.3` | the newest 1.3.x patch |
| `ejo2001/route-me-there:1.3.0` | exactly that release; add `@sha256:<digest>` from the release notes to pin the bytes |
| `ejo2001/route-me-there:latest` | the newest release of any major version |

Release candidates (`1.4.0-rc.1`) are published under their exact tag only. To update, back up the `rmt_data`
volume (migrations only go forward), then run
`docker compose -f deploy/docker-compose.yml pull && docker compose -f deploy/docker-compose.yml up -d`. RMT never
checks for updates itself; the version it runs is in its log (`docker logs rmt 2>&1 | grep "Route Me There v"`),
`docker exec rmt python -m app --version` and Settings → About.

To build the image from this checkout instead, uncomment the `build:` block in `docker-compose.yml` and run
`docker compose -f deploy/docker-compose.yml up -d --build`. The local build replaces the published image of the same
name, and `RMT_GIT_SHA` (a build argument, default `dev`) is shown next to its version.

### After signing in

1. **Backends** → *Add backend*. Pick a provider preset (health path is locked to the correct default; choose
   *Custom (OpenAI-compatible)* to edit it). Models the server hosts are discovered and registered
   automatically as passthrough routes — clients can request them by name on `/v1` right away.
2. **Models & routing** → the visual builder. Drag a model's cyan handle onto a server to set its primary,
   the amber handle for a backup, or connect a virtual model to 2+ servers to race them. Each model has an
   offline rule: *Return error immediately*, *Wake server & wait* (WoL backends) or *Route to another
   model/server* (optionally waking the primary in the background for big-little setups).
3. Wake-on-LAN backends are health-checked with a bare TCP connect at `wol_check_interval_seconds`
   (default 60 s) and shown as **Sleeping (WoL Ready)** while off. Health checks never send wake packets.

## Kubernetes

Pick one of two paths; both keep `/data` (uploaded avatars, and with SQLite the database and secret key) on a
PersistentVolumeClaim, so nothing is lost when a pod restarts.

| Path | Replicas | Database | `/data` volume |
|---|---|---|---|
| `deploy/k8s/standard` (default) | 1, `strategy: Recreate` | SQLite in `/data/rmt.db` | `ReadWriteOnce`, 5Gi, the cluster's default StorageClass |
| `deploy/k8s/ha` | 2 or more, rolling updates | PostgreSQL (`DATABASE_URL`) + Redis (`REDIS_URL`) | `ReadWriteMany`, 1Gi: needs a **shared** StorageClass |

```bash
kubectl apply -k deploy/k8s/standard   # single replica, SQLite, works on any cluster
# or
kubectl apply -k deploy/k8s/ha         # several replicas: PostgreSQL, Redis and RWX storage required
```

- `base/`: Namespace, `configmap.yaml` (`TLS_ENABLED=false`; TLS is terminated at the Ingress), Service and
  `ingress.yaml` (nginx annotations disabling buffering and extending timeouts for SSE/WebSocket traffic): one Ingress
  per host, `rmt` for the admin UI with a `whitelist-source-range` of private networks (adjust it to where your admins
  are) and `rmt-api` for the inference API. Shared by both paths; never applied on its own.
- `standard/`: `secret.yaml` with everything optional (empty `RMT_SECRET_KEY` = generated into the volume; empty admin
  credentials = the setup wizard), `pvc.yaml` and a 1-replica `deployment.yaml` with `strategy: Recreate`, so the old
  pod releases the volume and `rmt.db` before the new one starts. SQLite must stay on a single process and off network
  filesystems ([Architecture §3.8](../docs/ARCHITECTURE.md#38-why-the-sqlite-deployment-is-single-replica)).
- `ha/`: `secret.yaml` with `RMT_SECRET_KEY`, admin bootstrap credentials, `DATABASE_URL` (PostgreSQL via asyncpg)
  and `REDIS_URL` (pub/sub for multi-replica WebSocket fan-out); replace every placeholder. `pvc.yaml` asks for
  `ReadWriteMany` because every replica serves the same avatar files: set `storageClassName` to an RWX class (NFS,
  CephFS, Longhorn RWX, EFS, Azure Files), otherwise the claim stays `Pending`. On NFS the export must let uid/gid
  999 write (fsGroup is usually not applied there).
- Both `deployment.yaml`s: `/healthz` liveness and `/readyz` readiness probes, read-only root filesystem, non-root
  user `999:999` (the image's `rmt` user) with `fsGroup: 999` so it can write to the volume, and no service account
  token (`automountServiceAccountToken: false`: RMT never calls the Kubernetes API). The image runs on amd64 and
  arm64 nodes alike.

**Upgrading from the single `deploy/k8s` base:** it is now `deploy/k8s/ha` (same 2 replicas, PostgreSQL and Redis),
with a `ReadWriteMany` claim in place of the old `emptyDir`. There is no `deploy/k8s/kustomization.yaml` any more, so
`kubectl apply -k deploy/k8s` fails instead of silently switching an existing install to SQLite.

Pods cannot broadcast to your LAN, so configure each backend's **Webhook / relay URL** to a small service
on the LAN (or a smart plug / IPMI endpoint) that performs the actual wake.

## Environment reference

| Variable | Default | Purpose |
|---|---|---|
| `RMT_DATA_DIR` | `/data` | SQLite DB, secret key, certificates |
| `DATABASE_URL` | SQLite in data dir (or the engine chosen in the `/setup` wizard, stored encrypted in `db_config.json`) | `postgresql+asyncpg://…` or `mysql+aiomysql://…`; forces the engine and hides the wizard's database step |
| `REDIS_URL` | unset | Redis pub/sub for multi-replica event fan-out |
| `TLS_ENABLED` | `true` | Auto self-signed TLS on the admin port 8443; `false` serves HTTP on 8080 |
| `PORT` | `8443` (`8080` without TLS) | Admin Web UI + management API listener |
| `API_PORT` | `8000` | Dedicated inference listener (`/v1` only). `0` disables it; `API_ENABLED=false` does too |
| `API_TLS_ENABLED` | `false` | Serve the inference listener over HTTPS with the same self-signed certificate |
| `RMT_SECRET_KEY` | generated | Seeds JWT signing and Fernet encryption; at least 32 characters, placeholder values are refused at start-up |
| `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD` | unset | Optional: pre-create the admin (password at least 8 characters); otherwise the first-run wizard asks in the browser, after the setup code from the log |
| `LOGIN_MAX_FAILURES_PER_MINUTE` | `5` | Login (and kiosk passcode) attempts per client IP per minute before `429`; a successful login resets the count |
| `JWT_EXPIRE_MINUTES` | `720` | Session lifetime. Signing out, a password change or reset, and deactivation end an account's sessions on every device earlier |
| `HEALTH_CHECK_INTERVAL_SECONDS` | `15` | Backend polling interval |
| `UPSTREAM_READ_TIMEOUT` | `300` | Seconds to wait for the first token from slow local LLMs |
| `MAX_UPLOAD_MB` | `25` | Largest media upload (audio, image, video reference) in MB; `413` above it. The k8s ingresses allow 32 MB bodies |
| `MAX_JSON_BODY_KB` | `1024` | Largest JSON media body (speech, image generation, video job) in KB; `413` above it. Parsed in memory, so it is capped separately from uploads |
| `LOG_LEVEL` | `info` | Log level. At `info` Uvicorn writes an access log line per request with its path, so an anonymous job's id (`/v1/videos/{id}`, the only thing guarding a job started without a key) appears in access logs: keep them private, or keep *Require API keys* on |
| `STATUS_SUMMARY_PUBLIC` | `false` | Allow unauthenticated Zabbix polling of `/api/v1/status/summary` |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` (`*` in the k8s ConfigMap) | Reverse proxies (IPs / CIDRs) whose `X-Forwarded-For` is believed; every other peer is identified by its socket address, so clients cannot forge their IP to dodge the login / kiosk rate limits |
