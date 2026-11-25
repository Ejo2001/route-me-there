# Deploying RMT

## Standalone (Docker Compose) — zero configuration

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

No `.env` file and no environment variables are required. RMT listens on two ports:

| Port | Purpose |
|---|---|
| `8443` | **Admin Web UI + management API** (HTTPS). Keep this one private. |
| `8000` | **Dedicated inference API**: only `/v1/*`, `/api/<slug>/v1/*` and `/healthz`; everything else is `404`. Expose this one to your LAN / clients. |

Open `https://<host>:8443`: with an empty
database RMT shows the **first-run setup wizard**, where you create the admin username and password in the
browser and are signed in immediately. To pre-create the admin instead, set both `RMT_ADMIN_USER` and
`RMT_ADMIN_PASSWORD` (see `.env.example`); leaving them empty is the default.

A 4096-bit self-signed certificate is generated into the `rmt_data` volume on first start; the browser will
warn until you trust it or put RMT behind your own TLS proxy. SQLite lives in `/data/rmt.db`, the Fernet
secret in `/data/.secret_key`.

The compose file uses `network_mode: host` so Layer-2 Wake-on-LAN magic packets reach your LAN. On Docker
Desktop (macOS/Windows) comment that line out and use the `ports:` block instead; WoL then needs a webhook
relay per backend.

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

```bash
kubectl apply -k deploy/k8s
```

- `configmap.yaml`: `TLS_ENABLED=false`; TLS is terminated at the Ingress.
- `secret.yaml`: `RMT_SECRET_KEY`, admin bootstrap credentials, `DATABASE_URL` (PostgreSQL via asyncpg)
  and `REDIS_URL` (pub/sub for multi-replica WebSocket fan-out). Replace every placeholder.
- `deployment.yaml`: 2 stateless replicas, `/healthz` liveness and `/readyz` readiness probes,
  read-only root filesystem, non-root user.
- `ingress.yaml`: nginx annotations disabling buffering and extending timeouts for SSE/WebSocket traffic.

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
| `RMT_SECRET_KEY` | generated | Seeds JWT signing and Fernet encryption |
| `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD` | unset | Optional: pre-create the admin; otherwise the first-run wizard asks in the browser |
| `HEALTH_CHECK_INTERVAL_SECONDS` | `15` | Backend polling interval |
| `UPSTREAM_READ_TIMEOUT` | `300` | Seconds to wait for the first token from slow local LLMs |
| `STATUS_SUMMARY_PUBLIC` | `false` | Allow unauthenticated Zabbix polling of `/api/v1/status/summary` |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` (`*` in the k8s ConfigMap) | Reverse proxies (IPs / CIDRs) whose `X-Forwarded-For` is believed; every other peer is identified by its socket address, so clients cannot forge their IP to dodge the login / kiosk rate limits |
