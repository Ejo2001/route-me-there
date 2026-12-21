# Changelog

All notable changes to Route Me There are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html): within 1.x there are no breaking changes to the API,
the database, environment variables, ports or established UI features
([versioning policy](docs/DEVELOPMENT.md#9-versioning-and-releases)).

## [Unreleased]

## [1.4.0] - 2026-12-21

### Added

- **Emulate other providers** (Settings): RMT can answer as an **Ollama** server (port 11434) and as a **Wyoming**
  speech service (port 10300, speech to text and text to speech), so Home Assistant's Ollama integration, its voice
  pipeline and Ollama-only apps use your routing rules, fallbacks, Wake-on-LAN, model access lists, quotas and request
  log. Both are **off** until an admin turns them on; an upgraded install opens no new port and behaves exactly as
  before. See the new guide [Use RMT with Home Assistant](docs/HOME_ASSISTANT.md).
  - One card per emulation: bind address, port, allow-list, authentication and *Acts as* (the user or API key whose
    model access, quotas and logging apply to requests without a key). Without authentication an allow-list and an
    identity are required. The card says plainly who can reach the port, what to enter in Home Assistant, and how
    Docker publishing changes that. Listeners start, stop and move to a new port live, without a restart; a taken port
    is shown with its reason and retried, never a crash. With several replicas each one reports its own state.
  - The allow-list is checked against the connecting address before anything is read. Emulation ports never trust
    `X-Forwarded-For`, serve only their protocol, and have no TLS (keep them on your LAN). *Last rejected* shows the
    address RMT saw; **Allow this address** adds it to the card's list after a confirmation that warns about a Docker
    bridge gateway (the admin still saves). On the Ollama card it also shows refused requests with their status and
    reason (no or a wrong API key, a model not permitted, a download of a model RMT does not offer, a quota), never a
    key.
  - The Ollama card previews the chat models Home Assistant will get with a given key (or as the acting identity),
    and warns when there are none: Home Assistant would then offer only its own suggestions, which fail to download.
    The Wyoming card previews the speech to text models and voices it advertises, and warns when one kind is missing
    (Home Assistant then creates only the other entity) or both are.
  - Ollama (the API of Ollama 0.40.24): `/api/tags`, `/api/show`, `/api/ps`, `/api/chat`, `/api/generate`,
    `/api/embed`, `/api/embeddings` and `/api/version`, streamed as Ollama streams them. Options, `think`, tools,
    images and structured output are mapped onto RMT's requests; `think: false` (Home Assistant's default) switches
    thinking off only on models that can, and is left out for the others (Claude Opus 5.5, gpt-4o, Gemini 2.5 Pro), so
    they answer instead of refusing. Downloading or managing models is refused with a
    clear error, except a pull of a model the client may already use, which answers like Ollama.
  - Wyoming: transcription of Home Assistant's audio, speech in WAV (MP3 / Opus answers are refused with a reason),
    voices per language, optional speakers per voice. A streamed reply is spoken sentence by sentence, counts as one
    request toward quotas, is logged as one row with its sentences, keeps the server that spoke its first sentence and
    converts a fallback's audio to the reply's format.
- The request log shows which emulation a request came through (*via Ollama* / *via Wyoming*), filters by source and
  lists the sentences of a streamed speech reply. `GET /api/admin/logs` returns `source` and `detail` and takes
  `source=ollama|wyoming|v1`.
- Prometheus: `rmt_emulation_listener_up`, `rmt_emulation_connections_active`, `rmt_emulation_rejected_total`.
- Database migration 0022 (new table `emulation_settings`; `request_logs.source` and `request_logs.detail`, empty for
  every existing row), applied at startup like every migration.

### Fixed

- On SQLite, a user or API key created after another one was deleted could inherit its kiosk settings: a new user
  could appear on the kiosk in the place of a deleted user ticked under *Show Specific Users on Kiosk*, and a new key
  could stay hidden in the place of a hidden one. Deleting a user (their keys go with them) or a key now removes them
  from both lists, and every start of RMT cleans lists an earlier version left behind.
- Saving the kiosk lists, a user's servers or a key's servers drops users, keys and servers that no longer exist, so a
  page left open while one was deleted no longer writes it back; a key's owner re-sending a deleted server is no
  longer refused.
- An open kiosk display applies a change to its shown users and hidden keys within 20 seconds instead of only after
  it reconnects.
- Deleting a user also clears the per-minute rate-limit window of the user and of their keys, and a deleted server's
  first-token timing no longer carries over to a server added later (load balancing order).
- IPv6 addresses next to a port are written with exactly one pair of brackets. The endpoint banner and Settings
  advertised `http://[[fd00::10]]:8000/v1` when the UI was opened at an IPv6 address; an emulation listening on an
  IPv6 address showed as `:::11434` (its card and the dashboard's event list); the Wake-on-LAN summary, the startup
  banner with `HOST=::`, an emulation's "cannot listen" message and a sleep-safe health check's message wrote IPv6
  addresses without brackets.

### Security

- On SQLite, a server added after the newest one was deleted gets the deleted server's id, and could inherit that
  server's place in users' and API keys' lists of allowed servers and in the server limit an admin set on another
  account's key: requests could reach a server nobody had granted, and a key's owner could add it to their key.
  Deleting a server now removes its id from every such list in the same step, saves drop servers that no longer
  exist, and every start of RMT cleans lists an earlier version left behind (a database without such ids is not
  changed). Upgrade recommended.
- On SQLite, a still-valid session of a deleted account could sign in as an account created later that got the same
  user id, with that account's role and access, for as long as the old cookie ran (12 hours by default). A session
  now names the account it was issued to, and sessions from earlier versions are accepted only for an account that
  existed when they were issued, so nobody is signed out by the upgrade. An open live view also kept streaming after
  its account was deleted, deactivated or signed out; it now checks its session every 20 seconds and closes.
  Upgrade recommended.

## [1.3.0] - 2026-12-18

### Added

- A capability matrix per provider type, checked against each provider's current documentation: what its server
  really serves and RMT can talk to. `GET /api/admin/backends/providers` serves it read-only, and the backend form
  reads it from there: what a provider cannot serve is disabled with the reason next to it ("Anthropic's API has no
  image endpoint"), and a new server starts with what its provider usually serves.
- Google Gemini servers can be given text to speech and images. Speech goes to Gemini's own API (its TTS models,
  e.g. `gemini-2.5-flash-preview-tts`) and comes back as WAV, or raw PCM with `response_format: "pcm"`; OpenAI's
  voice names (`alloy`, ...) speak with Gemini's default voice, Gemini's own (`Kore`, `Puck`, ...) by name. Images
  go to Google's OpenAI-compatible image endpoint (e.g. `gemini-2.5-flash-image`), so answers keep OpenAI's shape.
  Image edits are not served there: a rule's next server answers them. The key is sent the way each endpoint wants it
  and never appears in a URL or an error.
- The provider picker of the backend form is grouped by what the servers do (self-hosted language models, cloud
  APIs, speech, embeddings & classification, generic) in collapsible groups: only the chosen provider's group is open
  at first, a filter box at the top narrows the list as you type, and each row is just the provider's name with what
  it can serve as small, muted icons at the right. Closed, it shows only the chosen provider. Keyboard: arrows (into
  a closed group too), Home / End, Enter, Escape, and a letter on the closed picker opens it filtered.
- Classification: `POST /v1/classify` routes sequence classifiers (models that answer with one of their labels,
  such as yes / no or safe / unsafe) with vLLM's request and answer shape: `model` plus `input` (a text or a list of
  texts) → `data[]` with `index`, `label`, `probs` and `num_classes`, and `usage`. Servers need the new 🏷️
  *Classification* capability, which no existing server has: they are never sent a classification unless an admin
  ticks it. vLLM (its `/classify`), Hugging Face Text Embeddings Inference (its `/predict`, mapped to that shape) and
  Infinity are supported, as are custom OpenAI-compatible servers. Keys, ACLs, quotas, rules, fallbacks, groups,
  load balancers, Wake-on-LAN and the queue work as for every endpoint; a race rule balances classification. Tokens
  count from the server's usage or are estimated from the input; the input and the labels are stored only while
  *Log chat prompts & responses* is on.
- Routing rules can handle some request types only ("Handles": chat, completions, embeddings, classification, speech
  to text, text to speech, images, video), so a name can route speech one way and chat another. Migration 0019 adds
  `applies_to`; existing rules handle every request type, exactly as before, and the API only returns the field when
  it is set.
- One model name can have several rules, one per request type: e.g. "assistant" chat to one server and text to
  speech to another, each with its own fallback. Their `applies_to` must not overlap and at most one of them may
  leave it out ("every other request type"); a request follows the rule that names its type, else that one, else the
  `*` rule / Smart Auto-Routing. The API refuses overlaps with a 409 naming the rule (a second rule of a name without
  `applies_to` gets the same 409 as always), and `PUT /api/admin/routes/group` saves every rule of a name in one
  transaction (create, update and delete; checked as a whole before anything is committed), so a request type can
  move from one rule to another in one save. Rule writes take turns, also across replicas. `GET /api/admin/routes`
  stays a flat list. Migration 0021 adds `model_routes.scope_key` and makes the name unique per scope instead of
  alone: every existing rule stays valid and routes exactly as before.
- The visual builder treats every capability as first-class: server pickers show what each server serves and grey
  out those that cannot serve the rule, model pickers label voices and classifiers, blocks warn when a server would
  be skipped, and the Advanced Settings drawer switches parameters and thinking off for media targets (and suggests
  `b64_json` for image targets).
- Undo in the visual builder: Ctrl+Z (Cmd+Z on a Mac), or the toolbar's Undo, takes back the last canvas action
  (adding, wiring, unwiring, moving or removing blocks, Handles, Auto-Arrange, test blocks), up to 50 steps; a text
  field keeps its own Ctrl+Z. Saving or deleting rules is not undone (those are confirmed server writes).
- The Incoming Model Request block has **Request types** chips that follow the servers wired to it: it shows only
  what its cards' servers can serve (the union of their capabilities, from Chat & completions, Embeddings,
  Classification, Speech to text, Text to speech, Images and Video), and before a server is wired it says "Wire a
  server to choose request types". Every type shown starts on; switch one off and requests of that type for the name
  go on to the `*` rule, then Smart Auto-Routing, as for any scoped rule. Wiring a server switches what it serves on,
  and removing a card drops the types no other card serves. A card handles what its servers serve of what is on, so a
  rule's `applies_to` never names a type its servers cannot serve, and a single card with every type of its server
  on is saved exactly as before, without `applies_to` (a Piper card shows *Text to speech* only and saves a simple
  rule). Nothing new is stored: the chips are derived from the rules' scopes and their servers, so saved rules come
  back exactly as stored. A stored scope that names a type its server cannot serve is shown apart, in amber, as "not
  served by any wired server" with *Remove*; it is never compiled, so the next save leaves it out (the readout says
  so). The API refuses (422, naming the types and servers) an `applies_to` that names a type none of the rule's
  servers serves, its fallback included; a rule sent without `applies_to`, or with null, is never checked. The
  *Handles* chips of the rule form offer only what the picked servers serve, and picking a server that does not serve
  a ticked type takes it out with a note. Switching off a type a saved card's
  own list names, when that would leave the card handling nothing, asks first; everything else applies at once and
  Ctrl+Z takes it back. The suggestions of *When a client asks for* list only the models, voices and classifiers of
  servers that serve the types the trigger routes, grouped by type and labelled; *Model on Server* follows what its
  card handles; a name can still be typed. A Test Request block wired to the trigger starts on its first request type
  (Embeddings, like Video, explains that it cannot be tested there).
