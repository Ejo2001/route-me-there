<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="branding/svg/rmt-lockup-wordmark-on-dark.svg">
    <img alt="Route Me There" src="branding/svg/rmt-lockup-wordmark-on-light.svg" height="72">
  </picture>
</h1>

### One OpenAI-compatible endpoint for every LLM in your homelab.<br/>Private by design, offline by default, gorgeous on the wall.

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![CI Tests](https://github.com/Ejo2001/route-me-there/actions/workflows/ci-tests.yml/badge.svg?branch=main)](https://github.com/Ejo2001/route-me-there/actions/workflows/ci-tests.yml)
[![Docker Build](https://github.com/Ejo2001/route-me-there/actions/workflows/docker-build.yml/badge.svg?branch=main)](https://github.com/Ejo2001/route-me-there/actions/workflows/docker-build.yml)
[![Security Scan](https://github.com/Ejo2001/route-me-there/actions/workflows/security-scan.yml/badge.svg?branch=main)](https://github.com/Ejo2001/route-me-there/actions/workflows/security-scan.yml)
[![Dependency Pin Check](https://github.com/Ejo2001/route-me-there/actions/workflows/dependency-pin-check.yml/badge.svg?branch=main)](https://github.com/Ejo2001/route-me-there/actions/workflows/dependency-pin-check.yml)

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![React 18](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![Telemetry: none](https://img.shields.io/badge/telemetry-none-brightgreen)
![Offline-first](https://img.shields.io/badge/offline--first-air--gap%20ready-brightgreen)

[**Quickstart**](#-quickstart) · [**Features**](#-features) · [**Guides**](#-guides) · [**Docs**](#-documentation) · [**Contributing**](CONTRIBUTING.md)

</div>

![Topology Setup](docs/images/topology.png)

<p align="center"><em>The live topology: every request is its own lane, yellow while it waits in line, emerald while it streams.</em></p>

---

## 👋 What is Route Me There?

You have a llama.cpp box in the closet, a vLLM GPU rig that sleeps most of the day, Ollama on a laptop and maybe a
cloud API key or two. Every app you use wants **one** OpenAI-style URL.

**Route Me There (RMT)** is that URL. It sits between your apps (Open WebUI, Cline, Continue, the OpenAI SDKs,
`curl`) and your model servers, and for every request it:

1. 🔎 **finds** a server that hosts the requested model, with no configuration needed,
2. 💤 **wakes** that server with Wake-on-LAN if it is asleep, and holds the request until it is up,
3. 🚦 **queues** the request at the gateway if the server is already busy, first come first served,
4. 🏁 **races** several servers against each other, or **falls back** to another one, when you tell it to,
5. 📺 **shows** all of it, live, on a topology map built for a wall-mounted screen.

No LiteLLM, no vendor SDKs, no telemetry, no phone-home: just a small, auditable FastAPI gateway and a React UI,
licensed under the AGPL-3.0.

![Route Example](docs/images/route.png)

<p align="center"><em>The visual routing builder: snap triggers, servers, races, timeout switches, groups and load
balancers together like building blocks, then test the draft with a real request before saving.</em></p>

---

## 🚀 Quickstart

### 🐳 Option A: Docker (recommended)

You need Docker on a 64-bit host, x86 or ARM (`linux/amd64`, `linux/arm64`: a Raspberry Pi 4 / 5 with a 64-bit OS
works). The image is published on Docker Hub as
[`ejo2001/route-me-there`](https://hub.docker.com/r/ejo2001/route-me-there). Nothing else is needed: no `.env` file,
no environment variables.

```bash
docker run -d --name rmt --restart unless-stopped --network host -v rmt_data:/data ejo2001/route-me-there:1
```

Or with Docker Compose (v2), using the repository's Compose file:

```bash
curl -fsSLO https://raw.githubusercontent.com/Ejo2001/route-me-there/main/deploy/docker-compose.yml
docker compose up -d
```

Then open **`https://<your-host>:8443`**. The certificate is self-signed, so your browser will warn once; accept it
to continue. The setup wizard asks for a setup code, which RMT prints in its log (`docker logs rmt`).

The `1` tag always points at the newest 1.x release. 1.x has no breaking changes, so updating is
`docker compose pull && docker compose up -d` (or `docker pull` and re-create the container). Back up the `rmt_data`
volume first ([versioning policy](docs/DEVELOPMENT.md#9-versioning-and-releases)). To stay on one release, use its
exact tag, for example `ejo2001/route-me-there:1.3.0`.

<details>
<summary>🍏 <b>Docker Desktop (macOS / Windows)?</b></summary>

Both commands use host networking so Wake-on-LAN magic packets can reach your LAN. Docker Desktop does not support
host networking:

- With `docker run`, replace `--network host` with `-p 8443:8443 -p 8000:8000`.
- With Compose, comment out `network_mode: host` and uncomment the `ports:` block in `docker-compose.yml`.

Wake-on-LAN then needs a per-server **webhook relay** (a small service on your LAN that sends the packet).

</details>

<details>
<summary>⚙️ <b>Optional settings</b></summary>

Everything has a working default. To change something (pre-create the admin account, pin the secret, use
PostgreSQL, trust a reverse proxy), copy [`deploy/.env.example`](deploy/.env.example) to `.env` next to
`docker-compose.yml` and edit it.
SQLite, the generated secret and the TLS certificate live in the `rmt_data` Docker volume.
See [`deploy/README.md`](deploy/README.md) for the full reference.

</details>

### 🛠️ Option B: Build from source

**Your own image.** Clone the repository, uncomment the `build:` block in `deploy/docker-compose.yml`, and build:

```bash
git clone https://github.com/Ejo2001/route-me-there.git
cd route-me-there
docker compose -f deploy/docker-compose.yml up -d --build
```

**Without Docker.** You need [**uv**](https://docs.astral.sh/uv/) (it installs Python 3.12 for you) and
**Node.js 22** (20 and 24 work too).

```bash
git clone https://github.com/Ejo2001/route-me-there.git
cd route-me-there

# 1. Build the web UI (the backend serves frontend/dist)
cd frontend
npm ci
npm run build
cd ..

# 2. Install the backend and start both listeners
cd backend
uv sync                      # Python 3.12 + exact, hash-checked dependencies from uv.lock
cp ../.env.example .env      # keeps data in backend/.data (the default /data needs root)
uv run python -m app
```

Open **`https://localhost:8443`**. Want hot reload while you hack on it? See the
[development guide](docs/DEVELOPMENT.md#5-running-rmt-locally).

### 🔢 Which version am I running?

- **Web UI:** next to the logo in the header, and under **Settings → About**, which also shows the server's
  build.
- **Logs:** the startup banner names the version and the commit the image was built from:

  ```bash
  docker logs rmt 2>&1 | grep "Route Me There v"    # Route Me There v1.1.0 (abc1234)
  ```

- **CLI:** `docker exec rmt python -m app --version` prints the same line.
- **Image:** `docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}'
  ejo2001/route-me-there:1`.
- **API:** `GET /api/version` for any signed-in account.

RMT never checks for updates on its own. To hear about new versions, watch the
[releases](https://github.com/Ejo2001/route-me-there/releases) (*Watch → Custom → Releases*); see
[CHANGELOG.md](CHANGELOG.md) for what changed.

### 🎉 Your first five minutes

1. **Run the setup wizard.** On the first visit, enter the **setup code** RMT prints in its log while no admin account
   exists (`docker logs rmt`, `kubectl logs deploy/rmt -n rmt`), pick a database (SQLite is the default and needs
   nothing; PostgreSQL, MySQL 8.0.13+ and MariaDB are tested before you continue), create your admin account, and name your
   gateway. The code proves you run the server; still, finish this step before the admin port is reachable by others.
2. **Add a server.** Go to **Backends → Add backend**, choose its provider (Ollama, llama.cpp, vLLM, OpenAI-compatible,
   Anthropic, Gemini …), enter its URL and click **Test Connection**. Its models appear automatically.

   <details>
   <summary>📸 <b>What the Backends page looks like</b></summary>

   ![Backend Example](docs/images/backend.png)

   </details>

3. **Send a request.** No API key is required out of the box:

   ```bash
   curl http://localhost:8000/v1/chat/completions \
     -H "Content-Type: application/json" \
     -d '{"model": "llama3:8b", "messages": [{"role": "user", "content": "Hello!"}], "stream": true}'
   ```

4. **Watch it happen** on the **Topology** page: the request travels client ➔ gateway ➔ server and streams back.
5. **Connect your apps.** Use `http://<your-host>:8000/v1` as the OpenAI base URL. The banner on the Topology page
   shows the exact URLs with copy-paste snippets.

> 💡 **Most apps insist on an API key.** Create one under **API Keys & Logs** (it starts with `rmt-sk-`) and paste it
> into the app. A made-up placeholder such as `sk-anything` is rejected with `401`, because every key that *is* sent
> gets validated, even while keys are optional.

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="rmt-sk-...")  # a key from API Keys & Logs
reply = client.chat.completions.create(model="llama3:8b", messages=[{"role": "user", "content": "Hi!"}])
print(reply.choices[0].message.content)
```

![How Route Me There works: your apps send every request to one URL; RMT finds the right server, wakes a sleeping one, queues when a server is busy, can use a cloud API, and streams live events to the topology and kiosk](docs/images/how-it-works.svg)

<p align="center"><em>How it fits together: one URL for your apps, and RMT finds, wakes, queues or races the right server while the topology shows every request live.</em></p>

---

## ✨ Features

- 🧭 **Zero-config routing.** Every model your servers report is reachable by name, pooled with automatic failover.
- 🧩 **Visual routing builder.** Drag-and-drop fallbacks, races and load balancers, and test a draft before saving.
- 🎛️ **Per-server tuning.** Switch thinking off, pin a temperature or add headers for one server in a rule.
- 🚦 **Fair queuing.** Per-server concurrency limits, overflow to free servers, then a first-come, first-served line.
- 💤 **Energy-saving Wake-on-LAN.** Sleeping servers wake on demand, and the request waits until they are up.
- 🔒 **Offline-first & private.** Runs air-gapped: zero telemetry, no CDNs, and the admin UI on its own port.
- 🖥️ **Ultrawide kiosk mode.** A live, passcode-locked status wall, from a 16:9 TV to a 32:9 ultrawide.
- 👥 **Multi-user RBAC & quotas.** Per-user and per-key model access, plus request and token limits.
- 🔁 **Anthropic & Gemini without SDKs.** Small, auditable translators instead of vendor libraries.
- 🎤 **Speech, images and video too.** Transcription, text to speech and image generation on the same rules, plus
  native support for Piper, Voicebox, whisper.cpp and Gemini's speech and image models.
- 🏷️ **Classifiers.** `POST /v1/classify` routes sequence classifiers (yes / no, safe / unsafe, sentiment) on vLLM,
  Text Embeddings Inference and Infinity, with vLLM's request and answer shape.
- 🧭 **One name, a rule per request type.** "assistant" can send chat to Ollama and text to speech to Piper, each with
  its own fallback: a trigger's *Request types* follow the servers wired to it, its cards say what each *Handles*. The builder
  shows what every server can serve, explains every wire it does not make, has undo, and its live test speaks,
  transcribes, draws and classifies.
- 🏠 **Speaks Ollama and Wyoming too.** RMT can answer as an Ollama server and as a Wyoming speech service on ports of
  their own, so Home Assistant's Ollama integration and voice pipeline (and Ollama-only apps) get your rules, fallbacks,
  Wake-on-LAN, access lists and quotas. Off until you turn it on, behind an allow-list or an API key
  ([Home Assistant guide](docs/HOME_ASSISTANT.md)).
- 📊 **Local hardware meters.** Live CPU and memory on the wall, plus `/metrics` and health probes for monitoring.
- ☸️ **Docker & Kubernetes.** A zero-config Compose file and Kustomize bases for one replica or several.

<details>
<summary>🔒 <b>Offline-first security</b>: spoof-proof client IPs, hardened logins, sessions you can end</summary>

- 📴 **Works with the internet unplugged.** Built for isolated homelabs and air-gapped VLANs: nothing is downloaded at
  runtime, and the only outbound connections go to servers *you* configured.
- 🙈 **Zero telemetry.** No analytics, no crash reporting, no update checks, no phone-home. Ever.
- 📦 **No CDNs.** Every font, icon and script ships inside the app, and even the Swagger API docs at `/api/docs` are
  served from a vendored copy instead of a CDN.
- 🚪 **Two ports, two audiences.** `8000` serves *only* the inference API (`/v1`), so you can expose it to your LAN
  while the admin UI on `8443` stays private.
- 🕵️ **Spoof-proof client IPs.** `X-Forwarded-For` is only believed from reverse proxies you list, so nobody can dodge
  the login rate limit by inventing an address.
- 🔐 **Sensible secrets.** Argon2 password hashes, HttpOnly `SameSite=Strict` session cookies, hashed API keys,
  encrypted upstream keys, secret files only RMT's own user can read, and a self-signed TLS certificate generated on
  first start.
- 🛑 **Logins that hold up.** Five wrong attempts per minute from one address, then `429`, even for a burst of
  parallel guesses. An unknown username takes as long as a wrong password, so timing gives no accounts away.
- 🎟️ **Sessions you can end.** Signing out, a password change or reset, and deactivating an account end that account's
  sessions on every device, copied cookies included.
- 🔑 **No drive-by setup.** A fresh install can only be claimed with the setup code printed in its log.
- 🧾 **Metadata-only logs by default.** Prompts and completions are never stored unless an admin switches it on.

</details>

<details>
<summary>🚦 <b>Real-time queuing</b>: overflow, the fair waiting line, live limits, timeouts</summary>

- 🎚️ **Max Concurrent Requests per server.** Engines like Ollama slow down for everyone when they get too many
  parallel requests. Set a limit and RMT **never** sends a server more than that.
- ↪️ **Overflow first.** A busy server's requests go to its fallback, another group member or another load-balancer
  member when one is free.
- 🎟️ **Fair waiting line.** With nowhere else to go, a request **waits at the gateway**, first come first served,
  and the topology shows its place in line.
- ⚡ **Live limits.** Raise or clear a limit and waiting requests go immediately.
- 👋 **No ghosts.** A client that hangs up leaves the line and never reaches the server.
- ⏱️ **Timeouts still work.** Time spent waiting counts toward a rule's timeout switch, so a slow line can fail over.

</details>

<details>
<summary>📊 <b>Hardware telemetry (local only)</b>: what is measured and where it goes</summary>

- 🧠 **CPU and memory meters** for the gateway host on the gateway card: green, amber from 70 %, red from 90 %.
- 🔄 **Pushed every 2 seconds** to open topology screens over the same WebSocket as the traffic.
- 🏠 **Never leaves your network.** Readings come from `psutil` on the host and go only to your own screens. (This is
  the *only* kind of telemetry RMT has: yours, on your wall.)
- 📈 **Prometheus & Zabbix friendly:** `/metrics`, `/api/v1/status/summary`, plus `/healthz` and `/readyz` probes.

</details>

<details>
<summary>🖥️ <b>Ultrawide kiosk mode</b>: auto-fit camera, passcode lock, privacy switches, Home Assistant</summary>

- 📺 **`/kioskTopology`** turns any screen into a live status wall, from a 16:9 TV to a **32:9 ultrawide**.
- 🎥 **Auto-Fit to Screen.** A smart camera keeps every server, request lane and label in frame as traffic comes and
  goes, and stays clear of the clock and stats overlays.
- ↔️ **Made for wide walls.** Busy hops stretch the columns outward (up to a fixed cap) so parallel requests stay
  readable, and the camera frames the whole spread instead of cropping it.
- 🔢 **Locked by default.** It is off until an admin enables it, and is unlocked with a **10-digit passcode** (stored
  only as an Argon2 hash). A kiosk session can only *read* the topology and never holds admin rights.
- 🫥 **Privacy switches.** Choose which users, API keys and model names appear on the wall; MAC addresses never do.
- 🖱️ **Clean screen.** Controls and the cursor fade out after 5 seconds without mouse movement.
- 🏡 **Embeddable.** Put the wall in a Home Assistant dashboard: `/kioskTopology` is the one RMT page a dashboard may
  frame, when both are served from the same site ([details](docs/ARCHITECTURE.md#510-running-a-wall-display)).

</details>

<details>
<summary>🧰 <b>And everything else</b>: auto-routing pools, races, API keys, model emulation, token accounting</summary>

| | |
|---|---|
| 🧭 **Smart Auto-Routing** | Every model a server reports on `/v1/models` (or Ollama's `/api/tags`) is reachable by name with zero configuration. Several servers with the same model form a pool: free servers first, then the lowest latency, with automatic failover. |
| 🧩 **Visual routing builder** | Drag-and-drop canvas: *Incoming Model Request ➔ Route to Server ➔ If Offline / Fails ➔ another server*, plus Race, Timeout Switch, Group and Load Balancer blocks, workspaces, and a Test Request block that sends a real request through your unsaved draft. |
| 🎛️ **Advanced Settings per target** | An *Advanced settings* button on every server in a rule (primary, fallback, race, group and load-balancer members; a summary of what is set shows on the block) sets generation parameters (temperature, top P / K, min P, max tokens, penalties, seed, stop) that override the client's or only fill in what it left out, a thinking level sent the way each server understands it (vLLM, llama.cpp, Ollama, OpenAI, Claude, Gemini; nothing is added to your messages), custom headers stored encrypted and never shown again, and a raw extra body. They apply to that server's requests only: a fallback or another race member never inherits them. A server sent speech, images, video or classification is shown only what those requests get: custom headers and the extra body. |
| 🏁 **Multi-server race** | Send one request to several servers; the first to finish (or to answer, or to produce a token) wins, the rest are cancelled. |
| 💤 **Energy-saving Wake-on-LAN** | Sleeping servers are checked with a bare TCP connect (never an HTTP request that resets idle timers), woken with a magic packet or a webhook relay, and the request is held until they are up. |
| 👥 **Multi-user RBAC & quotas** | Users with feature permissions, allowed servers and models, and request / token quotas per minute, hour, day, week and month. Users only see their own keys, logs and traffic. |
| 🔑 **Fine-grained API keys** | Full access or a custom ACL, max uses, requests per minute / day, tokens per day / month, expiry dates. |
| 🔁 **Anthropic & Gemini without SDKs** | Small, auditable translators turn OpenAI requests into Anthropic `/v1/messages` and Gemini `:generateContent` calls (tools, images and streaming included). Old Ollama builds without `/v1` use its native API automatically. |
| 🎭 **Model name emulation** | A rule that routes `bonsai-2:27b` to `gemma4:e4b` still answers with `"model": "bonsai-2:27b"`; `X-RMT-Upstream-Model` names the model that really answered. |
| 🧮 **Honest token accounting** | Always split into prompt, completion and total; streamed usage is read from OpenAI, Ollama and llama.cpp formats. |
| ☸️ **Docker & Kubernetes** | A digest-pinned multi-stage image, a zero-config Compose file, and a Kustomize base with PostgreSQL and Redis for several replicas. |

</details>

---

## ⚙️ Configuration at a glance

No configuration file is required. [`.env.example`](.env.example) lists every environment variable with its default:
data directory, `DATABASE_URL`, `REDIS_URL`, `RMT_SECRET_KEY`, admin bootstrap, ports, TLS, trusted reverse proxies
(`FORWARDED_ALLOW_IPS`), health-check intervals, upstream timeouts and the media caps (`MAX_UPLOAD_MB`, 25; `MAX_JSON_BODY_KB`, 1024).

### 🔌 Ports

| Port | Listener | Serves |
|---|---|---|
| `8443` (`PORT`) | Admin UI + management API, HTTPS | Web UI, `/api/*`, WebSockets, `/metrics`, `/api/docs`, and `/v1` only if you allow it in **Settings** |
| `8000` (`API_PORT`) | Inference API, HTTP (HTTPS with `API_TLS_ENABLED=true`) | **only** `/v1/*`, `/api/<slug>/v1/*` and `/healthz`; everything else is `404` |

| `11434` | Ollama API emulation (off by default) | Ollama's REST API, opened only when you turn it on in **Settings → Emulate other providers** |
| `10300` | Wyoming emulation (off by default) | a Wyoming speech to text + text to speech service, same |

With `TLS_ENABLED=false` the admin listener moves to `8080`. Set `API_PORT=0` to run a single listener. The emulation
ports are chosen in Settings and are never published by the Compose file (commented `ports:` lines); with
`network_mode: host` an emulation you turn on is reachable at once, so its allow-list or API key is what protects it.
Behind Docker's userland proxy or rootless Docker, every client can appear as the bridge gateway: see the
[Home Assistant guide](docs/HOME_ASSISTANT.md#troubleshooting).

### 🎛️ Defaults worth knowing

| Setting (Settings page) | Default | Meaning |
|---|---|---|
| Require API keys for /v1 requests | **OFF** | Friction-free single-user mode. Turn it **ON** for multi-user ACLs and quotas, and before exposing port `8000` beyond a trusted network. |
| Allow /v1 on the admin port | **OFF** | Inference is served only on port `8000` (unless there is no dedicated listener). |
| Emulate requested model name in API responses | **ON** | Clients see the model name they asked for; `X-RMT-Upstream-Model` carries the real one. |
| Log chat prompts & responses | **OFF** | Metadata only. |
| Kiosk mode | **OFF** | `/kioskTopology` stays locked until an admin enables it and generates a passcode. |
| Emulate other providers (Ollama API, Wyoming) | **OFF** | No extra port is opened. Turned on, each needs an allow-list or (Ollama) an API key; without a key, requests run as a user or key you choose. |

---

## 🧭 Guides

- 🏠 [**Use RMT with Home Assistant**](docs/HOME_ASSISTANT.md): the Ollama integration (conversation agent, AI tasks)
  and the Wyoming integration (speech to text, text to speech) pointed at RMT, step by step.

<details>
<summary>💤 <b>Wake-on-LAN setup</b></summary>

RMT wakes a sleeping server with a UDP magic packet (this needs Layer-2 access, hence `network_mode: host` in the
Compose file) or an HTTP webhook relay (for Kubernetes or Docker Desktop). On the **server** that should sleep:

```bash
# 1. find the NIC and check WoL support ("Supports Wake-on: ... g")
sudo ethtool eth0 | grep -i wake

# 2. enable wake on Magic Packet ONLY (g). Avoid "u" (unicast): ordinary LAN chatter would wake the box.
sudo ethtool -s eth0 wol g

# 3. make it persistent (systemd-networkd example)
sudo tee /etc/systemd/network/50-wired.link >/dev/null <<'LINK'
[Match]
MACAddress=AA:BB:CC:DD:EE:FF
[Link]
WakeOnLan=magic
LINK

# NetworkManager alternative
nmcli connection modify "Wired connection 1" 802-3-ethernet.wake-on-lan magic
```

Then turn on **Wake-on-LAN** in **Backends → Edit**. A blank MAC address is detected on save when RMT shares the
server's LAN; broadcast IP, port, webhook, timeouts and the sleep-safe check interval are under **Advanced**. While a
WoL server is asleep, RMT only opens and closes a TCP connection to it, never an HTTP request, so idle-shutdown
timers on the server are not reset. If the machine does not wake, enable "Wake on PCI-E / LAN" in the BIOS/UEFI and
disable deep sleep states that cut power to the NIC.

</details>

<details>
<summary>👥 <b>Multi-user mode</b></summary>

- **Settings → API access:** turn *Require API keys for /v1 requests* **ON**.
- **Users & Access:** create users, tick feature permissions, pick allowed servers and models (or `*`), and set
  quotas. Users sign in with their own password, create their own API keys (if allowed) and see only their own
  statistics, logs and live traffic.
- **API Keys & Logs:** each key has its own scope and limits on top of its owner's. Quotas return `429` with
  `Retry-After`, ACL violations `403`, expired keys `401`. The **Enabled** switch pauses a key; deleting it revokes it
  permanently (its request logs are kept).
- **Token accounting** is always split into prompt, completion and total tokens. For streamed responses RMT asks the
  server for usage itself and also reads Ollama and llama.cpp counters; servers that report nothing get an estimate
  of about 4 characters per token.
- **Privacy:** *Log chat prompts & responses* is OFF by default. When ON, prompts and completions appear in an
  expandable drawer on the logs page.

</details>

<details>
<summary>☸️ <b>Kubernetes</b></summary>

`deploy/k8s/` offers two Kustomize paths over a shared base (Namespace, ConfigMap, a Service with `http` (admin) and
`inference` ports, and one Ingress per host: `rmt` for the admin UI, answering private networks only, and `rmt-api` for
the inference API). Both keep `/data` on a
PersistentVolumeClaim, so uploaded avatars (and, with SQLite, the database) survive pod restarts:

- **`deploy/k8s/standard`** (default): one replica with SQLite on a `ReadWriteOnce` volume and `strategy: Recreate`.
  Works on any cluster; the Secret's values are optional (the setup wizard runs when the admin is not pre-set).
- **`deploy/k8s/ha`**: two replicas with PostgreSQL (`DATABASE_URL`), Redis (`REDIS_URL`) for multi-replica event
  fan-out and a fixed `RMT_SECRET_KEY`, on a `ReadWriteMany` volume that needs a shared StorageClass (NFS, CephFS,
  Longhorn RWX, EFS, ...).

```bash
# set the image and the ingress hosts first (and, for ha, every value in deploy/k8s/ha/secret.yaml)
kubectl apply -k deploy/k8s/standard      # or: kubectl apply -k deploy/k8s/ha
kubectl -n rmt rollout status deployment/rmt
```

Wake-on-LAN magic packets cannot leave a pod network; use the per-backend **webhook relay URL** instead. Several
replicas need PostgreSQL, Redis and a fixed `RMT_SECRET_KEY`, and each replica enforces concurrency limits on its own:
read [Architecture §3.9](docs/ARCHITECTURE.md#39-running-several-replicas) before scaling out.

</details>

<details>
<summary>🔀 <b>Behind a reverse proxy</b></summary>

Put nginx, Traefik or Caddy in front of the admin port if you want a trusted certificate, then:

- add the proxy's IP to `FORWARDED_ALLOW_IPS` (for example `127.0.0.1,::1,192.168.1.10`) so RMT sees real client
  addresses, and only from that proxy;
- run RMT with `TLS_ENABLED=false` and `COOKIE_SECURE=true` if the proxy terminates TLS;
- disable response buffering and allow long timeouts: streamed answers and the topology WebSocket stay open for a
  long time.

Details: [Architecture §4.5](docs/ARCHITECTURE.md#45-client-identity-and-x-forwarded-for-spoofing).

</details>

---

## 📚 Documentation

| Document | What's inside |
|---|---|
| 🏗️ [**Architecture deep-dive**](docs/ARCHITECTURE.md) | The ASGI event loop and dual listeners, the FIFO gateway queue, the data layer and why SQLite means one replica, the offline security model, WebSocket topology updates and the kiosk auto-fit camera. |
| 🏠 [**Home Assistant guide**](docs/HOME_ASSISTANT.md) | The Ollama and Wyoming emulations with Home Assistant: setup, what each setting does, troubleshooting. |
| 🛠️ [**Development guide**](docs/DEVELOPMENT.md) | Local setup with uv and npm, running the backend and the Vite dev server, running the test suites, versioning, CI. |
| 🚢 [**Deployment notes**](deploy/README.md) | Docker Compose, Kubernetes and the environment variable reference. |
| 📝 [**Changelog**](CHANGELOG.md) | What changed in each release. |
| 🏷️ [**Releasing**](RELEASING.md) | How a version is tagged and published to Docker Hub, and the one-time setup. |
| 🤝 [**Contributing**](CONTRIBUTING.md) | Core tenets, the pull request process, dependency rules, licensing of contributions. |
| 🤖 [**AGENT.md**](AGENT.md) | A dense map of the codebase and the repository rules (written for coding agents, useful for humans). |

### 🗺️ Endpoints and scope

RMT routes the **text** endpoints (`/v1/chat/completions`, `/v1/completions`, `/v1/embeddings`, `/v1/models`) and,
on the same rules, keys, quotas, queue and topology, the **media** and **classification** endpoints:

| Endpoint | What it does | Server capability |
|---|---|---|
| `POST /v1/audio/transcriptions`, `/v1/audio/translations` | speech to text (multipart upload) | 🎤 `stt` |
| `POST /v1/audio/speech` | text to speech, audio streamed back | 🔊 `tts` |
| `POST /v1/images/generations`, `/v1/images/edits` | image generation and editing | 🖼️ `image` |
| `POST /v1/videos`, `GET /v1/videos/{id}`, `GET /v1/videos/{id}/content` | video jobs (**experimental**) | 🎬 `video` |
| `POST /v1/classify` | sequence classification (vLLM's shape, below) | 🏷️ `classify` |

- **What each provider can serve.** RMT keeps one capability matrix, checked against each provider's current
  documentation (the backend form reads it from `GET /api/admin/backends/providers`): ✅ ticked for a new server,
  ➕ can be ticked, — not offered (the server does not serve it, or RMT cannot talk to it yet). A server added before
  keeps what it had.

<!-- capability-matrix:start -->
| Provider | Chat | Completions | Embeddings | Classify | STT | TTS | Image | Video |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| llama.cpp | ✅ | ✅ | ✅ | — | ➕ | ➕ | — | — |
| vLLM | ✅ | ✅ | ✅ | ➕ | ➕ | — | — | — |
| Ollama | ✅ | ✅ | ✅ | — | ➕ | ➕ | — | — |
| Strata | ✅ | — | — | — | — | — | ➕ | — |
| OpenAI | ✅ | — | ✅ | — | ✅ | ✅ | ✅ | — |
| Anthropic Claude | ✅ | ✅ | — | — | — | — | — | — |
| Google Gemini | ✅ | ✅ | ✅ | — | — | ✅ | ✅ | — |
| Piper | — | — | — | — | — | ✅ | — | — |
| whisper.cpp | — | — | — | — | ✅ | — | — | — |
| Voicebox | — | — | — | — | ✅ | ✅ | — | — |
| Text Embeddings Inference | — | — | ✅ | ✅ | — | — | — | — |
| Infinity | — | — | ✅ | ✅ | — | — | — | — |
| Custom (OpenAI-compatible) | ✅ | ✅ | ✅ | ➕ | ➕ | ➕ | ➕ | ➕ |
<!-- capability-matrix:end -->

- **Servers only get what they serve.** Each server has *capabilities* (Backends → Edit). Existing servers keep chat,
  completions and embeddings, so an upgrade changes nothing: no media request ever reaches them. A rule whose servers
  all lack the endpoint's capability answers `400` naming it, and a `*` catch-all that cannot serve it gives way to
  Smart Auto-Routing.
- **Media servers.** Anything OpenAI-compatible works as *Custom (OpenAI-compatible)* or *OpenAI*: Speaches,
  faster-whisper-server, openedai-speech, Kokoro-FastAPI, LocalAI, OpenAI itself. **Piper** (piper1-gpl HTTP server),
  **Voicebox** and the **whisper.cpp** server have provider types of their own: picking one fills in its health path,
  shows its usual address and ticks what it serves. A Piper voice is a model: the requested model (or the rule) picks the voice, and a request's `voice`
  is ignored. The backend dialog's *Capabilities & models* tab lists the models the server reports (before you save it); for servers
  without a model list (whisper.cpp) add the names under *Custom models*.
- **One name, a rule per request type.** In the visual builder, wire an Incoming Model Request into a second block and
  it becomes a second *card* of that name: e.g. "assistant" → Ollama handles chat, → Piper handles text to speech,
  each with its own fallback. The trigger's *Request types* chips show only what its wired servers can serve, all on
  at first; switch a type off and requests of that type for the name go on to the `*` rule or Smart Auto-Routing. A
  type two cards can serve goes to the more specialised server (Piper for text to speech), and those cards' *Handles*
  chips move it between them; a request goes to the card (rule) that handles its type. The wires and the readout say
  what goes down each card ("Text to speech for en_US-lessac → piper"), and the model suggestions follow the types.
  Over the API these are separate rules of one `public_model_name` with non-overlapping `applies_to`
  (`PUT /api/admin/routes/group` saves them together); the trigger's types are not stored, they follow from those
  rules and their servers.
- **Health check path.** Locked to the provider's own check; unlock it to probe a path of your own (for every
  provider, Ollama and Gemini too), *Reset to provider default* to go back.
- **Routing.** Primary / fallback, groups and load balancers work as for chat. A race rule *balances* media requests
  (one upload, one rendering) instead of racing them. The timeout switch measures time to the first byte. Wake-on-LAN
  and the gateway queue apply unchanged.
- **Uploads** stream to a temporary file and are refused above `MAX_UPLOAD_MB` (25 MB); JSON media bodies above
  `MAX_JSON_BODY_KB` (1024 KB). Each part is re-sent under
  headers RMT rebuilds from what it parsed, and ambiguous part headers are refused, so a server always reads the
  `model` the key was checked against. Answers stream back untouched with the server's content type.
- **Quotas and privacy.** Media requests count toward requests-per-minute / per-day quotas but carry no tokens, so
  token quotas never limit them. Their content (audio, transcripts, images, video) is never logged, even with chat
  logging on.
- **Per-server settings.** Custom headers apply to media requests, and the extra body to JSON ones. Tip: an extra body
  of `{"response_format": "b64_json"}` on an image server returns images inline, so clients never get URLs pointing
  at your internal network. Parameters and thinking stay chat-only.
- **Classification.** `POST /v1/classify` takes `{"model": ..., "input": "a text" or ["text", ...]}` and answers
  vLLM's shape: `data[]` with each input's `index`, `label`, `probs` (in the model's class order) and `num_classes`,
  plus `usage` when the server reports it. vLLM (`/classify`), Hugging Face **Text Embeddings Inference** (`/predict`,
  mapped to that shape, with the class names in `labels`), **Infinity** and custom OpenAI-compatible servers can be
  given the 🏷️ `classify` capability; no existing server ever gets it unasked. A race rule balances classification
  like media. Tokens count from the server's usage (or the input); the input and the labels are stored only while
  *Log chat prompts & responses* is on.
- **Video is experimental.** OpenAI shut its own Videos API down in September 2026. RMT follows that job shape without
  assuming a standard: it hands out its own job ids, always polls the server that started a job, and only the key
  that started it (or an admin) can read it. Without *Require API keys*, an anonymous job is guarded by its id alone,
  and an anonymous job's id appears in access logs (Uvicorn's, a reverse proxy's). Polling a job never counts against the key's uses or rate limits.

---

## 🤝 Contributing

Issues and pull requests are welcome! Please read [**CONTRIBUTING.md**](CONTRIBUTING.md) first. Every change keeps
four promises: **no breaking changes**, **offline-first execution**, **no external CDNs** and **no telemetry**.

Found a security issue? Please report it [privately](https://github.com/Ejo2001/route-me-there/security/advisories/new),
not in a public issue.

## 📜 License

Route Me There is released under the **GNU Affero General Public License v3.0**; see [`LICENSE`](LICENSE). If you
run a modified version as a network service, you must offer its source code to the users of that service.

<div align="center">

**Made for homelabs that value their privacy.** 🏠🔒

</div>
