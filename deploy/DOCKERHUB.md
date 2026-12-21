# Route Me There (RMT)

**One OpenAI-compatible endpoint for every LLM in your homelab.** Private by design, offline by default.

Route Me There is a self-hosted gateway in front of your local and cloud model servers (Ollama, llama.cpp, vLLM,
LM Studio, any OpenAI-compatible server, plus Anthropic and Gemini). It provides:

- smart auto-routing with failover
- a visual routing builder with fallbacks, races and load balancers
- fair queuing and Wake-on-LAN for sleeping GPU boxes
- multi-user access control with quotas
- a live topology view with a wall-display kiosk mode

It never phones home: no telemetry, no CDNs, no update checks, and it keeps working with the internet unplugged.

- **Source, documentation and issues:** https://github.com/Ejo2001/route-me-there
- **Changelog:** https://github.com/Ejo2001/route-me-there/blob/main/CHANGELOG.md
- **License:** AGPL-3.0

## Quick start

### docker run

```bash
docker run -d --name rmt --restart unless-stopped \
  --network host \
  -v rmt_data:/data \
  ejo2001/route-me-there:1
```

Open `https://<your-host>:8443`. The certificate is self-signed, so accept the browser warning once. The first-run
wizard asks for a setup code, which RMT prints in its log while no admin account exists:

```bash
docker logs rmt
```

Host networking lets Wake-on-LAN magic packets reach your LAN. On Docker Desktop (macOS / Windows), which has no host
networking, publish the ports instead: replace `--network host` with `-p 8443:8443 -p 8000:8000`.

### Docker Compose

```yaml
services:
  rmt:
    image: ejo2001/route-me-there:1
    container_name: rmt
    restart: unless-stopped
    network_mode: host          # or, on Docker Desktop: ports: ["8443:8443", "8000:8000"]
    volumes:
      - rmt_data:/data

volumes:
  rmt_data: {}
```

```bash
docker compose up -d
```

The repository's full Compose file, with every optional setting, is at
https://github.com/Ejo2001/route-me-there/blob/main/deploy/docker-compose.yml.

## Ports

| Port | What | Expose it to |
|---|---|---|
| `8443` | Admin web UI and management API (HTTPS, self-signed certificate generated on first start) | only yourself; keep it private |
| `8000` | Inference API: **only** `/v1/*`, `/api/<slug>/v1/*` and `/healthz` (plain HTTP by default) | your LAN and clients |
| `8080` | The admin listener instead of `8443` when `TLS_ENABLED=false` (behind your own TLS proxy) | your reverse proxy |

## Volume

| Path | Contents |
|---|---|
| `/data` | the SQLite database, the encryption secret (`.secret_key`), the TLS certificate and uploaded avatars |

Back up `/data` before every upgrade. Database migrations only go forward, so downgrading means restoring that
backup. The container runs as the non-root user `rmt` (uid / gid 999) and has a built-in health check.

## Configuration

Everything has a working default, and no environment variable is required. Common settings:

| Variable | Default | Purpose |
|---|---|---|
| `RMT_ADMIN_USER` / `RMT_ADMIN_PASSWORD` | empty | pre-create the admin account instead of using the setup wizard |
| `RMT_SECRET_KEY` | generated into `/data` | pin the encryption secret (at least 32 characters) |
| `TLS_ENABLED` | `true` | `false` serves the admin UI over plain HTTP on `8080` |
| `DATABASE_URL` / `REDIS_URL` | SQLite in `/data` | PostgreSQL or MySQL, and Redis, for several replicas |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` | reverse proxies whose `X-Forwarded-For` is trusted |

The complete list is in https://github.com/Ejo2001/route-me-there/blob/main/.env.example.

## Tags

| Tag | Meaning |
|---|---|
| `1` | the newest 1.x release (recommended): `docker pull` brings fixes and features without breaking changes |
| `1.4` | the newest 1.4.x release |
| `1.4.0` | exactly that release |
| `latest` | the newest release of any major version |
| `1.4.0-rc.1` | a release candidate, published only under its exact tag |

Images are multi-arch (`linux/amd64`, `linux/arm64`: Raspberry Pi 4 / 5 with a 64-bit OS). They carry OCI labels, an
SBOM and build provenance. To freeze a deployment, use the digest from the release notes:
`ejo2001/route-me-there:1.4.0@sha256:…`.

## Which version am I running?

```bash
docker logs rmt 2>&1 | grep "Route Me There v"      # Route Me There v1.1.0 (abc1234): version and commit
docker exec rmt python -m app --version              # the same line
docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' ejo2001/route-me-there:1
```

The web UI shows the version next to the logo and in **Settings → About**. RMT never checks for updates on its own,
so watch the releases at https://github.com/Ejo2001/route-me-there/releases.