- Wiring a trigger that already has a card into another block makes it a second card of the same name, e.g.
  "assistant": Ollama for chat, Piper for text to speech, each with its own fallback. A type two cards can serve goes
  to the more specialised one (whose servers serve fewer types), so a Piper card takes text to speech from Ollama and
  Ollama wired after Piper leaves it there. Only for such types do the cards show **Handles** chips, which move the
  type between them; otherwise a card lists what it handles, read only. The wire from the trigger and the readout say
  what goes down each card ("Text to speech for en_US-lessac → piper"); two cards for one request type are both
  marked and the rules cannot be saved until that is resolved. *Save cards* saves every card of a trigger in one
  request. The rule cards list a name with several rules as one card with a row per rule, and the rule form has
  Handles chips.
- The live Test Request block can send classification, text to speech, speech to text (file upload) and image
  requests through the real endpoints, showing labels, playable audio, the image or the transcript. Their content is
  never logged or stored. Audio is only handed to the browser when the server's type is WAV, MP3, Ogg, FLAC, WebM or
  MP4 / M4A and its first bytes are that format (with the type the bytes show), images only as PNG, JPEG, GIF or
  WebP; anything else is a `502` in the result that says what was wrong.
- Provider types *Text Embeddings Inference (TEI)* and *Infinity* (embeddings and classification). Like every
  provider type they are stored in the existing column: no migration.

