# Use RMT with Home Assistant

Home Assistant talks to local AI through two integrations that speak other protocols than RMT's OpenAI API: the
**Ollama** integration (conversation agents and AI tasks) and the **Wyoming Protocol** integration (speech to text and
text to speech for the voice pipeline). RMT can answer as both, on ports of their own, so Home Assistant's requests go
through your routing rules, fallbacks, Wake-on-LAN, model access lists, quotas and request log like every other client.

Both emulations are **off** until you turn them on in **Settings → Emulate other providers**. The steps below follow
what Home Assistant 2026.12 sends (checked against its source); RMT 1.4.0 or newer is needed.

- [Before you start](#before-you-start)
- [Ollama: conversation agent and AI tasks](#ollama-conversation-agent-and-ai-tasks)
- [Wyoming: speech to text and text to speech](#wyoming-speech-to-text-and-text-to-speech)
- [Troubleshooting](#troubleshooting)
- [Security notes](#security-notes)

## Before you start

1. **Servers.** Add the servers that will answer in RMT (**Backends**): a language model for the conversation agent, a
   speech to text server (e.g. whisper.cpp, Speaches, Voicebox) and a text to speech server (e.g. Piper, Kokoro,
   Voicebox, Gemini). Their capabilities must include what they serve (*Chat*, *Speech to text*, *Text to speech*).
2. **An identity for Home Assistant.** Create either a user (**Users**, e.g. `homeassistant`) or an API key
   (**Keys & Logs → New key**), and limit its *Allowed models* to what Home Assistant should use. Its quotas and rate
   limits then apply to everything Home Assistant asks, and its requests are logged under its name.
3. **The network.** Home Assistant must reach RMT's host on the emulation port. With the default Compose file
   (`network_mode: host`) an emulation you turn on listens on the host at once. With a `ports:` mapping instead,
   uncomment its line in `deploy/docker-compose.yml` (`11434:11434`, `10300:10300`) and run `docker compose up -d`.

## Ollama: conversation agent and AI tasks

### In RMT

1. Open **Settings → Emulate other providers → Ollama API**.
2. Choose how Home Assistant authenticates:
   - **RMT API key required** (the default, recommended): Home Assistant's Ollama integration has an *API key* field.
     Paste an RMT key there; the key's model access and quotas apply. With an empty allow-list anyone who can reach
     the port can connect and try keys: a request without a valid key is refused before its body is read, and
     connections are capped per address and in total (*Max connections*, *Max connections per address*), but listing
     Home Assistant's address is better whenever you can.
   - **None: the allow-list decides**: list Home Assistant's address (e.g. `192.168.1.20`) and pick **Acts as**: the
     user or key whose model access, quotas and logging apply. Saving refuses this mode without both.
3. Keep port **11434** unless something else uses it on that host (a real Ollama, e.g. Home Assistant OS's Ollama
   add-on running on the same machine): then pick another, e.g. `11500`.
4. Check what Home Assistant will get: under the box, the card shows *N chat models visible to Home Assistant* (open it
   for the names) for the key you pick in *Key Home Assistant uses* (key mode; only for the preview) or for the
   identity it acts as. With none, it warns: Home Assistant would show only its own suggested models, and picking one
   fails with *Model downloading failed*.
5. Switch the card on and **Save**. The badge reads *Listening on 0.0.0.0:11434*, and the box under the fields says who
   can reach it and what to enter in Home Assistant.

### In Home Assistant

1. **Settings → Devices & services → Add integration → Ollama.**
2. **URL**: `http://<rmt-host>:11434`, exactly as the card's *Enter in Home Assistant* line shows it. Always include
   the port: Home Assistant's Ollama client takes `http://host` without one as port 80. If you opened RMT's web UI
   through `localhost` (or `127.0.0.1`), the card shows `<this machine's LAN address>` instead: to Home Assistant,
   `localhost` is its own machine, so use the address of RMT's host on your network (e.g. `192.168.1.10`).
3. **API key**: the RMT key (`rmt-sk-…`) in key mode; empty in allow-list mode.
4. Add a **conversation agent** (or an **AI task**) to the integration and pick the model **from the list**. The
   models RMT lets this key or user use come first, marked *(downloaded)*; RMT lists a name without a tag the way
   Ollama does, as `name:latest`, and routes either spelling to the same rule. A typed name RMT serves works too. A
   model from Home Assistant's built-in suggestions that RMT does not serve makes Home Assistant try to download it,
   which RMT refuses: the flow ends with *Model downloading failed*.
5. **Settings → Voice assistants**: choose the new agent as the conversation agent of your assistant.

### What happens to Home Assistant's requests

| Home Assistant sends | RMT does |
|---|---|
| the conversation, tools (Assist's device control), `stream: true` | a normal chat request through your rules; tool calls come back as Ollama sends them |
| *Think before responding* (`think`) | the thinking switch of the server that answers, the same mapping as Advanced Settings; a rule target with a thinking setting of its own wins. Home Assistant sends "off" unless the box is ticked: RMT switches thinking off where the model can (vLLM, llama.cpp, Ollama, Claude 4.x / Opus 5 / Sonnet 5 / Haiku 5.5, Claude Sonnet 5.5 via `between_tools`, gpt-5.1 and later, Gemini 2.5 Flash) and otherwise leaves the switch out, so models that always think (Claude Opus 5.5, Fable), models without reasoning (gpt-4o) and Gemini 2.5 Pro answer instead of refusing the request |
| *Context window size* (`num_ctx`), *Keep alive* | ignored: RMT does not load models. Set the context size on the server that runs the model |
| AI task with a structure (`format`: a JSON schema) | `response_format` with that schema |
| AI task attachments (images) | images in the chat request (PNG, JPEG, GIF, WebP) |

Every request shows up in **Keys & Logs** with a *via Ollama* badge (filter *Source → Ollama emulation*), and on the
live topology with an `ollama` mark.

## Wyoming: speech to text and text to speech

### In RMT

1. Open **Settings → Emulate other providers → Wyoming speech**.
2. **Allow-list**: Home Assistant's address. It is required: the Wyoming protocol has no authentication, so the list
   (checked before anything is read) decides who may connect.
3. **Acts as**: the user or key whose model access includes your speech to text and text to speech models. The card
   then shows what Home Assistant will be told of: *N speech to text models* and *N text to speech voices advertised
   to Home Assistant* (open them for the names). Home Assistant creates an entity only for a kind that is advertised,
   so the card warns when one is empty (no speech to text model: no speech to text entity, only text to speech) and
   when both are (*no services*).
4. Optional, under *Models, voices and limits*:
   - **Speech to text model**: Home Assistant never names a model when it asks for a transcription; blank uses the
     first one the identity may use.
   - **Speech to text languages**: what the service offers (Whisper's language list by default); narrow it to what
     your server really understands.
   - **Voice languages**: for voices whose name does not tell (Piper's `en_US-lessac-medium` does: `en_US`).
     Home Assistant only offers a voice for its languages.
   - **Default speaker** and **Speakers per voice**: see [Voices and speakers](#voices-and-speakers).
   - **Stream speech sentence by sentence** (on by default) and the limits.
5. Switch the card on and **Save**.

### In Home Assistant

1. **Settings → Devices & services → Add integration → Wyoming Protocol.**
2. **Host**: RMT's host on your network, never `localhost` (the card's *Enter in Home Assistant* line);
   **Port**: `10300` (or the port you chose). Home Assistant asks the service what it offers and
   adds *Route Me There* with a speech to text and a text to speech entity.
3. **Settings → Voice assistants →** your assistant: **Speech-to-text** *Route Me There* and **Text-to-speech**
   *Route Me There*, then a voice for the assistant's language.

### How speech is routed

- **Speech to text.** Home Assistant streams 16 kHz mono audio and the pipeline's language. RMT records it (up to
  *Max audio*, 60 s by default), sends it as a WAV file to the speech to text model through your rules, and answers
  the transcript. The language goes to the server as a two-letter code (`en-US` becomes `en`).
- **Text to speech.** RMT asks the voice's server for WAV and streams the audio back. A server that answers only MP3,
  Opus, FLAC or AAC is refused with an error saying so. Every server type RMT knows can return WAV (OpenAI with
  `response_format: wav`, Gemini, Piper, Voicebox); only some OpenAI-compatible servers ignore the format asked for.
- **Streamed replies.** With streaming on, Home Assistant hands RMT the answer as the language model writes it, and
  RMT speaks it sentence by sentence. One reply counts as **one request** toward rate limits and daily limits, however
  many sentences it has, and is logged as one row: expand it in **Keys & Logs** to see each sentence's server, timings
  and audio. The sentences of a reply go to the server that spoke the first one, so the voice does not change; if that
  server fails, the rule's fallback answers, and audio in another format is converted to the reply's. Home Assistant
  may pause mid-reply while the model calls a tool: RMT waits up to the *idle timeout inside a streamed reply* (120 s).

### Voices and speakers

Each text to speech model the identity may use is one Wyoming **voice**, named like the model in RMT (a routing rule's
name or a server's model). A **speaker** is what OpenAI's API calls `voice` (`alloy`, Kokoro's `af_bella`, ...):

- Without *Speakers per voice*, the speaker Home Assistant sends (its TTS option *speaker*) is passed on, and the
  *Default speaker* when it sends none. Piper ignores it; Gemini maps OpenAI's names to its default voice.
- With a list for a voice (`kokoro: af_bella, am_adam`), Home Assistant is told those speakers, and any other speaker
  becomes the default speaker. The card warns when the default speaker is not in a voice's list.

## Troubleshooting

**Home Assistant cannot connect, and *Last rejected* stays empty: a firewall?** Nothing reached RMT. A firewall
between VLANs or subnets (or on RMT's host) can drop Home Assistant's packets without an answer, and Home Assistant
only reports that it cannot connect. On RMT's host, watch the port while Home Assistant tries again:
`sudo tcpdump -ni any tcp port 10300` (or `11434`). No packets: allow Home Assistant → RMT on that port in the
firewall between them (with the replies back). Packets but no answer: check the host's own firewall (`firewalld`,
`ufw`, `nftables`).

**Wyoming form starts at port 0.** Home Assistant's Wyoming form starts with port `0`. Enter RMT's port: `10300`, or
the one on the card.

**Ollama form: "Unexpected error".** That is what Home Assistant shows when RMT refuses the key (HTTP 401): the
*API key* field is empty while the card requires a key, or the key is wrong, paused or expired. The Ollama card's
*Last rejected* says which (`HTTP 401: Missing API key …` / `Invalid or revoked API key.`). Paste a valid RMT key
(`rmt-sk-…`), or switch the card to *None: the allow-list decides* with an *Acts as* identity.

**Ollama: "Model downloading failed".** Home Assistant's model list mixes the models RMT lists with suggestions of its
own (popular Ollama models). Picking a suggestion RMT does not serve makes Home Assistant download it, which RMT
refuses (*Last rejected*: `HTTP 501: a download of model …`). Pick a name RMT lists: the Ollama card shows them under
*N chat models visible to Home Assistant*, and Home Assistant marks them *(downloaded)*.

**Wyoming: only one entity (speech to text or text to speech).** Home Assistant creates an entity only for what the
service advertises. Only text to speech: the acting identity can use no speech to text model (no server with the
*Speech to text* capability, or none in its *Allowed models*); only speech to text: no text to speech model. The
Wyoming card shows what is advertised and warns about the missing kind. Fix it in RMT, then reload the Wyoming
integration in Home Assistant.

**Home Assistant in Docker on the same host as RMT.** A Home Assistant container on a Docker bridge network reaches
RMT from a Docker address, usually a bridge gateway such as `172.17.0.1` or `172.18.0.1`, not from the host's LAN
address, so listing the LAN address does not admit it. *Last rejected* shows the address RMT saw, and
**Allow this address** adds it. That gateway address stands for every container on the host that connects the same
way, and, where the port is published through Docker's userland proxy or by rootless Docker, for every client of the
published port (see *Refused although Home Assistant's address is listed*): check that a client on your LAN still
shows its own address in *Last rejected*, and keep *RMT API key required* on the Ollama card. Running Home Assistant
(or RMT and Home Assistant) with host networking avoids the gateway altogether.

**What RMT refused.** *Last rejected* under each card shows the last client RMT turned away: its address, when and
why. On the Ollama card that includes refused requests, with their HTTP status: no API key or a wrong one (401),
a model the key or user may not use (403), a download of a model RMT does not offer (501), a rate limit or quota
(429). Home Assistant shows less (*Unexpected error* for a 401). Keys are never shown.

**Refused by the allow-list.** *Last rejected* under the card shows the address RMT saw and why. When the allow-list
refused it, **Allow this address** next to it adds the address to the list on the card (after a confirmation); nothing
changes until you **Save**. The confirmation warns when the address looks like a Docker bridge gateway (`172.16.0.0/12`
ending in `.1`, or Docker Desktop's `192.168.65.x`): read the next entry before allowing one.

**Refused although Home Assistant's address is listed.** Look at *Last rejected* under the card: it is the address RMT
saw. If it is the Docker bridge gateway (e.g. `172.17.0.1`) rather than Home Assistant's, and Home Assistant runs on
another machine, the port is published through Docker's userland proxy or by rootless Docker, which hide the real
client. Do not add the gateway address then: every client reaching the published port would be admitted. Use host
networking (the default Compose file), or for the Ollama emulation an API key with an empty allow-list.

**On Kubernetes, refused with a node's address.** A NodePort or LoadBalancer Service with `externalTrafficPolicy:
Cluster` (the default) lets kube-proxy replace every client's address with a node IP, so *Last rejected* shows a node
and allowing it would admit everyone who can reach the Service. Set `externalTrafficPolicy: Local` on the Service that
exposes the emulation port (clients keep their own address; only nodes running an RMT pod answer, so run one on each
node the load balancer sends to), or use the Ollama emulation with an API key.

**"Port 11434 is already in use".** Another program listens there, often a real Ollama on the same host. Choose
another port on the card and use it in Home Assistant's URL. RMT retries the port every 30 s, so freeing it also works.

**A model or voice is missing in Home Assistant.** Home Assistant sees what the acting user or the API key may use,
and only models RMT routes for that kind of request: chat (Ollama), speech to text or text to speech (Wyoming). Check
the identity's *Allowed models* and the server's capabilities. Wyoming voices need a language Home Assistant's
assistant uses (*Voice languages*).

**Wyoming: "no services".** The acting identity may use no speech to text and no text to speech model (the Wyoming
card warns: *Nothing is advertised*).

**"The text to speech server answered MP3 audio".** That server cannot return WAV: use another server or model for the
voice.

**Several replicas.** Every replica opens the port itself; the card lists each replica's state ("listening on 1 of 2
replicas" with the other's error). Settings saved on one replica reach the others within seconds (with Redis) or
30 s.

## Security notes

- Both emulations are off by default and open no port until turned on.
- The allow-list is checked against the connecting address before anything is read; `X-Forwarded-For` is never
  trusted on these ports.
- The emulation ports serve only their protocol: never the admin API, never `/v1`.
- Requests without a key run as the identity you chose, checked on every request; if it is paused, expired or deleted,
  requests are refused.
- There is no TLS on the emulation ports: keep them on your LAN or a VPN.