### Changed

- The navigation bar fits any window and zoom: its labels never wrap, and where full names do not fit it shows short
  ones (Routes, Keys & Logs, Users), then icons with the name in a tooltip, then a menu button. The logo, the Live
  indicator, the theme switch and your account stay in the bar at every width.
- Model Routes: the building blocks palette stays beside the canvas on narrower windows, folded to a rail of icons
  (expand it for names and hints; the browser remembers your choice), so the builder is no longer pushed below a
  full-width palette. The canvas refits its view when its width changes, without moving any block, and the bar
  under it wraps its buttons instead of cutting them off.
- The strict-mode banner (Smart Auto-Routing deleted) is one compact amber line with the counts, the full explanation
  and the unreachable models' names under *Details*. *Keep strict mode* folds it into a small badge next to the
  heading ("Strict mode · 15 models unreachable"; click it to open the banner again), remembered per browser; it
  opens again by itself once more models become unreachable. Its count is now the models no enabled rule routes
  (it showed every discovered model).
- New backends are checked against the capability matrix (the old rules let llama.cpp, vLLM and Ollama be given
  anything): the form offers only what it allows, and the API saves anything else 1.2.0 accepted with a warning
  (`capability_warnings` in the response, and the log) instead of refusing it (see Deprecated). Highlights: llama.cpp keeps speech to text and text to speech (llama-server's own
  `/v1/audio/transcriptions` and `/v1/audio/speech`), vLLM speech to text (and classification), Ollama speech to text
  and text to speech, but none of them images or video; Strata offers chat and images (with an "images" section in
  its config); OpenAI no longer offers
  completions (its last completion models shut down on 2026-09-28) or video (its Videos API shut down on
  2026-09-24); Anthropic offers chat and completions.
  Existing servers are not affected: a server without stored capabilities is sent exactly what it was before, and a
  capability stored earlier that the matrix no longer offers is kept and routed as before (its card shows a
  "no longer offered" badge, and the form keeps it tickable). Only capabilities a save adds are checked.
- The lock on the health check path of the backend form reads "Provider default" (it said "Preset").
- The backend form has two tabs, for adding a server and for editing one: *Connection* (name, provider, address,
  Test Connection, health path, API key, concurrency limit, Wake-on-LAN) and *Capabilities & models*. Both are always
  reachable, and only *Add backend* / *Save changes* (or Enter in a field) saves: both tabs are checked first, and a
  problem opens its tab at the field to fix and marks every tab that has one. A new server can be added from the
  first tab alone; it gets its provider's usual capabilities. A Base URL that names a path RMT adds itself (`/v1`,
  `/api`, `/synthesize`, `/inference`, ...) gets a warning; it is still saved as typed.
- The *Capabilities & models* tab lists the models the server reports (read-only, with a kind tag: model, voice,
  classifier, ...), asked for when the tab opens with the *Connection* tab's settings, through the same probe as Test
  Connection, so it works for a server that is not saved yet and saves nothing. *Refresh* asks again; loading,
  "Server not reachable: save anyway", "no models" and "listing failed" each have their own message. A stored API key
  is used to ask only while the address and provider are the saved ones. Names listed by hand moved from the
  comma-separated "Manual models / voices" field to a folded *Custom models* list (one name per row, *Add model*, a
  remove button per row); they are still the server's `manual_models`. `POST /api/admin/backends/test-config` answers
  with an additional `discovery_error` (why listing the models failed while the server answered).
- The health check path's lock: clicking it opens the field for a path of your own, *Reset to provider default*
  restores the provider's path and locks it again. A path saved that way is now probed for every provider, Ollama
  and Gemini included (they were always checked at `/api/tags` and `/v1beta/models`, whatever was stored). Migration
  0020 adds `backend_servers.health_check_path_custom`: NULL for every existing server, which keeps probing exactly
  what it probed before. The API takes `health_check_path_custom` on create, update and test-config, and returns it
  only while it is true.
- Advanced Settings in the visual builder: every server block (target, fallback, race, load balancer and group
  members) has a labelled *Advanced settings* button instead of the small gear, and a block with settings shows a
  short summary of them ("Thinking off · temp 0.2 · 2 headers"; header names and values never). The drawer shows a
  target only what its requests get, worked out from what its card handles and its server serves. A target sent only
  speech, images, video or classification has no Parameters or Thinking section: a one-line note says why (with a
  *Why?*), then its custom headers and extra body. A speech-to-text target has no extra body either: uploads never get
  one. Settings stored on a target that no longer gets them stay listed, with *Clear them*. A target sent chat and
  media shows everything, with a note on the chat-only sections. The subtitle says what is applied to which of the
  target's request types ("Applied to the text-to-speech requests RMT sends to this target: custom headers and extra
  body."). The extra body's example fits the target: its provider's thinking switch for chat
  (`chat_template_kwargs`, `reasoning_effort`, Claude's `thinking`, Gemini's `thinkingConfig`), `{"response_format":
  "b64_json"}` for images; it stays a placeholder, never a value. Parameter rows take one line each (switch, name with
  its range, value, *Override* / *Default*).

### Deprecated

- Backend capabilities the capability matrix does not offer for the provider (for example images on a llama.cpp
  server, completions on OpenAI, embeddings on Anthropic): RMT 1.x still saves them through the API as 1.2.0 did,
  with a `capability_warnings` entry in the response and a warning in the log; RMT 2.0 will refuse them with `422`.
  A `GET` → `POST` round trip of any backend keeps working within 1.x.

### Removed

- The *Preset* picker of *Add backend server* (Speaches, Piper, Voicebox, whisper.cpp and OpenAI media, added in
  1.2.0). The provider you pick fills in what the presets did: its usual address as a placeholder, its health path
  and the capabilities it serves, plus a short hint for media servers. A Speaches (or other OpenAI-compatible media)
  server is added as *OpenAI-compatible* with its capabilities ticked by hand. Saved servers are not affected.

### Fixed

- The live Test Request (every request type, and the speech-to-text upload) now applies a standard account's own
  rate limits and token quotas exactly as `/v1` does for its keys (`429` with `Retry-After`), checked before anything
  is read or routed. Its requests were already logged for the account, so both now draw on one count; before, a
  standard user could send any number of test requests (images and speech included) past their limits. Admins have
  no limits, as on `/v1`.
- Wide tables (API keys, request logs, users) could scroll the whole page sideways on narrower windows; they now scroll
  inside their cards.
- Visual builder: a wire is never refused silently. Every connection that is not made says why in the readout (for
  example "A Load Balancer has no backup port"), and so does one that changed something else ("The previous backup is
  now unconnected"). While a wire is dragged, letting go anywhere on a block connects to it.
- Visual builder: dragging a wire from a trigger's *Route to ➔* port no longer makes the target dot of the server
  blocks disappear. Every block's input dot stays visible during the drag and glows (bigger, with a halo) on the
  blocks that take the wire, and the Test Input of a trigger glows for a Test Request's wire. Dropping anywhere on a
  block still connects: that drop area is a separate port behind the dot, never over it.
- Visual builder: a second wire from an Incoming Model Request no longer turns its server into a race (or merges it
  into a dropped Race / Load Balancer block): the block becomes another card of the trigger (see Handles). Racing and
  load balancing are explicit: drag in a Race or Load Balancer block, or use *Race with…* / *Load-balance with…* on a
  card's server.
- Visual builder: a dropped or clicked block lands where it was dropped, or on the nearest free spot when that is on
  another block, and nothing else on the canvas moves. A block RMT places itself (a new Race block in front of a
  server, a block just wired in) never covers a block you placed.
- Visual builder: a card for every other request type next to other cards of its trigger counted what those cards
  handle as its own. Its Advanced Settings drawer said an LLM card next to a Piper card would get text-to-speech
  requests, and its *Model on Server* suggestions listed names under request types another card handles.

- Existing MySQL 8 databases can now be upgraded through the migrations. MySQL refuses a literal default on a JSON
  column, which the upgrade steps add (`server_default='[]'` from Alembic 0003 on), so an upgrade stopped there; RMT
  now writes those defaults as expressions (`DEFAULT ('[]')`) for MySQL and MariaDB, which needs MySQL **8.0.13** or
  newer (MariaDB is tested with 11.4). SQLite and PostgreSQL are not affected. CI now upgrades a 1.1.0 database to
  the current schema and back on PostgreSQL 17, MySQL 8.4 and MariaDB 11.4.
- SQLite: a migration that rebuilds a table (Alembic downgrades drop columns of `model_routes` and `backend_servers`
  that way, and the startup upgrade rebuilds `model_routes` when its name is a UNIQUE constraint) never deletes the
  rows that point at it any more. With foreign keys on, SQLite's DROP TABLE runs their ON DELETE actions: every
  rule's members were deleted and every rule's servers set to none. Foreign keys are now off for the rebuild, the
  result is checked with `PRAGMA foreign_key_check` and they are switched back on, also when the rebuild fails.
- Topology (dashboard and kiosk): client cards never overlap. "Incoming Requests" and "Anonymous clients" crowded
  each other on a fresh install and "Anonymous clie…" was cut mid-word. Names now wrap onto two lines (with the full
  name as a tooltip), the column is stacked from the cards' measured heights with at least 40px between them, also
  with many users and long key lists.
- The backend form offered capabilities a provider cannot serve (images or video on llama.cpp, vLLM and Ollama;
  video on OpenAI, whose Videos API is gone) and had no way to give Gemini anything but text. It now follows the
  capability matrix, and says why a capability is not offered.

## [1.2.0] - 2026-12-15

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
- Settings apply only to the requests sent to that target, on chat and completions; media requests get the custom
  headers and the extra body only (see below). A fallback, another race candidate or the next group member never
  inherits them, and embeddings pass unchanged.
- "Copy to all members" for race, load balancer and group blocks, and a dot on every block that has settings.
- The live Test Request applies the settings of saved rules and of unsaved drafts.
- The topology marks a request leg sent with settings as `⚙ tuned`. `ROUTE_DECISION` events carry the names of
  what was applied and a count of custom headers, never a header name or value. The kiosk hides both whenever it
  hides model names.
- API: `primary_params` and `fallback_params` on routing rules, and `params` on race targets. Leaving them out of
  an update keeps what is stored, so existing API clients keep working unchanged. Migration 0016 adds the columns;
  existing rules start without settings and route exactly as before.
- Media endpoints, OpenAI-compatible, on the inference port and the `/api/<slug>/v1` alias, through the same keys,
  ACLs, rate limits and user quotas as chat:
  - `POST /v1/audio/transcriptions` and `/v1/audio/translations` (multipart uploads).
  - `POST /v1/audio/speech` (audio streamed back). `speed` must be between 0.25 and 4.0.
  - `POST /v1/images/generations` and `/v1/images/edits`.
  - `POST /v1/videos`, `GET /v1/videos/{id}` and `GET /v1/videos/{id}/content`, **experimental**. OpenAI shut its
    own Videos API down in September 2026; RMT follows that job shape without assuming a standard. RMT hands out its
    own job ids, sends every read to the server that started the job, and lets only the key that started it (or an
    admin) read it. Reading a job never counts as a use of the key (max uses, rate limits). Jobs expire after 24
    hours.
- Backend capabilities: chat, completions, embeddings, speech to text, text to speech, image and video. A server is
  only sent the endpoints it serves.
  - Existing servers keep chat, completions and embeddings (nothing is stored for them), so they never receive a
    media request and an upgrade routes exactly as before.
  - A rule none of whose servers has the endpoint's capability answers `400 capability_not_supported`, naming the
    capability. A `*` catch-all that cannot serve an endpoint gives way to Smart Auto-Routing.
- Media servers: Piper (piper1-gpl HTTP server), Voicebox (its OpenAI routes, with its native API for older builds)
  and the whisper.cpp server are new provider types. Piper's voices are its models: the model ACL and the rules pick
  the voice, and a request's `voice` is ignored. Anything OpenAI-compatible (Speaches, faster-whisper-server,
  openedai-speech, Kokoro-FastAPI, LocalAI, OpenAI) works as before. *Add backend server* has presets for Speaches,
  Piper, Voicebox, whisper.cpp and OpenAI (audio + images).
- Manual model / voice lists per server, for servers without a model list (whisper.cpp). These names are routed and
  listed on `/v1/models` like discovered ones.
- Media routing: groups, load balancers and fallbacks work as for chat; a race rule balances media requests instead
  of racing them; the timeout switch measures time to the first byte; Wake-on-LAN and the gateway queue apply
  unchanged.
- Uploads stream to a temporary file (never held in memory) and are refused with `413` above `MAX_UPLOAD_MB` (new
  setting, default 25). JSON media bodies have their own cap, `MAX_JSON_BODY_KB` (new setting, default 1024). Every part is re-sent under headers rebuilt from what RMT parsed and a boundary of RMT's own (never the client's); part headers that servers
  could read differently (a repeated parameter or `Content-Disposition`, `name*=` / `filename*=`, a bare line break,
  a quote or backslash in a field name or file name)
  and a second `model` field are refused with `400`. Answers stream back untouched with the server's content type.
- Advanced Settings on media requests: custom headers always, and the extra body for JSON ones. Tip: an extra body of
  `{"response_format": "b64_json"}` on an image server returns images inline, so clients never receive URLs pointing
  at your internal network.
- Token quotas do not limit media requests (they carry no tokens), but requests-per-minute and per-day quotas do.
  Their content (audio, transcripts, images, video) is never logged, even with chat logging on.
- Every request event carries `endpoint`. The topology and the kiosk mark media legs with an icon, hidden on the
  kiosk whenever it hides model names, and the request log marks media rows.
- API: `capabilities` and `manual_models` on backend servers (null = the provider's default / none). Migration 0017
  adds them; migration 0018 adds the `media_jobs` table.

### Fixed

- `DATABASE_URL` set in `deploy/.env` now reaches the container. `deploy/docker-compose.yml` only mentioned it in a
  comment, so the engine chosen there was ignored. Left empty or unset, RMT still uses SQLite in `/data` (or the
  engine picked in the setup wizard), exactly as before.

## [1.1.0] - 2026-12-14

v1.1.0 was tagged, but no image was published: the release workflow timed out building `linux/arm64` under QEMU,
so neither the Docker Hub tags below nor a GitHub Release exist for it. 1.2.0 is the first release on Docker Hub.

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

[Unreleased]: https://github.com/Ejo2001/route-me-there/compare/v1.4.0...HEAD
[1.4.0]: https://github.com/Ejo2001/route-me-there/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/Ejo2001/route-me-there/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/Ejo2001/route-me-there/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/Ejo2001/route-me-there/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/Ejo2001/route-me-there/releases/tag/v1.0.0
